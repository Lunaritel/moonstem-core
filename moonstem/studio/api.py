"""The bridge between the Studio window and the memory.

Every public method of StudioApi can be called from the page's JavaScript
(`await window.pywebview.api.graph("real")`) and returns plain JSON-able data.

Reading uses a read-only connection, so looking around (including the recall preview) never
counts as "use" and never changes the memory. Only renaming a cluster writes.
"""
from __future__ import annotations

import functools
import json
import os
import threading
import time
from pathlib import Path

from .. import db as _db
from ..text import est_tokens


class StudioApi:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else _db.default_path()
        self._ro = None
        self._lock = threading.RLock()      # one SQLite connection: one thread at a time

    # ------------------------------------------------------------------ connections
    def _reader(self):
        from ..vault import Vault
        if self._ro is None:
            if not self.path.exists():
                Vault(self.path).close()               # first run: create an empty memory
            try:
                self._ro = Vault(self.path, readonly=True)
            except _db.SchemaError:                    # older file: upgrade once, then read
                Vault(self.path).close()
                self._ro = Vault(self.path, readonly=True)
        self._ro.sim.invalidate()                      # notice notes saved by Claude / OpenCode
        return self._ro

    def close(self) -> None:
        if self._ro is not None:
            self._ro.close()
            self._ro = None

    # ------------------------------------------------------------------ reading
    def overview(self) -> dict:
        v = self._reader()
        return {
            "path": str(self.path),
            "universes": [{"name": u["name"], "kind": u["kind"], "notes": u["nodes"], "description": u["description"]}
                          for u in v.universes()],
            "semantic": bool(v.db.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]),
        }

    def stamp(self, universe: str = "real") -> str:
        """Changes whenever anything visible in this universe changes (for live refresh)."""
        db = self._reader().db
        n = db.execute("SELECT COUNT(*), COALESCE(MAX(updated), 0) FROM nodes WHERE universe = ?", (universe,)).fetchone()
        e = db.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        c = db.execute("SELECT COUNT(*), COALESCE(MAX(updated), 0), COALESCE(GROUP_CONCAT(name), '') FROM clusters "
                       "WHERE universe = ?", (universe,)).fetchone()
        return f"{n[0]}:{n[1]}:{e}:{c[0]}:{c[1]}:{c[2]}"

    def graph(self, universe: str = "real") -> dict:
        """Everything the canvas draws for one universe: notes, links, clusters, bridges."""
        v = self._reader()
        db = v.db
        rows = db.execute("SELECT id, title, kind, space, summary, importance, hits, updated, keywords "
                          "FROM nodes WHERE universe = ? ORDER BY created", (universe,)).fetchall()
        ids = {r["id"] for r in rows}
        edges, degree = [], {i: 0 for i in ids}
        for e in db.execute("SELECT src, dst, rel, weight, origin FROM edges"):
            if e["src"] in ids and e["dst"] in ids:
                edges.append({"source": e["src"], "target": e["dst"], "rel": e["rel"],
                              "weight": round(e["weight"], 3), "origin": e["origin"]})
                degree[e["src"]] += 1
                degree[e["dst"]] += 1
        clusters = v.clusters(universe)
        flat, parent_of = [], {}

        def walk(nodes):
            for c in nodes:
                flat.append({"id": c["id"], "parent": c["parent"], "level": c["level"], "name": c["name"],
                             "auto_name": c["auto_name"], "size": c["size"], "signature": c["signature"][:6],
                             "spaces": c["spaces"]})
                walk(c["children"])
        walk(clusters)
        # each note sits inside its deepest home cluster (a compound graph allows one parent)
        for m in db.execute("SELECT m.node_id, m.cluster_id, c.level FROM memberships m JOIN clusters c "
                            "ON c.id = m.cluster_id WHERE m.is_primary = 1 AND c.universe = ? ORDER BY c.level",
                            (universe,)):
            parent_of[m["node_id"]] = m["cluster_id"]
        bridges = {b["id"] for b in v.bridges(universe, limit=1000)} if clusters else set()
        notes = [{"id": r["id"], "title": r["title"], "kind": r["kind"], "space": r["space"],
                  "summary": r["summary"], "importance": r["importance"], "degree": degree[r["id"]],
                  "cluster": parent_of.get(r["id"]), "bridge": r["id"] in bridges, "stub": r["kind"] == "stub",
                  "updated": r["updated"]} for r in rows]
        return {
            "universe": universe,
            "notes": notes,
            "edges": edges,
            "clusters": flat,
            "stats": {"notes": sum(1 for n in notes if not n["stub"]), "placeholders": sum(1 for n in notes if n["stub"]),
                      "links": len(edges), "clusters": len(flat), "top_clusters": len(clusters),
                      "bridges": len(bridges), "min_notes_for_clusters": _min_notes()},
            "stamp": self.stamp(universe),
        }

    def note(self, node_id: str) -> dict:
        v = self._reader()
        n = v.get(node_id, touch=False)
        links = [{"id": x["id"], "title": x["title"], "rel": x["rel"], "dir": x["dir"],
                  "weight": round(x["weight"], 2), "origin": x["origin"], "kind": x["kind"]}
                 for x in v.neighbors(node_id)]
        clusters = [{"id": c["id"], "name": c["name"], "level": c["level"], "strength": round(c["strength"], 2),
                     "primary": c["primary"]} for c in v.node_clusters(node_id)]
        history = [{"op": h["op"], "at": h["at"]} for h in v.history(node_id, limit=8)]
        return {"id": n.id, "title": n.title, "universe": n.universe, "space": n.space, "kind": n.kind,
                "summary": n.summary, "body": n.body, "tags": n.tags, "keywords": n.keywords,
                "importance": n.importance, "hits": n.hits, "created": n.created, "updated": n.updated,
                "version": n.version, "source": n.source, "links": links, "clusters": clusters, "history": history}

    def recall(self, query: str, universe: str = "real", budget: int = 1500) -> dict:
        """What the AI would get for this question: the notes it recalls, why, and the exact block."""
        v = self._reader()
        query = (query or "").strip()
        if not query:
            return {"query": "", "hits": [], "context": "", "tokens": 0, "budget": budget}
        t = time.time()
        result = v.recaller.run(query, universe, k=12)
        context = v.recaller.pack(result, budget, universe)
        hits = [{"id": h.node.id, "title": h.node.title, "score": h.score, "why": h.why} for h in result["hits"]]
        return {"query": query, "hits": hits, "route": result.get("route", []),
                "relevance": round(result.get("relevance", 0.0) or 0.0, 3), "confident": result.get("confident", False),
                "context": context, "tokens": est_tokens(context) if hits else 0, "budget": budget,
                "ms": round((time.time() - t) * 1000)}

    # ------------------------------------------------------------------ fictional worlds
    def create_world(self, name: str, description: str = "") -> dict:
        """A new empty fictional world in the memory, for the map's switcher. Its notes never mix
        with real life."""
        from ..text import normalize_name
        from ..vault import MoonstemError, Vault
        name = (name or "").strip()
        if not name:
            return {"error": "a world needs a name"}
        slug = normalize_name(name)
        if slug == "real":
            return {"error": "“real” is the name of your actual life; pick another"}
        try:
            with Vault(self.path) as v:
                v.create_universe(slug, "fiction", (description or "").strip() or f"The world of {name}")
        except MoonstemError as e:
            return {"error": str(e)}
        return {"name": slug, "label": " ".join(w.capitalize() for w in slug.split("-")),
                "description": (description or "").strip()}

    def _world_count(self, universe: str) -> int:
        return self._reader().db.execute("SELECT COUNT(*) FROM nodes WHERE universe = ? AND kind <> 'stub'",
                                         (universe,)).fetchone()[0]

    # ------------------------------------------------------------------ the one write
    def rename_cluster(self, cluster_id: str, name: str) -> dict:
        from ..vault import Vault
        with Vault(self.path) as v:
            out = v.rename_cluster(cluster_id, name)
        return {"id": out["id"], "name": out["name"]}

def _locked(method):
    """pywebview calls the bridge from several threads at once (the chat reply and the contradiction
    check, say), but a SQLite connection may only be used by one thread at a time."""
    @functools.wraps(method)
    def run(self, *a, **kw):
        with self._lock:
            return method(self, *a, **kw)
    return run


for _name in ("overview", "stamp", "graph", "note", "recall", "_world_count", "close"):
    setattr(StudioApi, _name, _locked(getattr(StudioApi, _name)))


def _min_notes() -> int:
    from ..clusters import MIN_NOTES
    return MIN_NOTES


def snapshot_html(path: str | Path | None, universe: str, out: str | Path, query: str | None = None) -> Path:
    """A self-contained copy of the Studio page with the data baked in, for screenshots and for
    opening in a normal browser (no pywebview needed)."""
    api = StudioApi(path)
    data = {"overview": api.overview(), "graphs": {u["name"]: api.graph(u["name"]) for u in api.overview()["universes"]},
            "notes": {}, "recall": None, "universe": universe}
    for g in data["graphs"].values():
        for n in g["notes"]:
            data["notes"][n["id"]] = api.note(n["id"])
    if query:
        data["recall"] = api.recall(query, universe)
    api.close()
    web = Path(__file__).parent / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    inject = f"<script>window.__MOONSTEM_SNAPSHOT__ = {json.dumps(data, ensure_ascii=False)};</script>"
    html = html.replace("<!--SNAPSHOT-->", inject)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    # the page loads its css/js/vendor files relative to itself: copy them next to the snapshot
    import shutil
    for item in web.iterdir():
        if item.name != "index.html":
            dst = out.parent / item.name
            if item.is_dir():
                shutil.copytree(item, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dst)
    return out
