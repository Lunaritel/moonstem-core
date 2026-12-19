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
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from .. import db as _db
from .. import sessions as _sessions
from .. import signing as _signing
from .. import sync as _sync
from .. import update as _update
from ..text import est_tokens


class StudioApi:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else _db.default_path()
        self._ro = None
        self._lock = threading.RLock()      # one SQLite connection: one thread at a time
        self._sync_lock = threading.Lock()  # one sync at a time (a second click is told "Already syncing")
        self._update_lock = threading.Lock()
        self._restart_needed = False        # set once an update changed the code under this running process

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
        # Sums as well as counts and maxima: an edit synced from another computer keeps that computer's
        # (older) time, so neither the count nor the newest time moves, but the sums do.
        n = db.execute("SELECT COUNT(*), COALESCE(MAX(updated), 0), TOTAL(updated), TOTAL(version) FROM nodes "
                       "WHERE universe = ?", (universe,)).fetchone()
        e = db.execute("SELECT COUNT(*), TOTAL(weight) FROM edges").fetchone()
        e = f"{e[0]}:{e[1]}"
        c = db.execute("SELECT COUNT(*), COALESCE(MAX(updated), 0), COALESCE(GROUP_CONCAT(name), '') FROM clusters "
                       "WHERE universe = ?", (universe,)).fetchone()
        return f"{n[0]}:{n[1]}:{n[2]}:{n[3]}:{e}:{c[0]}:{c[1]}:{c[2]}"

    def graph(self, universe: str = "real") -> dict:
        """Everything the canvas draws for one universe: notes, links, clusters, bridges."""
        v = self._reader()
        db = v.db
        rows = db.execute("SELECT id, title, kind, space, summary, importance, hits, created, updated, keywords "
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
                  "created": r["created"], "updated": r["updated"]} for r in rows]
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

    def note(self, node_id: str) -> dict | None:
        from ..vault import NotFound
        v = self._reader()
        try:
            n = v.get(node_id, touch=False)
        except NotFound:
            return None                    # deleted by another program since the map was drawn
        links = [{"id": x["id"], "title": x["title"], "rel": x["rel"], "dir": x["dir"],
                  "weight": round(x["weight"], 2), "origin": x["origin"], "kind": x["kind"]}
                 for x in v.neighbors(node_id)]
        clusters = [{"id": c["id"], "name": c["name"], "level": c["level"], "strength": round(c["strength"], 2),
                     "primary": c["primary"]} for c in v.node_clusters(node_id)]
        history = [{"op": h["op"], "at": h["at"]} for h in v.history(node_id, limit=8)]
        return {"id": n.id, "title": n.title, "universe": n.universe, "space": n.space, "kind": n.kind,
                "summary": n.summary, "body": n.body, "tags": n.tags, "keywords": n.keywords,
                "importance": n.importance, "hits": n.hits, "created": n.created, "updated": n.updated,
                "version": n.version, "source": n.source, "links": links, "clusters": clusters, "history": history,
                "sessions": self._trail(node_id)}

    # ------------------------------------------------------------------ sessions (Phase 12)
    def _trail(self, node_id: str) -> list[dict]:
        """The sessions that touched a note, newest first (capped): one indexed query, grouped here."""
        try:
            rows = self._reader().db.execute(
                "SELECT s.id, s.sid, s.project, s.title, s.summary, s.started, s.ended, s.inferred, "
                "e.kind, e.n, e.first, e.last FROM session_events e JOIN sessions s ON s.id = e.session "
                "WHERE e.node_id = ? ORDER BY e.last DESC LIMIT 400", (node_id,)).fetchall()
        except sqlite3.OperationalError:                   # a file without session tables
            return []
        by: dict[int, dict] = {}
        for r in rows:
            item = by.get(r["id"])
            if item is None:
                item = by[r["id"]] = {**_session_head(r), "kinds": dict.fromkeys(_KINDS, 0),
                                      "first": r["first"], "last": r["last"]}
            name = _sessions.KIND_NAMES.get(r["kind"])
            if name:                                       # an unknown kind (newer copy) is skipped, not fatal
                item["kinds"][name] += r["n"]
            item["first"] = min(item["first"], r["first"])
            item["last"] = max(item["last"], r["last"])
        return sorted(by.values(), key=lambda x: (-x["last"], x["sid"]))[:TRAIL_CAP]

    def sessions(self, universe: str = "real", limit: int = 40) -> list[dict]:
        """Recent sessions that touched notes in this universe, newest first, for the sidebar lane."""
        limit = max(1, min(int(limit or 40), 200))
        try:
            rows = self._reader().db.execute(
                "SELECT s.id, s.sid, s.project, s.title, s.summary, s.started, s.ended, s.inferred, "
                "COUNT(DISTINCT e.node_id) AS notes FROM sessions s JOIN session_events e ON e.session = s.id "
                "JOIN nodes n ON n.id = e.node_id WHERE n.universe = ? "
                "GROUP BY s.id ORDER BY s.ended DESC, s.id DESC LIMIT ?", (universe, limit)).fetchall()
        except sqlite3.OperationalError:
            return []
        return [{**_session_head(r), "notes": r["notes"]} for r in rows]

    def session(self, sid: str, universe: str = "real") -> dict:
        """One session: summary, times, related sessions and the notes it touched in this universe."""
        v = self._reader()
        try:
            ref = str(sid or "")
            row = v.db.execute("SELECT * FROM sessions WHERE sid = ?", (ref,)).fetchone() or _sessions.find(v.db, ref)
            if row is None:
                return {"error": "no such session"}
            rel = []
            for r in v.related_sessions(str(row["id"]), 5):
                full = v.db.execute("SELECT * FROM sessions WHERE id = ?", (r["id"],)).fetchone()
                if full is not None:
                    rel.append({**_session_head(full), "score": r["score"], "shared": r["shared"]})
            ev = v.db.execute(
                "SELECT e.node_id, n.title, e.kind, e.n, e.first FROM session_events e JOIN nodes n ON n.id = e.node_id "
                "WHERE e.session = ? AND n.universe = ? ORDER BY e.first, e.kind", (row["id"], universe)).fetchall()
        except sqlite3.OperationalError:
            return {"error": "no such session"}
        notes: dict[str, dict] = {}
        for e in ev:
            item = notes.get(e["node_id"])
            if item is None:
                if len(notes) >= SESSION_NOTES_CAP:
                    continue
                item = notes[e["node_id"]] = {"id": e["node_id"], "title": e["title"], "kinds": dict.fromkeys(_KINDS, 0)}
            name = _sessions.KIND_NAMES.get(e["kind"])
            if name:
                item["kinds"][name] += e["n"]
        return {**_session_head(row), "universe": universe, "summary": _sessions.summary_text(v.db, row),
                "related": rel, "notes": list(notes.values())}

    # ------------------------------------------------------------------ home dashboard (Phase 13c)
    def dashboard(self, universe: str = "real") -> dict:
        """The Home screen's numbers for one universe: counts per week for the last WEEKS weeks
        (oldest first; the last bucket is the 7 days up to now) and the latest sessions.
        Worked out on every call with a few GROUP BY queries; nothing is stored."""
        db = self._reader().db
        now = time.time()
        p = {"now": now, "week": WEEK, "start": now - WEEKS * WEEK, "u": universe, "recalled": _sessions.RECALLED}

        def series(sql: str) -> list[int]:
            # each query returns (weeks ago, count) rows; week 0 = the last 7 days
            out = [0] * WEEKS
            try:
                rows = db.execute(sql, p).fetchall()
            except sqlite3.OperationalError:                # a file without session tables
                return out
            for ago, n in rows:
                if ago is not None and 0 <= ago < WEEKS:
                    out[WEEKS - 1 - ago] += n or 0
            return out

        bucket = "CAST((:now - {t}) / :week AS INTEGER)"
        total = db.execute("SELECT COUNT(*) FROM nodes WHERE universe = :u AND kind <> 'stub'", p).fetchone()[0]
        return {
            "universe": universe,
            "weeks": WEEKS,
            "notes": {"total": total, "series": series(
                f"SELECT {bucket.format(t='created')} AS ago, COUNT(*) FROM nodes "
                "WHERE universe = :u AND kind <> 'stub' AND created > :start GROUP BY ago")},
            "edits": {"series": self._edit_series(db, universe, now)},
            "sessions": {"series": series(
                f"SELECT {bucket.format(t='s.started')} AS ago, COUNT(*) FROM sessions s WHERE s.started > :start "
                "AND EXISTS (SELECT 1 FROM session_events e JOIN nodes n ON n.id = e.node_id "
                "WHERE e.session = s.id AND n.universe = :u) GROUP BY ago")},
            "recalls": {"series": series(
                f"SELECT {bucket.format(t='e.last')} AS ago, SUM(e.n) FROM session_events e JOIN nodes n ON n.id = e.node_id "
                "WHERE e.kind = :recalled AND n.universe = :u AND e.last > :start GROUP BY ago")},
            "recent": self.sessions(universe, HOME_SESSIONS),
        }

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
        name = " ".join((name or "").split())
        if not name:
            return {"error": "a world needs a name"}
        if len(name) > 60:
            return {"error": "keep the name under 60 characters"}
        if not any(ch.isalnum() for ch in name):
            return {"error": "the name needs at least one letter or number"}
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
        from ..vault import NotFound, Vault
        try:
            with Vault(self.path) as v:
                out = v.rename_cluster(cluster_id, name)
        except NotFound:
            return {"error": "Sections were re-sorted a moment ago. Pick the section again and rename it."}
        return {"id": out["id"], "name": out["name"]}

    def _edit_series(self, db, universe: str, now: float) -> list[int]:
        """Edits per week. Counted per day in meta (edits:<world>:<YYYYMMDD>) since v0.1.3; days before
        that come from history, which keeps only each note's last 20 versions (so it can undercount)."""
        out = [0] * WEEKS
        days = db.execute("SELECT substr(key, ?), value FROM meta WHERE key LIKE ?",
                          (len(f"edits:{universe}:") + 1, f"edits:{universe}:%")).fetchall()
        first = None
        for day, n in days:
            try:
                t = datetime.strptime(day, "%Y%m%d").timestamp()        # the day's start: today is never in the future
                n = int(n)
            except (ValueError, TypeError):
                continue
            first = min(first or t, t)
            ago = int((now - t) // WEEK)
            if 0 <= ago < WEEKS:
                out[WEEKS - 1 - ago] += n
        cut = first if first else now + 1                         # history only before the first counted day
        for (ago, n) in db.execute(
                "SELECT CAST((:now - at) / :week AS INTEGER) AS ago, COUNT(*) FROM history WHERE op = 'update' "
                "AND COALESCE(json_extract(data, '$.before.universe'), (SELECT universe FROM nodes WHERE id = history.node_id)) = :u "
                "AND at > :start AND at < :cut GROUP BY ago",
                {"now": now, "week": WEEK, "u": universe, "start": now - WEEKS * WEEK, "cut": cut}):
            if 0 <= ago < WEEKS:
                out[WEEKS - 1 - ago] += n
        return out

    # ------------------------------------------------------------------ sync and update buttons
    # These never raise to the page: any failure comes back as {"ok": False, "message": ...}.
    # They do NOT take the read lock (self._lock), so the map stays usable while a sync runs.
    def sync_info(self) -> dict:
        """Local state only (reads small files, no network)."""
        try:
            if not _sync.configured():
                return {"configured": False, "last_sync": None, "last_error": None}
            st = _sync.state()
            return {"configured": True, "last_sync": st.get("last_run"), "last_error": st.get("last_error")}
        except Exception:
            return {"configured": False, "last_sync": None, "last_error": None}

    def sync_now(self) -> dict:
        """One sync, the same function `python -m moonstem sync run` calls."""
        try:
            if not _sync.configured():
                return {"ok": False, "message": "Sync isn't set up on this computer", "last_sync": None}
        except Exception as e:
            return {"ok": False, "message": str(e) or "Sync failed", "last_sync": None}
        if not self._sync_lock.acquire(blocking=False):
            return {"ok": False, "message": "Already syncing", "last_sync": self.sync_info()["last_sync"]}
        try:
            from ..vault import Vault
            with Vault(self.path, seed=False) as v:
                r = _sync.run(v)
            with self._lock:                               # reopen the reader so the new notes show
                self.close()
            p, q = r.get("pulled") or {}, r.get("pushed") or {}
            down = sum(p.get(k, 0) for k in ("added", "changed", "removed"))
            up = sum(q.get(k, 0) for k in ("added", "changed", "removed"))
            msg = f"Synced: {down} down, {up} up" if down or up else "Synced: already up to date"
            ok = True
        except _sync.SyncError as e:
            ok, msg = False, str(e) or "Sync failed"
        except Exception as e:
            ok, msg = False, f"Sync failed: {e}"
        finally:
            self._sync_lock.release()
        return {"ok": ok, "message": msg, "last_sync": self.sync_info()["last_sync"]}

    def update_info(self, check: bool = False) -> dict:
        """Local state by default; check=True also asks GitHub (the same dry run as `update status`)."""
        out = {"enabled": False, "last_check": None, "current": None, "available": None, "reason": None,
               "signed": False, "installed": None,
               "restart_needed": self._restart_needed}
        out["key_warnings"] = _signing.key_warnings()
        try:
            st = _update.state()
            out.update(enabled=_update.enabled(), last_check=st.get("last_check"), reason=st.get("last_why"))
            out["signed"] = _update.signed_mode()           # Phase 17: verified versions install by themselves
            out["installed"] = (st.get("installed") or {}).get("tag")
            if out["signed"] and st.get("refused"):
                x = st["refused"][0]
                out["reason"] = f"Refused {x.get('tag')}: {x.get('why')}"
            waiting = st.get("available")               # found by the daily check (check-only mode)
            if isinstance(waiting, dict):
                out["available"], out["reason"] = True, f"{waiting.get('behind')} new commit(s)"
            try:
                out["current"] = _update._out(["rev-parse", "--short", "HEAD"], _update.code_root()) or None
            except Exception:
                pass
            if check:
                r = _update.run(dry_run=True)
                out["available"] = r["status"] == "available"
                out["reason"] = r.get("why")
                if out["available"]:
                    out["reason"] = f"{r.get('behind')} new commit(s)"
        except Exception as e:
            out["reason"] = str(e) or "Couldn't check for updates"
        return out

    def update_now(self) -> dict:
        """Same as `python -m moonstem update run` (fast-forward only, main only, clean only)."""
        if not self._update_lock.acquire(blocking=False):
            return {"ok": False, "message": "Already updating", "updated": False, "restart_needed": self._restart_needed}
        try:
            r = _update.run()
            if r["status"] == "updated":
                self._restart_needed = True
                return {"ok": True, "message": "Updated. Restart Studio to use the new version.",
                        "updated": True, "restart_needed": True}
            msg = "Already up to date" if r["status"] == "up-to-date" else f"Not updating: {r.get('why')}"
            return {"ok": r["status"] == "up-to-date", "message": msg, "updated": False,
                    "restart_needed": self._restart_needed}
        except Exception as e:
            return {"ok": False, "message": f"Update failed: {e}", "updated": False,
                    "restart_needed": self._restart_needed}
        finally:
            self._update_lock.release()

def _locked(method):
    """pywebview calls the bridge from several threads at once (the chat reply and the contradiction
    check, say), but a SQLite connection may only be used by one thread at a time."""
    @functools.wraps(method)
    def run(self, *a, **kw):
        with self._lock:
            return method(self, *a, **kw)
    return run


for _name in ("overview", "stamp", "graph", "note", "sessions", "session", "dashboard", "recall", "_world_count", "close"):
    setattr(StudioApi, _name, _locked(getattr(StudioApi, _name)))


TRAIL_CAP = 30                # sessions shown in a note's trail
SESSION_NOTES_CAP = 300       # notes listed in one session panel
_KINDS = ("created", "edited", "opened", "recalled")
WEEKS = 8                     # the Home screen's sparklines: the last 8 weeks
WEEK = 7 * 86400
HOME_SESSIONS = 6             # recent sessions listed on Home


def _session_head(r, sid=None) -> dict:
    """The small description of a session the page shows: a readable label, never a raw `p:` id."""
    keys = r.keys()
    sid = sid or r["sid"]
    title = (r["title"] or "").strip()
    if title.startswith("p:"):
        title = ""
    if not title:
        text = ((r["summary"] if "summary" in keys else "") or "").strip()
        title = text.splitlines()[0][:80] if text and not text.startswith("p:") else ""
    day = time.strftime("%b ", time.localtime(r["started"])) + str(time.localtime(r["started"]).tm_mday)
    label = title or f"{r['project'] or 'Session'} · {day}"
    return {"sid": sid, "project": r["project"], "started": r["started"], "ended": r["ended"],
            "inferred": bool(r["inferred"]), "title": label}


def _min_notes() -> int:
    from ..clusters import MIN_NOTES
    return MIN_NOTES


def snapshot_html(path: str | Path | None, universe: str, out: str | Path, query: str | None = None) -> Path:
    """A self-contained copy of the Studio page with the data baked in, for screenshots and for
    opening in a normal browser (no pywebview needed)."""
    api = StudioApi(path)
    data = {"overview": api.overview(), "graphs": {u["name"]: api.graph(u["name"]) for u in api.overview()["universes"]},
            "notes": {}, "recall": None, "universe": universe, "sessions": {}, "session": {}, "dashboard": {}}
    for g in data["graphs"].values():
        for n in g["notes"]:
            data["notes"][n["id"]] = api.note(n["id"])
    for u in data["graphs"]:
        data["sessions"][u] = api.sessions(u)
        data["dashboard"][u] = api.dashboard(u)
        for x in data["sessions"][u]:
            data["session"][f"{u}/{x['sid']}"] = api.session(x["sid"], u)
    if query:
        data["recall"] = api.recall(query, universe)
    api.close()
    web = Path(__file__).parent / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    # A note containing "</script>" must not end this script tag early (and run what follows): escape the
    # three characters HTML cares about as JSON unicode escapes. JavaScript reads them back unchanged.
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    inject = f"<script>window.__MOONSTEM_SNAPSHOT__ = {payload};</script>"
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
