"""The Vault: the public API for storing, linking, searching and undoing memories.

Phase 1: universes and spaces, nodes, typed and weighted edges, keyword search, history and
undo, and the universe wall.
Phase 2: smart linking. That covers auto-links by similarity, [[wikilinks]] and stubs, #hashtags,
duplicate warnings, merge, batched undo, and a history limit.
Phase 3: clusters. See clusters.py and consolidate() / clusters() / cluster().
Phase 4: recall. See recall.py and recall() / context().

How changes are recorded
------------------------
Every public action (remember, update, merge...) runs as one *batch*. Inside it, the work is
done by a few primitive steps (_p_create, _p_update, _p_delete, _p_link, _p_unlink). Each one
logs what is needed to reverse it. undo() reverses a whole batch, newest step first, so
"save a note + create 2 stubs + add 5 links" undoes as one action.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable

from . import clusters as _clusters
from . import db as _db
from . import recall as _recall
from . import semantic as _semantic
from . import sessions as _sessions
from .models import Edge, Hit, Node
from .guard import find_secret
from .similarity import Similarity
from .text import (MAX_BODY, auto_summary, fts_query, hashtags, normalize_keywords, normalize_name, normalize_tags,
                   one_line, wikilinks)

DEFAULT_SPACES = {
    "school": "Classes, subjects, assignments, tests",
    "hobbies": "Things you do for fun: books, games, music, sports",
    "habits": "Routines, preferences, how you work and live",
    "projects": "Things you are building or working toward",
    "writing": "Real-life facts about your writing (ideas, deadlines). Lore goes in a fiction universe.",
}
EDITABLE = {"title", "summary", "body", "tags", "kind", "space", "importance", "source", "keywords"}
TEXT_FIELDS = {"title", "summary", "body", "tags", "keywords"}

AUTO_LINK_MIN = 0.20     # similarity needed for an automatic 'related' link
AUTO_LINK_MAX = 5        # at most this many auto-links per note
NEAR_DUPLICATE = 0.85    # similarity at which the AI is warned "this looks like a duplicate"
MAX_VERSIONS = 20        # history kept per note (in actions); older entries are dropped
WIKILINK_WEIGHT = 0.8
SUMMARY_EDGE_W = 0.2     # a session summary points weakly at the notes its session wrote


class MoonstemError(Exception):
    """Base error. Messages are written to be shown to the AI, so they say how to fix it."""


class NotFound(MoonstemError):
    pass


class WallError(MoonstemError):
    """Raised when something would cross between universes without explicit permission."""


class SecretError(MoonstemError):
    """Raised when text looks like a password, key or card number. Those never get stored."""


def _check_size(*texts) -> None:
    """Refuse a note body (or summary) too big to be a note: a huge text slows every search and save."""
    for t in texts:
        if isinstance(t, str) and len(t) > MAX_BODY:
            raise MoonstemError(f"too long to save as one note ({len(t):,} characters; the limit is {MAX_BODY:,}). "
                                "Split it into smaller notes.")


def _check_secrets(*texts) -> None:
    for t in texts:
        kind = find_secret(t if isinstance(t, str) else " ".join(t or []))
        if kind:
            raise SecretError(f"Not saved: this looks like it contains {kind}. Moonstem never stores secrets "
                              f"(the memory file isn't encrypted). Save the note without the secret itself.")


class Vault:
    def __init__(self, path: str | Path | None = None, *, seed: bool = True, readonly: bool = False,
                 lite: bool = False):
        path = path or _db.default_path()
        self.path = path
        self.readonly = readonly
        self.lite = lite          # hook mode: meaning search without numpy, on a short list only
        self.db = _db.connect(path, readonly=readonly)
        self.session = os.urandom(8).hex()   # tags this process's changes, for session-scoped undo
        self.sim = Similarity(self.db)
        self.recaller = _recall.Recaller(self)
        self._batch: int | None = None
        self._touched: set[str] = set()
        self._defer_consolidate = False       # remember_many re-sorts sections once, at the end
        self._edits: dict[str, int] = {}      # edits in the current action, per world (see _tally_edits)
        # Sessions (Phase 11): this process's writes are recorded under a process session until the
        # Stop hook learns the real one. The MCP server fills in source/project at start.
        self.session_info = {"source": "", "project": "", "title": ""}
        self._psid = "p:" + self.session
        self._prow: int | None = None
        self._plast = 0
        self._events: list[tuple[str, int]] = []
        self._summary_node: str | None = None     # this process's session summary note (see session_summary)
        if seed and not readonly and not self.db.execute("SELECT 1 FROM universes").fetchone():
            self.create_universe("real", kind="real", description="Your actual life")
            for name, desc in DEFAULT_SPACES.items():
                self.create_space("real", name, desc)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Vault":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ============================================================ universes & spaces
    def create_universe(self, name: str, kind: str = "fiction", description: str = "") -> str:
        name = normalize_name(name)
        if kind not in ("real", "fiction"):
            raise MoonstemError("kind must be 'real' or 'fiction'")
        if self.db.execute("SELECT 1 FROM universes WHERE name = ?", (name,)).fetchone():
            raise MoonstemError(f"universe '{name}' already exists")
        description = one_line(description, 500)
        _check_secrets(description)
        with self.db:
            self.db.execute("INSERT INTO universes(name, kind, description, created) VALUES (?,?,?,?)",
                            (name, kind, description, time.time()))
        return name

    def create_space(self, universe: str, name: str, description: str = "") -> str:
        universe, name = self._universe(universe), normalize_name(name)
        if self.db.execute("SELECT 1 FROM spaces WHERE universe = ? AND name = ?", (universe, name)).fetchone():
            raise MoonstemError(f"space '{name}' already exists in '{universe}'")
        with self.db:
            self.db.execute("INSERT INTO spaces(universe, name, description, created) VALUES (?,?,?,?)",
                            (universe, name, description, time.time()))
        return name

    def universes(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT u.*, (SELECT COUNT(*) FROM nodes n WHERE n.universe = u.name) AS nodes "
            "FROM universes u ORDER BY u.kind = 'fiction', u.name").fetchall()
        return [dict(r) for r in rows]

    def spaces(self, universe: str | None = None) -> list[dict]:
        sql = ("SELECT s.*, (SELECT COUNT(*) FROM nodes n WHERE n.universe = s.universe AND n.space = s.name)"
               " AS nodes FROM spaces s")
        args: tuple = ()
        if universe:
            sql += " WHERE s.universe = ?"
            args = (self._universe(universe),)
        return [dict(r) for r in self.db.execute(sql + " ORDER BY s.universe, s.name", args)]

    def _universe(self, name: str) -> str:
        name = normalize_name(name)
        if not self.db.execute("SELECT 1 FROM universes WHERE name = ?", (name,)).fetchone():
            known = ", ".join(r["name"] for r in self.db.execute("SELECT name FROM universes"))
            raise NotFound(f"no universe '{name}'. Known: {known}. Create it with create_universe().")
        return name

    def _space(self, universe: str, space: str | None) -> str | None:
        if space is None:
            return None
        space = normalize_name(space)
        if not self.db.execute("SELECT 1 FROM spaces WHERE universe = ? AND name = ?", (universe, space)).fetchone():
            known = ", ".join(r["name"] for r in self.db.execute(
                "SELECT name FROM spaces WHERE universe = ?", (universe,))) or "(none)"
            raise NotFound(f"no space '{space}' in universe '{universe}'. Known: {known}.")
        return space

    # ============================================================ nodes
    def remember(self, title: str, body: str = "", *, universe: str = "real", space: str | None = None,
                 kind: str = "note", summary: str = "", tags: Iterable[str] = (), source: str = "",
                 importance: float = 0.5, keywords: Iterable[str] = ()) -> Node:
        """Store a new node and wire it into the network.

        - #hashtags in the body are added to the tags.
        - [[Wiki links]] become 'mentions' links. Unknown titles become stubs, to fill in later.
        - The note is auto-linked to its most similar notes in the same universe.
        - If a stub with this title exists, it is filled in rather than duplicated.
        - The returned node's .warnings lists same-title notes and near-duplicates. The AI
          decides whether to merge() them or keep them separate.
        """
        title = one_line(title)
        if not title:
            raise MoonstemError("title is required")
        _check_size(body, summary)
        tags, keywords = _words_list(tags), _words_list(keywords, split=False)
        _check_secrets(title, summary, body, tags, keywords)
        universe = self._universe(universe)
        fields = {
            "space": self._space(universe, space),
            "kind": kind.strip().lower() or "note",
            "title": title,
            "summary": summary.strip() or auto_summary(body or title),
            "body": body,
            "tags": normalize_tags([*tags, *hashtags(body)]),
            "source": source,
            "importance": _clamp(importance),
            "keywords": normalize_keywords(keywords),
        }
        with self._op():
            stub = self.db.execute("SELECT id FROM nodes WHERE universe = ? AND kind = 'stub' AND title = ? "
                                   "COLLATE NOCASE LIMIT 1", (universe, title)).fetchone()
            if stub:
                nid = stub["id"]
                self._p_update(nid, fields)
            else:
                nid = self._p_create(universe=universe, **fields)
            warnings = self._same_title(nid)
            self._sync_wikilinks(nid)
            warnings += self._relink(nid, exclude={w["id"] for w in warnings})
        self._maybe_consolidate(universe)
        node = self._node(nid)
        node.warnings = warnings
        return node

    def remember_many(self, items: list[dict], *, source: str = "") -> list[dict]:
        """Save many notes as ONE action: one transaction, one undo step, sections re-sorted once.

        Each item takes remember()'s fields (title, body, universe, space, kind, summary, tags,
        importance, keywords). Items that can't be saved (no title, a secret, an unknown space) are
        checked first and reported, so one bad item never sinks the rest. Returns, in order,
        {"node": Node} or {"error": "...", "title": ...} per item.
        """
        fields = ("body", "universe", "space", "kind", "summary", "tags", "importance", "keywords")
        out: list[dict] = []
        good: list[tuple[int, dict]] = []
        for i, it in enumerate(items):
            title = str(it.get("title") or "").strip() if isinstance(it, dict) else ""
            try:
                if not isinstance(it, dict):
                    raise MoonstemError("each note must be an object with a title")
                if not title:
                    raise MoonstemError("title is required")
                # check every field's type here, so a bad one is reported instead of cancelling the batch
                for f in ("body", "summary", "kind", "universe", "space"):
                    if it.get(f) is not None and not isinstance(it[f], str):
                        raise MoonstemError(f"'{f}' must be text")
                if it.get("importance") is not None:
                    try:
                        float(it["importance"])
                    except (TypeError, ValueError):
                        raise MoonstemError("'importance' must be a number from 0 to 1")
                for f in ("tags", "keywords"):
                    v = it.get(f)
                    if v is not None and not isinstance(v, str) and \
                            not (isinstance(v, (list, tuple)) and all(isinstance(x, str) for x in v)):
                        raise MoonstemError(f"'{f}' must be a list of words")
                _check_secrets(title, it.get("summary") or "", it.get("body") or "",
                               _words_list(it.get("tags")), _words_list(it.get("keywords"), split=False))
                universe = self._universe(it.get("universe") or "real")
                self._space(universe, it.get("space"))
            except MoonstemError as e:
                out.append({"error": str(e), "title": title})
                continue
            out.append({})
            good.append((i, {k: it[k] for k in fields if it.get(k) is not None}))
        universes = set()
        self._defer_consolidate = True
        try:
            with self._op():
                for i, kw in good:
                    node = self.remember(str(items[i]["title"]).strip(), kw.pop("body", ""), source=source, **kw)
                    self.sim.invalidate()             # so later notes in the batch can link to this one
                    out[i] = {"node": node}
                    universes.add(node.universe)
        finally:
            self._defer_consolidate = False
        for u in universes:
            self._maybe_consolidate(u)
        return out

    def get(self, node_id: str, *, touch: bool = True) -> Node:
        """Fetch a full node. `touch` records the access (used later for ranking)."""
        node = self._node(node_id)
        if touch:
            with self.db:
                self.db.execute("UPDATE nodes SET hits = hits + 1, accessed = ? WHERE id = ?", (time.time(), node_id))
                self._record([(node_id, _sessions.OPENED)])
            self.recaller.note_used(node_id)   # opened after a recall → learn which notes go together
        return node

    def update(self, node_id: str, **changes) -> Node:
        """Edit fields of a node. Links are refreshed if the text changed. Undoable."""
        bad = set(changes) - EDITABLE
        if bad:
            raise MoonstemError(f"cannot edit {sorted(bad)}; editable fields: {sorted(EDITABLE)}")
        _check_secrets(*(changes.get(f) for f in ("title", "summary", "body", "tags", "keywords") if changes.get(f)))
        before = self._row(node_id)
        if "title" in changes:
            changes["title"] = one_line(changes["title"])
            if not changes["title"]:
                raise MoonstemError("title can't be blank")
        _check_size(changes.get("body"), changes.get("summary"))
        if "tags" in changes:
            changes["tags"] = _words_list(changes["tags"])
        if "space" in changes:
            changes["space"] = self._space(before["universe"], changes["space"])
        if "importance" in changes:
            changes["importance"] = _clamp(changes["importance"])
        if "keywords" in changes:
            changes["keywords"] = normalize_keywords(changes["keywords"])
        if "tags" in changes or "body" in changes:
            base = changes["tags"] if "tags" in changes else before["tags"].split()
            changes["tags"] = normalize_tags([*base, *hashtags(changes.get("body", ""))])
        if "body" in changes and "summary" not in changes and \
                before["summary"] == auto_summary(before["body"] or before["title"]):
            changes["summary"] = auto_summary(changes["body"] or before["title"])  # keep auto-summaries fresh
        changes = {k: v for k, v in changes.items() if v != before[k]}
        if not changes:
            return Node.from_row(before)
        warnings: list[dict] = []
        with self._op():
            self._p_update(node_id, changes)
            if "title" in changes:
                warnings += self._same_title(node_id)
            if "body" in changes:
                self._sync_wikilinks(node_id)
            if changes.keys() & TEXT_FIELDS:
                warnings += self._relink(node_id, exclude={w["id"] for w in warnings})
        node = self._node(node_id)
        node.warnings = warnings
        return node

    def forget(self, node_id: str) -> None:
        """Delete a node and its links. Reversible with undo()."""
        self._row(node_id)
        with self._op():
            self._p_delete(node_id)

    def merge(self, keep_id: str, drop_id: str, *, title: str | None = None,
              summary: str | None = None, body: str | None = None) -> Node:
        """Fold `drop` into `keep`: links move over, tags combine, text joins, `drop` is deleted.

        Pass title/summary/body to set the merged text yourself, instead of the automatic join.
        One undo() restores both notes exactly.
        """
        if keep_id == drop_id:
            raise MoonstemError("cannot merge a node with itself")
        _check_secrets(title or "", summary or "", body or "")
        _check_size(body, summary)
        if title is not None:
            title = one_line(title) or None
        keep, drop = self._row(keep_id), self._row(drop_id)
        if keep["universe"] != drop["universe"]:
            raise WallError("cannot merge notes from different universes")
        with self._op():
            mentioners = [r[0] for r in self.db.execute(
                "SELECT src FROM edges WHERE dst IN (?, ?) AND origin = 'wikilink'", (drop_id, keep_id))]
            for e in self.db.execute(f"SELECT {_cols(_db.EDGE_COLS)} FROM edges WHERE src = ? OR dst = ?",
                                     (drop_id, drop_id)).fetchall():
                self._p_unlink(e["src"], e["dst"], e["rel"])
                src = keep_id if e["src"] == drop_id else e["src"]
                dst = keep_id if e["dst"] == drop_id else e["dst"]
                if src == dst:
                    continue  # a link between the two merged notes would point at itself
                prev = self._edge(src, dst, e["rel"])
                self._p_link(src, dst, e["rel"], max(e["weight"], prev["weight"] if prev else 0),
                             e["note"], prev["origin"] if prev else e["origin"])
            joined = keep["body"]
            if drop["body"] and drop["body"] not in joined:
                joined = f"{joined}\n\n{drop['body']}" if joined else drop["body"]
            changes = {
                "title": title.strip() if title else keep["title"],
                "body": body if body is not None else joined,
                "summary": summary.strip() if summary else (keep["summary"] or drop["summary"]),
                "tags": normalize_tags(keep["tags"].split() + drop["tags"].split()),
                "keywords": normalize_keywords([keep["keywords"], drop["keywords"]]),
                "importance": max(keep["importance"], drop["importance"]),
                "hits": keep["hits"] + drop["hits"],
                "space": keep["space"] or drop["space"],
                "kind": drop["kind"] if keep["kind"] == "stub" else keep["kind"],
            }
            self._p_update(keep_id, changes)
            self._guarded(lambda: _sessions.move_events(self.db, drop_id, keep_id))   # the kept note inherits the dropped one's trail
            self._p_delete(drop_id)
            # Notes that wrote [[dropped title]] (or [[old title]] if the kept note was renamed) would
            # otherwise get a new placeholder at their next edit, undoing the merge: point them at the
            # kept note's title. Logged in this same action, so one undo restores their text too.
            new_title = changes["title"]
            for src in dict.fromkeys(mentioners):
                if src in (keep_id, drop_id):
                    continue
                body = self._row(src)["body"]
                fixed = _retarget_wikilinks(body, {drop["title"], keep["title"]} - {new_title}, new_title)
                if fixed != body:
                    self._p_update(src, {"body": fixed})
            self._sync_wikilinks(keep_id)
            self._relink(keep_id)
        return self._node(keep_id)

    def similar(self, node_id: str, limit: int = 10) -> list[dict]:
        """Notes most similar to this one (same universe), with a 0..1 similarity score."""
        scored = self.sim.similar_to(self._row(node_id), limit=max(limit, 20))[:limit]
        titles = self._titles([i for i, _ in scored])
        return [{"id": i, "title": titles.get(i), "similarity": s} for i, s in scored]

    # ============================================================ edges
    def link(self, src: str, dst: str, rel: str = "related", weight: float = 0.5, *,
             note: str = "", cross_universe: bool = False) -> Edge:
        """Connect src --rel--> dst deliberately. Linking the same pair and rel again updates it.

        Links between universes are blocked unless cross_universe=True, e.g. a real-life book
        'inspired_by' link into a fictional world. That's the wall: crossings are deliberate.
        """
        a, b = self._row(src), self._row(dst)
        if src == dst:
            raise MoonstemError("a node cannot link to itself")
        if a["universe"] != b["universe"] and not cross_universe:
            raise WallError(f"'{a['title']}' is in universe '{a['universe']}' but '{b['title']}' is in "
                            f"'{b['universe']}'. Pass cross_universe=True if this crossing is intended.")
        rel = _rel(rel)
        _check_secrets(note or "")
        with self._op():
            # A deliberate link supersedes any automatic guess between the same two notes.
            for e in self.db.execute("SELECT src, dst, rel FROM edges WHERE origin = 'auto' AND "
                                     "((src = ? AND dst = ?) OR (src = ? AND dst = ?))", (src, dst, dst, src)).fetchall():
                self._p_unlink(e["src"], e["dst"], e["rel"])
            self._p_link(src, dst, rel, _clamp(weight), note, "manual")
        return Edge.from_row(self._edge(src, dst, rel))

    def unlink(self, src: str, dst: str, rel: str = "related") -> None:
        rel = _rel(rel)
        if not self._edge(src, dst, rel):
            raise NotFound(f"no link {src} --{rel}--> {dst}")
        with self._op():
            self._p_unlink(src, dst, rel)

    def neighbors(self, node_id: str, rel: str | None = None) -> list[dict]:
        """Everything directly linked to a node, in both directions, strongest first."""
        self._row(node_id)
        sql = """
            SELECT e.rel, e.weight, e.origin, 'out' AS dir, n.id, n.title, n.universe, n.kind
              FROM edges e JOIN nodes n ON n.id = e.dst WHERE e.src = :id {f}
            UNION ALL
            SELECT e.rel, e.weight, e.origin, 'in'  AS dir, n.id, n.title, n.universe, n.kind
              FROM edges e JOIN nodes n ON n.id = e.src WHERE e.dst = :id {f}
            ORDER BY weight DESC"""
        f = "AND e.rel = :rel" if rel else ""
        return [dict(r) for r in self.db.execute(sql.format(f=f), {"id": node_id, "rel": rel and _rel(rel)})]

    # ============================================================ search
    def search(self, query: str, *, universe: str | None = "real", space: str | None = None,
               kind: str | None = None, limit: int = 10) -> list[Hit]:
        """Keyword search ranked by BM25. Stays inside one universe (default 'real').

        Pass universe=None to search every universe at once (an explicit wall-crossing).
        """
        q = fts_query(query)
        if not q:
            return []
        sql = ("SELECT n.*, bm25(nodes_fts, 6.0, 3.0, 1.0, 4.0, 4.0) AS rank FROM nodes_fts "
               "JOIN nodes n ON n.rowid = nodes_fts.rowid WHERE nodes_fts MATCH ?")
        args: list = [q]
        if universe is not None:
            universe = self._universe(universe)
            sql += " AND n.universe = ?"
            args.append(universe)
            if space is not None:
                sql += " AND n.space = ?"
                args.append(self._space(universe, space))
        if kind:
            sql += " AND n.kind = ?"
            args.append(kind.lower())
        sql += " ORDER BY rank LIMIT ?"
        args.append(limit)
        rows = self.db.execute(sql, args).fetchall()
        if not rows:
            return []
        # bm25() returns negative numbers where more negative = better. Flip and scale to 0..1.
        best = -rows[0]["rank"] or 1.0
        hits = []
        for r in rows:
            d = dict(r)
            score = max(0.0, -d.pop("rank")) / best
            hits.append(Hit(Node.from_row(d), score, ["keyword"]))
        return hits

    # ============================================================ recall (Phase 4)
    def recall(self, query: str, *, universe: str = "real", k: int = 10, space: str | None = None,
               hops: int = _recall.HOPS) -> list[Hit]:
        """The full pipeline: route to clusters → keyword seeds → spread along links → rank.

        Returns [] when nothing is relevant enough. That means the network doesn't know this yet.
        Each hit's .why says how it was found: keyword, topic, or "via <note>".
        """
        return self.recaller.run(query, self._universe(universe), k=k, hops=hops,
                                    space=self._space(self._universe(universe), space))["hits"]

    def context(self, query: str, *, budget: int = 1500, universe: str = "real", k: int = 15,
                space: str | None = None, record: bool = False) -> str:
        """Prompt-ready memory about `query` that never exceeds `budget` tokens (estimated).

        The best notes come in full, the rest as summaries or titles, then a "More" list of ids
        to open with get() if needed. Ask for a bigger budget for big tasks.
        """
        universe = self._universe(universe)
        project = self.session_info.get("project") or None
        result = self.recaller.run(query, universe, k=k, space=self._space(universe, space), project=project)
        text = self.recaller.pack(result, budget, universe, project)
        if record:                         # the MCP server: remember which notes this session was shown
            self.record_recalled(result.get("packed", ()))
        return text

    def reinforce(self, node_ids: list[str]) -> int:
        """Tell Moonstem these notes were useful together; their learned tie gets a bit stronger."""
        for nid in node_ids:
            self._row(nid)
        return self.recaller.reinforce(node_ids)

    # ============================================================ history & undo
    def history(self, node_id: str | None = None, limit: int = 20) -> list[dict]:
        sql, args = "SELECT seq, batch, at, op, node_id, data FROM history", []
        if node_id:
            sql += " WHERE node_id = ?"
            args.append(node_id)
        rows = self.db.execute(sql + " ORDER BY seq DESC LIMIT ?", (*args, limit)).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def undo(self, steps: int = 1, *, session_only: bool = False) -> list[str]:
        """Reverse the most recent action(s). Each action is undone as a whole.

        session_only=True (used by Claude's memory_undo) only reverses actions made by this
        Vault's own session, and refuses if another session has changed the same notes since:
        undoing underneath someone else's later edit would silently wipe it out.
        """
        done = []
        for _ in range(steps):
            while True:
                if session_only:
                    batch = self.db.execute("SELECT MAX(batch) FROM history WHERE session = ?", (self.session,)).fetchone()[0]
                else:
                    batch = self.db.execute("SELECT MAX(batch) FROM history").fetchone()[0]
                if batch is None:
                    break
                entries = self.db.execute("SELECT * FROM history WHERE batch = ? ORDER BY seq DESC", (batch,)).fetchall()
                if all(h["op"] == "sync" for h in entries):       # a sync's marker isn't an action to reverse
                    with self.db:
                        self.db.execute("DELETE FROM history WHERE batch = ?", (batch,))
                    continue
                break
            if batch is None:
                if session_only and not done:
                    raise MoonstemError("nothing to undo from this session")
                break
            if session_only:
                mine = _touched_ids(entries)
                later = self.db.execute("SELECT * FROM history WHERE batch > ?", (batch,)).fetchall()
                clash = mine & _touched_ids(later, deliberate_only=True)
                if clash:
                    names = sorted(self._titles(list(clash)).values()) or sorted(clash)
                    raise MoonstemError(f"can't undo: {', '.join(names)} changed since (in another session). "
                                        f"Use memory_update to fix it instead.")
            with self.db:
                for h in entries:
                    self._reverse(h["op"], h["node_id"], json.loads(h["data"]))
                self.db.execute("DELETE FROM history WHERE batch = ?", (batch,))
                self.refresh_embeddings(_touched_ids(entries))
            first = entries[-1]
            extra = f" (+{len(entries) - 1} linked changes)" if len(entries) > 1 else ""
            done.append(f"undid {first['op']} on {first['node_id']}{extra}")
        self.sim.invalidate()
        return done

    # ============================================================ clusters (Phase 3)
    def consolidate(self, universe: str | None = None) -> list[dict]:
        """Re-sort the network into clusters, sub-clusters and bridges (one universe, or all)."""
        names = [self._universe(universe)] if universe else [r["name"] for r in self.universes()]
        out = []
        for name in names:
            result = _clusters.Clusterer(self).run(name)
            result.pop("ids", None)
            out.append(result)
        return out

    def clusters(self, universe: str = "real") -> list[dict]:
        """The cluster tree of a universe: sections, with their sub-sections nested inside."""
        universe = self._universe(universe)
        rows = [self._cluster_dict(r) for r in self.db.execute(
            "SELECT * FROM clusters WHERE universe = ? ORDER BY level, size DESC", (universe,))]
        by_id = {r["id"]: {**r, "children": []} for r in rows}
        roots = []
        for r in rows:
            node = by_id[r["id"]]
            (by_id[r["parent"]]["children"] if r["parent"] in by_id else roots).append(node)
        return roots

    def cluster(self, cluster_id: str, limit: int = 25) -> dict:
        """One cluster in detail: its signature, strongest members, bridges and sub-clusters."""
        row = self.db.execute("SELECT * FROM clusters WHERE id = ?", (cluster_id,)).fetchone()
        if not row:
            raise NotFound(f"no cluster '{cluster_id}'. List them with clusters().")
        info = self._cluster_dict(row)
        info["members"] = [dict(r) for r in self.db.execute(
            "SELECT n.id, n.title, n.space, m.strength, m.is_primary FROM memberships m "
            "JOIN nodes n ON n.id = m.node_id WHERE m.cluster_id = ? "
            "ORDER BY m.is_primary DESC, m.strength DESC LIMIT ?", (cluster_id, limit))]
        info["bridges"] = self.bridges(cluster_id=cluster_id)
        info["children"] = [self._cluster_dict(r) for r in self.db.execute(
            "SELECT * FROM clusters WHERE parent = ? ORDER BY size DESC", (cluster_id,))]
        parent = row["parent"] and self.db.execute("SELECT * FROM clusters WHERE id = ?", (row["parent"],)).fetchone()
        info["parent"] = self._cluster_dict(parent) if parent else None
        return info

    def bridges(self, universe: str = "real", cluster_id: str | None = None, limit: int = 20) -> list[dict]:
        """Notes that sit between sections: at least BRIDGE_MIN strong in 2+ clusters at the same level."""
        where, args = "c.universe = :u", {"u": None}
        if cluster_id:
            where = ("c.parent IS (SELECT parent FROM clusters WHERE id = :cid) AND m.node_id IN "
                     "(SELECT node_id FROM memberships WHERE cluster_id = :cid AND strength >= :min)")
            args = {"cid": cluster_id}
        else:
            args = {"u": self._universe(universe)}
        sql = f"""
            SELECT n.id, n.title, c.level,
                   GROUP_CONCAT(COALESCE(NULLIF(c.name, ''), c.auto_name), ' <-> ') AS spans,
                   COUNT(*) AS clusters, MIN(m.strength) AS weakest
              FROM memberships m JOIN clusters c ON c.id = m.cluster_id JOIN nodes n ON n.id = m.node_id
             WHERE {where} AND m.strength >= :min
             GROUP BY n.id, c.level HAVING COUNT(*) >= 2
             ORDER BY weakest DESC LIMIT :lim"""
        return [dict(r) for r in self.db.execute(sql, {**args, "min": _clusters.BRIDGE_MIN, "lim": limit})]

    def node_clusters(self, node_id: str) -> list[dict]:
        """Which clusters a note belongs to, at every level, strongest first."""
        self._row(node_id)
        return [{**self._cluster_dict(r), "strength": r["strength"], "primary": bool(r["is_primary"])}
                for r in self.db.execute(
                    "SELECT c.*, m.strength, m.is_primary FROM memberships m JOIN clusters c ON c.id = m.cluster_id "
                    "WHERE m.node_id = ? ORDER BY c.level, m.is_primary DESC, m.strength DESC", (node_id,))]

    def rename_cluster(self, cluster_id: str, name: str) -> dict:
        """Give a cluster a proper name. It survives re-clustering. Pass '' to go back to the auto name."""
        name = one_line(name, 80)
        _check_secrets(name)
        with self.db:
            cur = self.db.execute("UPDATE clusters SET name = ? WHERE id = ?", (name, cluster_id))
            if cur.rowcount:
                # other programs (the background service) reload their section names when this changes
                self.db.execute("INSERT OR REPLACE INTO meta(key, value) SELECT 'renamed:' || universe, ? "
                                "FROM clusters WHERE id = ?", (str(time.time()), cluster_id))
        if not cur.rowcount:
            raise NotFound(f"no cluster '{cluster_id}'")
        self.recaller.forget_cluster_cache()
        return self._cluster_dict(self.db.execute("SELECT * FROM clusters WHERE id = ?", (cluster_id,)).fetchone())

    def _maybe_consolidate(self, universe: str) -> None:
        """Auto-consolidate once a universe has grown or shrunk by AUTO_EVERY notes."""
        if self._defer_consolidate:
            return
        count = self.db.execute("SELECT COUNT(*) FROM nodes WHERE universe = ?", (universe,)).fetchone()[0]
        if count < _clusters.MIN_NOTES:
            return
        meta = self.db.execute("SELECT value FROM meta WHERE key = ?", (f"consolidated:{universe}",)).fetchone()
        last = json.loads(meta["value"])["notes"] if meta else None
        if last is None or last < _clusters.MIN_NOTES or abs(count - last) >= _clusters.AUTO_EVERY:
            _clusters.Clusterer(self).run(universe)

    @staticmethod
    def _cluster_dict(r) -> dict:
        return {"id": r["id"], "name": r["name"] or r["auto_name"], "auto_name": r["auto_name"],
                "level": r["level"], "size": r["size"], "parent": r["parent"],
                "signature": json.loads(r["signature"]), "spaces": json.loads(r["spaces"])}

    # ============================================================ info
    def stats(self) -> dict:
        one = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "nodes": one("SELECT COUNT(*) FROM nodes"),
            "stubs": one("SELECT COUNT(*) FROM nodes WHERE kind = 'stub'"),
            "edges": one("SELECT COUNT(*) FROM edges"),
            "edges_by_origin": {r[0]: r[1] for r in self.db.execute("SELECT origin, COUNT(*) FROM edges GROUP BY origin")},
            "universes": {r["name"]: r["nodes"] for r in self.universes()},
            "history_entries": one("SELECT COUNT(*) FROM history"),
            "clusters": one("SELECT COUNT(*) FROM clusters"),
            "learned_associations": one("SELECT COUNT(*) FROM associations"),
        }

    def size(self) -> dict:
        """How much disk the memory uses, and how much is free space waiting to be reclaimed."""
        page = self.db.execute("PRAGMA page_size").fetchone()[0]
        total = self.db.execute("PRAGMA page_count").fetchone()[0] * page
        free = self.db.execute("PRAGMA freelist_count").fetchone()[0] * page
        return {"path": str(self.path), "bytes": total, "reclaimable_bytes": free}

    def compact(self) -> dict:
        """Give unused space back to the disk and fold the write-ahead log into the main file."""
        before = self.size()["bytes"]
        with self.db:
            _sessions.prune(self.db)
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.db.execute("VACUUM")
        return {"before": before, "after": self.size()["bytes"]}

    # ============================================================ smart linking (Phase 2)
    def _same_title(self, nid: str) -> list[dict]:
        row = self._row(nid)
        others = self.db.execute(
            "SELECT id, title, space, summary FROM nodes WHERE universe = ? AND title = ? COLLATE NOCASE "
            "AND id <> ? AND kind <> 'stub'", (row["universe"], row["title"], nid)).fetchall()
        return [{"type": "same_title", "id": o["id"], "title": o["title"], "space": o["space"],
                 "summary": o["summary"],
                 "message": f"Another note is also titled '{o['title']}'. If they are the same thing, "
                            f"merge(keep_id, drop_id). If not, keep both (maybe rename one to tell them apart)."}
                for o in others]

    def _sync_wikilinks(self, nid: str) -> None:
        """Make this note's 'mentions' links match the [[links]] in its body."""
        row = self._row(nid)
        current = {r["dst"] for r in self.db.execute(
            "SELECT dst FROM edges WHERE src = ? AND origin = 'wikilink'", (nid,))}
        wanted = set()
        for title in wikilinks(row["body"]):
            target = self.db.execute(
                "SELECT id FROM nodes WHERE universe = ? AND title = ? COLLATE NOCASE "
                "ORDER BY kind = 'stub', created LIMIT 1", (row["universe"], title)).fetchone()
            if target and target["id"] == nid:
                continue  # a note mentioning itself
            tid = target["id"] if target else self._p_create(
                universe=row["universe"], space=None, kind="stub", title=title, summary="", body="",
                tags="", source=f"mentioned in {nid}", importance=0.3)
            wanted.add(tid)
            if tid not in current and not self._edge(nid, tid, "mentions"):
                self._p_link(nid, tid, "mentions", WIKILINK_WEIGHT, "", "wikilink")
        for dst in current - wanted:
            self._p_unlink(nid, dst, "mentions")

    def _relink(self, nid: str, exclude: set[str] = frozenset()) -> list[dict]:
        """Recompute this note's automatic links. Returns near-duplicate warnings."""
        row = self._row(nid)
        if row["kind"] == "stub":
            return []
        scored = self.sim.similar_to(row)
        deliberate = {r["other"] for r in self.db.execute(
            "SELECT CASE WHEN src = :id THEN dst ELSE src END AS other FROM edges "
            "WHERE (src = :id OR dst = :id) AND origin <> 'auto'", {"id": nid})}
        wanted = {}
        for oid, s in scored:
            if len(wanted) >= AUTO_LINK_MAX or s < AUTO_LINK_MIN:
                break
            if oid not in deliberate:
                wanted[oid] = round(min(1.0, s), 3)
        for e in self.db.execute("SELECT src, dst, rel, weight FROM edges WHERE (src = ? OR dst = ?) "
                                 "AND origin = 'auto'", (nid, nid)).fetchall():
            other = e["dst"] if e["src"] == nid else e["src"]
            if other in wanted and abs(wanted[other] - e["weight"]) < 0.02:
                del wanted[other]          # already linked with about the right strength
            else:
                self._p_unlink(e["src"], e["dst"], e["rel"])
        for oid, w in wanted.items():
            self._p_link(nid, oid, "related", w, "", "auto")

        dupes = []
        for oid, s in scored:
            if oid in exclude or s < AUTO_LINK_MIN:   # only plausibly similar notes get the content check
                continue
            s = max(s, self.sim.content_similarity(row, self._row(oid)))
            if s >= NEAR_DUPLICATE:
                dupes.append((oid, s))
        titles = self._titles([oid for oid, _ in dupes])
        return [{"type": "near_duplicate", "id": oid, "title": titles.get(oid), "similarity": s,
                 "message": f"This note is {round(s * 100)}% similar to '{titles.get(oid)}'. If they are "
                            f"the same thing, merge(keep_id, drop_id). Otherwise keep both."}
                for oid, s in dupes]

    # ============================================================ primitive, logged steps
    @contextmanager
    def _op(self):
        """Run one public action as a single batch and transaction (all or nothing)."""
        if self._batch is not None:   # already inside an action
            yield
            return
        self._touched = set()
        self._events = []
        self._edits = {}
        try:
            with self.db:
                # Take the write lock BEFORE picking the batch number. Otherwise two programs saving at the
                # same moment (MCP server, Studio, sync, stop hook) can both pick the same number, and one
                # undo would then reverse both saves.
                if not self.db.in_transaction:
                    self.db.execute("BEGIN IMMEDIATE")
                self._batch = self.db.execute("SELECT COALESCE(MAX(batch), 0) + 1 FROM history").fetchone()[0]
                yield
                self._tally_edits()
                self._prune(self._touched)
                self.refresh_embeddings(self._touched)
                self._record(self._events)
        finally:
            self._batch = None
            self._events = []
            self.sim.invalidate()

    def _p_create(self, *, universe: str, space, kind, title, summary, body, tags, source, importance,
                  keywords: str = "") -> str:
        nid, now = os.urandom(6).hex(), time.time()   # 12 random hex characters, like before
        self.db.execute(
            "INSERT INTO nodes(id, universe, space, kind, title, summary, body, tags, source, importance,"
            " created, updated, accessed, keywords) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (nid, universe, space, kind, title, summary, body, tags, source, importance, now, now, now, keywords))
        self._log("create", nid, {"title": title})
        self._events.append((nid, _sessions.CREATED))
        return nid

    def _p_update(self, nid: str, changes: dict) -> None:
        before = self._row(nid)
        sets = ", ".join(f"{k} = ?" for k in changes)
        self.db.execute(f"UPDATE nodes SET {sets}, updated = ?, version = version + 1 WHERE id = ?",
                        (*changes.values(), time.time(), nid))
        self._log("update", nid, {"before": dict(before)})
        filled = before["kind"] == "stub" and changes.get("kind", "stub") != "stub"   # a placeholder got its content
        self._events.append((nid, _sessions.CREATED if filled else _sessions.EDITED))

    # ============================================================ sessions (Phase 11)
    def _guarded(self, fn) -> None:
        """Run session bookkeeping so that it can never lose the user's save.

        It runs inside a SAVEPOINT: if it fails, only its own writes are rolled back. If SQLite
        rolled back the whole transaction (the savepoint is gone), the save really was lost, so we
        re-raise rather than report a save that did not happen."""
        if self.readonly:
            return
        was_in_tx = self.db.in_transaction
        try:
            self.db.execute("SAVEPOINT rec")
            fn()
            self.db.execute("RELEASE rec")
        except Exception:
            try:
                self.db.execute("ROLLBACK TO rec")
                self.db.execute("RELEASE rec")
            except Exception:
                pass
            if was_in_tx and not self.db.in_transaction:
                raise

    def _ensure_psession(self, now: int | None = None) -> int:
        """This process's session row (created if missing, e.g. after the Stop hook adopted it)."""
        now = int(now if now is not None else time.time())
        if self._prow is not None and now - self._plast > _sessions.IDLE_ROLLOVER:
            self._psid = "p:" + os.urandom(8).hex()           # long quiet gap: a new session begins
            self._summary_node = None                         # ...with no summary yet
        info = self.session_info
        # Always look the row up: the Stop hook may have adopted (deleted) our session meanwhile.
        self._prow = _sessions.ensure(self.db, self._psid, source=info["source"] or "moonstem",
                                      project=info["project"], title=info["title"], started=now)
        self._plast = now
        return self._prow

    def record_recalled(self, node_ids) -> None:
        """Note that these notes were handed to the AI as recalled memory (kind 3 events)."""
        ids = list(dict.fromkeys(node_ids))
        if ids and not self.readonly:
            with self.db:
                self._record([(n, _sessions.RECALLED) for n in ids])

    def _record(self, items) -> None:
        """Note which notes this process created / edited / opened. Never lets bookkeeping break a save."""
        items = list(dict.fromkeys(items))                       # one event per note and kind per action
        created = {n for n, k in items if k == _sessions.CREATED}
        items = [(n, k) for n, k in items if not (k == _sessions.EDITED and n in created)]
        if self.readonly or not items:
            return

        def write():
            now = int(time.time())
            self._ensure_psession(now)
            _sessions.add_events(self.db, self._prow, items, now)

        self._guarded(write)

    def sessions(self, limit: int = 20, project: str | None = None, include_empty: bool = False) -> list[dict]:
        """Recent sessions, newest first, with how many notes each created and edited."""
        return _sessions.list_sessions(self.db, limit, project, include_empty)

    def get_session(self, ref: str, limit: int = 50) -> dict:
        """One session (row id, session id or a unique prefix of it), its summary, the notes it
        touched and the sessions most like it."""
        row = _sessions.find(self.db, str(ref))
        if row is None:
            raise NotFound(f"no session matches {ref!r}; list them with sessions()")
        return {**dict(row), "summary_text": _sessions.summary_text(self.db, row),
                "notes": _sessions.session_notes(self.db, row["id"], limit),
                "related": self._related(row["id"], 5)}

    def related_sessions(self, ref: str, limit: int = 5) -> list[dict]:
        """Sessions most like this one (shared notes, same project, close in time), best first."""
        row = _sessions.find(self.db, str(ref))
        if row is None:
            raise NotFound(f"no session matches {ref!r}; list them with sessions()")
        return self._related(row["id"], limit)

    def _related(self, session_id: int, limit: int) -> list[dict]:
        return [{"id": r["id"], "sid": r["sid"], "project": r["project"], "title": r["title"],
                 "started": r["started"], "ended": r["ended"], "score": round(score, 3), "shared": shared}
                for r, score, shared in _sessions.related(self.db, session_id, limit)]

    def session_summary(self, text: str, ref: str | None = None) -> Node:
        """Write (or rewrite) the summary note of a session: one per session. Without `ref` it is
        this process's own session. Links the summary to the notes the session created or edited."""
        text = (text or "").strip()
        if not text:
            raise MoonstemError("summary is required")
        if self.readonly:
            raise MoonstemError("this memory is open read-only")
        _check_secrets(text)
        # Sorting sections commits on its own, which would end this action halfway: do it afterwards.
        deferred, self._defer_consolidate = self._defer_consolidate, True
        try:
            return self._session_summary(text, ref)
        finally:
            self._defer_consolidate = deferred
            if not deferred:
                self._maybe_consolidate("real")

    def _session_summary(self, text: str, ref: str | None) -> Node:
        with self._op():
            if ref:
                row = _sessions.find(self.db, str(ref))
                if row is None:
                    raise NotFound(f"no session matches {ref!r}; list them with sessions()")
                sid = row["id"]
            else:
                sid = self._ensure_psession()
                row = self.db.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
            nid = row["summary_node"]
            if not ref and not nid and self._summary_node:     # the Stop hook may have adopted our session row
                nid = self._summary_node
            if nid and not self.db.execute("SELECT 1 FROM nodes WHERE id = ?", (nid,)).fetchone():
                nid = None                                      # the summary note was forgotten
            name = next((c for c in (row["title"], row["project"]) if c and not find_secret(c)), "work session")
            name = _sessions._collapse(name, 60)
            at = datetime.fromtimestamp(row["started"])
            title = f"Session: {name} ({at:%b} {at.day})"
            if nid:
                node = self.update(nid, title=title, body=text, summary=auto_summary(text))
            else:
                node = self.remember(title, text, universe="real", space="projects", kind="session",
                                     source="claude", importance=0.4)
                nid = node.id
            if not ref:
                self._summary_node = nid
            targets = [r[0] for r in self.db.execute(
                "SELECT e.node_id FROM session_events e JOIN nodes n ON n.id = e.node_id "
                "WHERE e.session = ? AND e.kind IN (0, 1) AND e.node_id != ? AND n.universe = ? "
                "GROUP BY e.node_id ORDER BY MAX(e.last) DESC LIMIT 20", (sid, nid, node.universe))]
            for t in targets:
                if not self._edge(nid, t, "summarizes") and not self._edge(t, nid, "summarizes"):
                    self._p_link(nid, t, "summarizes", SUMMARY_EDGE_W, "", "manual")
            self._guarded(lambda: self.db.execute("UPDATE sessions SET summary_node = ? WHERE id = ?", (nid, sid)))
        return self._node(nid)

    def trail(self, node_id: str) -> list[dict]:
        """Which sessions created, edited or opened this note, oldest first."""
        self._row(node_id)
        return _sessions.node_trail(self.db, node_id)

    def _p_delete(self, nid: str) -> None:
        row = self._row(nid)
        edges = [dict(e) for e in self.db.execute(
            f"SELECT {_cols(_db.EDGE_COLS)} FROM edges WHERE src = ? OR dst = ?", (nid, nid))]
        # Deleting the note also removes (by foreign key) its learned ties, its session trail and its
        # place as a session summary: keep them too, so undo brings the note back whole.
        extra = {}
        try:
            extra = {
                "assoc": [dict(r) for r in self.db.execute(
                    "SELECT a, b, strength, uses, updated FROM associations WHERE a = ? OR b = ?", (nid, nid))],
                "events": [list(r) for r in self.db.execute(
                    "SELECT session, node_id, kind, n, first, last FROM session_events WHERE node_id = ?", (nid,))],
                "summary_of": [r[0] for r in self.db.execute("SELECT id FROM sessions WHERE summary_node = ?", (nid,))],
            }
        except sqlite3.OperationalError:
            pass                                   # an older file without these tables
        self.db.execute("DELETE FROM nodes WHERE id = ?", (nid,))
        self._log("delete", nid, {"node": dict(row), "edges": edges, **extra})

    def _p_link(self, src: str, dst: str, rel: str, weight: float, note: str, origin: str) -> None:
        prev = self._edge(src, dst, rel)
        self.db.execute(
            "INSERT INTO edges(src, dst, rel, weight, note, created, origin) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(src, dst, rel) DO UPDATE SET weight = excluded.weight, note = excluded.note, "
            "origin = excluded.origin", (src, dst, rel, weight, note, time.time(), origin))
        self._log("link", src, {"key": [src, dst, rel], "before": dict(prev) if prev else None, "origin": origin})

    def _p_unlink(self, src: str, dst: str, rel: str) -> None:
        row = self._edge(src, dst, rel)
        self.db.execute("DELETE FROM edges WHERE src = ? AND dst = ? AND rel = ?", (src, dst, rel))
        self._log("unlink", src, {"edge": dict(row)})

    def _reverse(self, op: str, nid: str, data: dict) -> None:
        if op == "sync":
            return                  # only a marker: "sync changed this note" (see sync.apply)
        if op == "create":
            self.db.execute("DELETE FROM nodes WHERE id = ?", (nid,))
        elif op == "update":
            before = data["before"]
            cols = [c for c in _db.NODE_COLS if c != "id"]
            self.db.execute(f"UPDATE nodes SET {', '.join(c + ' = ?' for c in cols)} WHERE id = ?",
                            (*(before.get(c, "") if c == "keywords" else before[c] for c in cols), nid))
        elif op == "delete":
            self._insert("nodes", data["node"])
            for e in data["edges"]:
                self._insert("edges", e)
            for a in data.get("assoc", []):
                if self.db.execute("SELECT COUNT(*) FROM nodes WHERE id IN (?, ?)", (a["a"], a["b"])).fetchone()[0] == 2:
                    self._insert("associations", a)
            for ev in data.get("events", []):      # a session pruned since then is simply skipped
                self.db.execute("INSERT OR IGNORE INTO session_events(session, node_id, kind, n, first, last) "
                                "SELECT ?, ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM sessions WHERE id = ?)",
                                (*ev, ev[0]))
            for sid in data.get("summary_of", []):
                self.db.execute("UPDATE sessions SET summary_node = ? WHERE id = ? AND summary_node IS NULL", (nid, sid))
        elif op == "link":
            src, dst, rel = data["key"]
            self.db.execute("DELETE FROM edges WHERE src = ? AND dst = ? AND rel = ?", (src, dst, rel))
            if data["before"]:
                self._insert("edges", data["before"])
        elif op == "unlink":
            self._insert("edges", data["edge"])

    def _tally_edits(self) -> None:
        """Count this action's edits per world and local day in meta (edits:<world>:<YYYYMMDD>). History
        keeps only each note's last few versions, so it can't say how many edits happened in a week."""
        if not self._edits:
            return
        day = datetime.now().strftime("%Y%m%d")
        cutoff = datetime.fromtimestamp(time.time() - 120 * 86400).strftime("%Y%m%d")
        for u, n in self._edits.items():
            self.db.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                            "value = CAST(value AS INTEGER) + excluded.value", (f"edits:{u}:{day}", str(n)))
            self.db.execute("DELETE FROM meta WHERE key LIKE ? AND key < ?", (f"edits:{u}:%", f"edits:{u}:{cutoff}"))
        self._edits = {}

    def _log(self, op: str, node_id: str, data: dict) -> None:
        if op == "update" and isinstance(data.get("before"), dict):
            u = data["before"].get("universe")
            self._edits[u] = self._edits.get(u, 0) + 1
        self.db.execute("INSERT INTO history(at, op, node_id, data, batch, session) VALUES (?,?,?,?,?,?)",
                        (time.time(), op, node_id, json.dumps(data), self._batch, self.session))
        self._touched.add(node_id)

    def _prune(self, node_ids: Iterable[str]) -> None:
        """Keep only the last MAX_VERSIONS actions of history per note."""
        for nid in node_ids:
            self.db.execute(
                "DELETE FROM history WHERE node_id = :id AND batch < (SELECT MIN(batch) FROM "
                "(SELECT DISTINCT batch FROM history WHERE node_id = :id ORDER BY batch DESC LIMIT :n))",
                {"id": nid, "n": MAX_VERSIONS})

    # ============================================================ meaning vectors (Phase 6)
    def refresh_embeddings(self, node_ids=None) -> int:
        """(Re)compute meaning-vectors for these notes (default: all) whose text changed.

        Derived data, like clusters: kept in sync automatically after every action and undo, never
        part of the undo history. A fingerprint of the encoded text tells whether a vector is stale.
        Returns how many vectors were (re)computed. Does nothing if meaning search isn't enabled.
        """
        emb = _semantic.get_embedder()
        if emb is None or self.readonly:
            return 0
        cols = _cols(_db.NODE_COLS)
        if node_ids is None:
            rows = self.db.execute(f"SELECT {cols} FROM nodes").fetchall()
        else:
            ids = list(node_ids)
            rows = []
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                rows += self.db.execute(f"SELECT {cols} FROM nodes WHERE id IN ({','.join('?' * len(chunk))})",
                                        chunk).fetchall()
        if not rows:
            return 0
        have = dict(self.db.execute("SELECT node_id, text_hash FROM embeddings"))
        done = 0
        for r in rows:
            text = _semantic_text(r)
            digest = _fingerprint(text)
            if have.get(r["id"]) == digest:
                continue
            vec = emb.encode(text).astype(emb.np.float16).tobytes()   # float16: half the space, same ranking
            self.db.execute("INSERT OR REPLACE INTO embeddings(node_id, model, text_hash, vec) VALUES (?,?,?,?)",
                            (r["id"], _semantic.MODEL, digest, vec))
            done += 1
        return done

    # ============================================================ small helpers
    def _row(self, node_id: str):
        row = self.db.execute(f"SELECT {_cols(_db.NODE_COLS)} FROM nodes WHERE id = ?", (node_id,)).fetchone()
        if not row:
            raise NotFound(f"no node with id '{node_id}'. Use search() to find ids.")
        return row

    def _node(self, node_id: str) -> Node:
        return Node.from_row(self._row(node_id))

    def _edge(self, src: str, dst: str, rel: str):
        return self.db.execute(f"SELECT {_cols(_db.EDGE_COLS)} FROM edges WHERE src = ? AND dst = ? AND rel = ?",
                               (src, dst, rel)).fetchone()

    def _titles(self, ids: list[str]) -> dict[str, str]:
        if not ids:
            return {}
        return {r["id"]: r["title"] for r in self.db.execute(
            f"SELECT id, title FROM nodes WHERE id IN ({','.join('?' * len(ids))})", ids)}

    def _insert(self, table: str, row: dict) -> None:
        if table == "edges" and self.db.execute(
                "SELECT COUNT(*) FROM nodes WHERE id IN (?, ?)", (row["src"], row["dst"])).fetchone()[0] < 2:
            return  # the other end of this link no longer exists, so skip it
        cols = list(row)
        self.db.execute(f"INSERT OR IGNORE INTO {table}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                        [row[c] for c in cols])


def _semantic_text(row) -> str:
    """The text a note's meaning-vector is computed from."""
    parts = (row["title"], row["summary"], (row["body"] or "")[:2000], row["tags"], row["keywords"])
    return "\n".join(p for p in parts if p)


def _words_list(value, split: bool = True) -> list[str]:
    """Tags/keywords as a list: a plain string is split into words (or kept whole), never into letters."""
    if value is None:
        return []
    if isinstance(value, str):
        return value.split() if split else [value]
    return [str(v) for v in value]


def _retarget_wikilinks(body: str, old_titles: set[str], new_title: str) -> str:
    """Point [[old title]] / [[old title|shown text]] at new_title (case-insensitive), keeping shown text."""
    olds = {t.strip().lower() for t in old_titles if t and t.strip()}
    if not olds:
        return body

    def swap(m):
        return f"[[{new_title}{m.group(2) or ''}]]" if m.group(1).strip().lower() in olds else m.group(0)
    return re.sub(r"\[\[([^\]|#\n]+)([#|][^\]\n]*)?\]\]", swap, body)


def _touched_ids(entries, deliberate_only: bool = False) -> set[str]:
    """Every note id a set of history entries touched (the note itself, plus both ends of links).

    deliberate_only skips automatic links: another session's note auto-linking to yours is a side
    effect, not an edit of your note, so it shouldn't block you from undoing. A 'sync' entry (another
    computer's version written in by sync.apply) is a real change and does count.
    """
    ids = set()
    for h in entries:
        data = json.loads(h["data"])
        auto = data.get("origin") == "auto" or (h["op"] == "unlink" and data["edge"].get("origin") == "auto")
        if deliberate_only and h["op"] in ("link", "unlink") and auto:
            continue
        ids.add(h["node_id"])
        if h["op"] == "link":
            ids.update(data["key"][:2])
        elif h["op"] == "unlink":
            ids.update((data["edge"]["src"], data["edge"]["dst"]))
    return ids


def _clamp(x: float) -> float:
    return min(1.0, max(0.0, float(x)))


def _rel(rel: str) -> str:
    return normalize_name(rel).replace("-", "_") or "related"


def _cols(cols: Iterable[str]) -> str:
    return ", ".join(cols)


def _fingerprint(text: str) -> str:
    import hashlib   # loaded only when saving: the read-only hook never needs it
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
