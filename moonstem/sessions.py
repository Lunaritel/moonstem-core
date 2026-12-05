"""Sessions: where each note came from, and how sessions connect (Phase 11).

A *session* is one stretch of work with an AI: a Claude Code conversation, or one Moonstem
process when we can't tell. Notes keep a small trail of *events* per session:
created, edited, opened (and later recalled). Events are coalesced: one row per
(session, note, kind) with a counter and the first/last second, so editing a note 50 times in
one session costs one tiny row, not 50. Times are whole seconds because smaller numbers
take fewer bytes on disk.

Two ways a note gets its session:
  1. Live: the Vault records an event (under a process session `p:<hex>`) whenever it creates
     or edits a note. That works for every client (Claude Code, OpenCode, desktop app, Studio).
  2. Exact: the Stop hook reads the conversation log. It knows Claude Code's real session id,
     the project folder and the title, and finds which notes this conversation saved. Those
     events are then *adopted* from the process session into the real one.

Undo and the trail: undo() reverses the note, not its history. Undoing an edit leaves the
'edited' event (the edit did happen in that session). Undoing a forget restores the note but
not its trail (deleting a note cascades its events away). Likewise, undoing the forget of a session's
summary note brings the note back but leaves sessions.summary_node empty. All deliberate and kept simple.
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .guard import find_secret

CREATED, EDITED, OPENED, RECALLED = 0, 1, 2, 3
KIND_NAMES = {CREATED: "created", EDITED: "edited", OPENED: "opened", RECALLED: "recalled"}

IDLE_ROLLOVER = 4 * 3600          # a long-running process starts a new session after 4 quiet hours
RECALL_KEEP_DAYS = 90               # 'recalled' events (the noisiest kind) are dropped after this
PRUNE_AFTER_DAYS = 30             # sessions with no events and no summary are dropped after this
MAX_READ = 8 * 1024 * 1024        # most of a conversation log we read in one go
_ID = re.compile(r"\[id:([0-9a-f]{12})\]")
_WRITE_TOOLS = ("memory_remember", "memory_remember_many", "memory_update", "memory_merge", "memory_session_summary")
SUMMARY_MAX = 600                 # the automatic fallback summary never grows past this
RELATED_NOTES_CAP = 500           # most of a session's own notes considered when looking for related sessions
RECALL_W = 0.5                    # a recalled note says less about a session than one it wrote or opened
SAME_PROJECT_W, TIME_W, TIME_TAU_H = 0.5, 0.5, 168.0
SAME_PROJECT_WINDOW_H = 24.0      # with nothing shared, same project counts as related only this close in time


# ============================================================ project names
def project_name(cwd: str | None) -> str:
    """A short folder name for a working directory. Never the full path: paths are personal.

    A git worktree resolves to its main repository's folder name, an Orca workspace
    (`.../workspaces/<Repo>/<worktree>`) to <Repo>, the Claude desktop app's scratch folders to
    "scratch", and the home folder itself to "".
    """
    if not cwd:
        return ""
    parts = [x for x in cwd.replace("\\", "/").split("/") if x]
    low = [x.lower() for x in parts]
    if not parts:
        return ""
    if "scratch-workspaces" in low:
        return "scratch"
    try:
        if Path(cwd).resolve() == Path.home().resolve():
            return ""
    except OSError:
        pass
    root = _git_root(cwd)
    if root:
        return _clip(root)
    if "workspaces" in low and low.index("workspaces") + 1 < len(parts):
        return _clip(parts[low.index("workspaces") + 1])
    return _clip(parts[-1])


def _clip(name: str, n: int = 60) -> str:
    return name.strip()[:n]


def _git_root(cwd: str) -> str:
    try:
        d = Path(cwd)
        for _ in range(12):
            g = d / ".git"
            if g.is_dir():
                return d.name
            if g.is_file():
                m = re.match(r"gitdir:\s*(.+)", g.read_text(encoding="utf-8", errors="replace").strip())
                gd = m.group(1).replace("\\", "/") if m else ""
                if "/.git/worktrees/" in gd:
                    return gd.split("/.git/worktrees/")[0].rstrip("/").rsplit("/", 1)[-1]
                return d.name
            if d.parent == d:
                break
            d = d.parent
    except OSError:
        pass
    return ""


# ============================================================ writing
def ensure(db: sqlite3.Connection, sid: str, *, source: str = "", project: str = "", title: str = "",
           started: int | None = None, ended: int | None = None, inferred: bool = False,
           force_title: bool = False) -> int:
    """Create the session if new, else widen its time range and fill in blank details. Returns its row id.

    A title only fills an empty one, unless force_title (a title the user chose) overwrites it."""
    now = int(time.time())
    started = int(started if started is not None else now)
    ended = int(ended if ended is not None else started)
    db.execute(
        "INSERT INTO sessions(sid, source, project, title, started, ended, inferred) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(sid) DO UPDATE SET "
        "source = CASE WHEN excluded.source != '' THEN excluded.source ELSE source END, "
        "project = CASE WHEN excluded.project != '' THEN excluded.project ELSE project END, "
        f"title = CASE WHEN excluded.title != '' AND ({int(force_title)} OR title = '') THEN excluded.title ELSE title END, "
        "started = MIN(started, excluded.started), ended = MAX(ended, excluded.ended)",
        (sid, source, project, title[:120], started, ended, int(inferred)))
    return db.execute("SELECT id FROM sessions WHERE sid = ?", (sid,)).fetchone()[0]


def add_events(db: sqlite3.Connection, session: int, items: Iterable[tuple[str, int]], at: int | None = None) -> int:
    """Record (note id, kind) pairs. Repeats just bump a counter. Notes that no longer exist are skipped.
    Returns how many events were recorded."""
    at = int(at if at is not None else time.time())
    any_ = 0
    for node_id, kind in items:
        cur = db.execute(
            "INSERT INTO session_events(session, node_id, kind, n, first, last) "
            "SELECT ?, ?, ?, 1, ?, ? WHERE EXISTS (SELECT 1 FROM nodes WHERE id = ?) "
            "ON CONFLICT(session, node_id, kind) DO UPDATE SET n = n + 1, last = MAX(last, excluded.last)",
            (session, node_id, kind, at, at, node_id))
        any_ += max(cur.rowcount, 0)
    if any_:
        db.execute("UPDATE sessions SET ended = MAX(ended, ?), started = MIN(started, ?) WHERE id = ?", (at, at, session))
    return any_


def move_events(db: sqlite3.Connection, from_node: str, to_node: str) -> None:
    """When two notes are merged, the kept note inherits the dropped one's trail."""
    rows = db.execute("SELECT session, kind, n, first, last FROM session_events WHERE node_id = ?", (from_node,)).fetchall()
    for r in rows:
        db.execute(
            "INSERT INTO session_events(session, node_id, kind, n, first, last) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(session, node_id, kind) DO UPDATE SET n = n + excluded.n, "
            "first = MIN(first, excluded.first), last = MAX(last, excluded.last)",
            (r["session"], to_node, r["kind"], r["n"], r["first"], r["last"]))
    db.execute("DELETE FROM session_events WHERE node_id = ?", (from_node,))


_P_RANGE = "s.sid >= 'p:' AND s.sid < 'p;'"      # every process session id, without listing them


def adopt(db: sqlite3.Connection, real: int, node_ids: Iterable[str], window: tuple[int, int] | None = None) -> int:
    """Move events about these notes out of process sessions (`p:...`) into session `real`.

    With a `window` (the time span of the conversation turn that saved those notes) only events
    that overlap it are taken, so an older session's history of the same note stays where it was.
    Process sessions touched that way also hand over their other events inside the window: that
    catches stubs created along the way. Process sessions left empty are deleted. Returns how
    many event rows moved.
    """
    node_ids = list(dict.fromkeys(node_ids))
    if not node_ids:
        return 0
    where = f"{_P_RANGE} AND s.id != ?"
    args: list = [real]
    if window:
        where += " AND s.ended >= ? AND e.last >= ? AND e.first <= ?"
        args += [window[0], window[0], window[1]]
    moved = 0
    touched: set[int] = set()
    for i in range(0, len(node_ids), 400):
        chunk = node_ids[i:i + 400]
        rows = db.execute(
            f"SELECT e.session, e.node_id, e.kind, e.n, e.first, e.last FROM session_events e "
            f"JOIN sessions s ON s.id = e.session "
            f"WHERE {where} AND e.node_id IN ({','.join('?' * len(chunk))}) AND e.kind IN (0, 1)",
            (*args, *chunk)).fetchall()
        moved += _move(db, real, rows, touched)
    if window and touched:
        lo, hi = window
        for group in _chunks(sorted(touched), 400):
            rows = db.execute(
                f"SELECT session, node_id, kind, n, first, last FROM session_events "
                f"WHERE session IN ({','.join('?' * len(group))}) AND first >= ? AND last <= ?",
                (*group, lo, hi)).fetchall()
            moved += _move(db, real, rows, touched)
    for group in _chunks(sorted(touched), 400):
        written = set(node_ids)
        carried = [r[0] for r in db.execute(
            f"SELECT summary_node FROM sessions WHERE id IN ({','.join('?' * len(group))}) "
            f"AND summary_node IS NOT NULL ORDER BY ended DESC", group) if r[0] in written]
        if carried:                        # a summary written in this turn belongs to the real session
            db.execute("UPDATE sessions SET summary_node = ? WHERE id = ? AND summary_node IS NULL",
                       (carried[0], real))
        db.execute(
            f"DELETE FROM sessions WHERE id IN ({','.join('?' * len(group))}) "
            f"AND NOT EXISTS (SELECT 1 FROM session_events e WHERE e.session = sessions.id)", group)
    if moved:
        db.execute("UPDATE sessions SET ended = MAX(ended, (SELECT MAX(last) FROM session_events WHERE session = ?)),"
                   " started = MIN(started, (SELECT MIN(first) FROM session_events WHERE session = ?)) WHERE id = ?",
                   (real, real, real))
    return moved


def _chunks(items: list, n: int):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _move(db, real: int, rows, touched: set[int]) -> int:
    for r in rows:
        db.execute(
            "INSERT INTO session_events(session, node_id, kind, n, first, last) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(session, node_id, kind) DO UPDATE SET n = n + excluded.n, "
            "first = MIN(first, excluded.first), last = MAX(last, excluded.last)",
            (real, r["node_id"], r["kind"], r["n"], r["first"], r["last"]))
        db.execute("DELETE FROM session_events WHERE session = ? AND node_id = ? AND kind = ?",
                   (r["session"], r["node_id"], r["kind"]))
        touched.add(r["session"])
    return len(rows)


def prune(db: sqlite3.Connection, days: int = PRUNE_AFTER_DAYS) -> int:
    """Drop old recall events, then old sessions that hold nothing (no events, no summary). Keeps the file small."""
    db.execute("DELETE FROM session_events WHERE kind = ? AND last < ?",
               (RECALLED, int(time.time()) - RECALL_KEEP_DAYS * 86400))
    cur = db.execute(
        "DELETE FROM sessions WHERE ended < ? AND summary_node IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM session_events e WHERE e.session = sessions.id)",
        (int(time.time()) - days * 86400,))
    return cur.rowcount


# ============================================================ reading
def list_sessions(db: sqlite3.Connection, limit: int = 20, project: str | None = None,
                  include_empty: bool = False) -> list[dict]:
    """Recent sessions. Ones with no events and no summary note are hidden unless include_empty."""
    sql = ("SELECT s.id, s.sid, s.source, s.project, s.title, s.started, s.ended, s.inferred, s.summary_node, "
           "(SELECT COUNT(*) FROM session_events e WHERE e.session = s.id AND e.kind = 0) AS created, "
           "(SELECT COUNT(*) FROM session_events e WHERE e.session = s.id AND e.kind = 1) AS edited "
           "FROM sessions s")
    args: list = []
    conds = []
    if not include_empty:
        conds.append("(s.summary_node IS NOT NULL OR EXISTS (SELECT 1 FROM session_events e WHERE e.session = s.id))")
    if project:
        conds.append("s.project = ?")
        args.append(project)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    return [dict(r) for r in db.execute(sql + " ORDER BY s.ended DESC, s.id DESC LIMIT ?", (*args, limit))]


def find(db: sqlite3.Connection, ref: str):
    """A session row by row id, full sid, or unique sid prefix (or None)."""
    if ref.isdigit():
        row = db.execute("SELECT * FROM sessions WHERE id = ?", (int(ref),)).fetchone()
        if row:
            return row
    rows = db.execute("SELECT * FROM sessions WHERE sid = ? OR sid LIKE ? ESCAPE '\\' LIMIT 2",
                      (ref, ref.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")).fetchall()
    return rows[0] if len(rows) == 1 else None


def session_notes(db: sqlite3.Connection, session: int, limit: int = 50) -> list[dict]:
    rows = db.execute(
        "SELECT e.node_id, n.title, e.kind, e.n, e.first, e.last FROM session_events e "
        "JOIN nodes n ON n.id = e.node_id WHERE e.session = ? ORDER BY e.first, e.kind LIMIT ?", (session, limit))
    return [{**dict(r), "kind": KIND_NAMES[r["kind"]]} for r in rows]


def node_trail(db: sqlite3.Connection, node_id: str) -> list[dict]:
    """Everything that happened to a note, per session, oldest first."""
    rows = db.execute(
        "SELECT s.id AS session, s.sid, s.project, s.title, s.inferred, e.kind, e.n, e.first, e.last "
        "FROM session_events e JOIN sessions s ON s.id = e.session WHERE e.node_id = ? ORDER BY e.first, e.kind",
        (node_id,))
    return [{**dict(r), "kind": KIND_NAMES[r["kind"]]} for r in rows]


def related(db: sqlite3.Connection, session_id: int, limit: int = 5) -> list[tuple[sqlite3.Row, float, int]]:
    """Sessions most like this one, computed on demand (nothing is stored): [(row, score, shared notes)].

    score = sum over shared notes of 1/log2(1+df)   (df = how many sessions touched that note, so a
                                                     rare shared note counts more than a common one)
          + 0.5 if both are in the same project
          + 0.5 * exp(-gap_hours / 168)             (closer in time is more related)
    A recalled note counts half as much as one that was created, edited or opened. Only sessions
    sharing a note, or in the same project within a day of each other, are listed."""
    me = db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if me is None or limit <= 0:
        return []
    mine = {r[0]: r[1] for r in db.execute(
        "SELECT node_id, MAX(CASE kind WHEN 3 THEN ? ELSE 1.0 END) FROM session_events WHERE session = ? "
        "GROUP BY node_id ORDER BY MAX(last) DESC LIMIT ?", (RECALL_W, session_id, RELATED_NOTES_CAP))}
    shared: dict[int, list[float]] = {}               # other session -> weights of the notes shared with it
    for chunk in _chunks(list(mine), 400):
        by_node: dict[str, list[tuple[int, float]]] = {}
        for sess, nid, w in db.execute(
                f"SELECT session, node_id, MAX(CASE kind WHEN 3 THEN ? ELSE 1.0 END) FROM session_events "
                f"WHERE node_id IN ({','.join('?' * len(chunk))}) AND session != ? GROUP BY session, node_id",
                (RECALL_W, *chunk, session_id)):
            by_node.setdefault(nid, []).append((sess, w))
        for nid, others in by_node.items():
            idf = 1.0 / math.log2(2 + len(others))     # df = the others + this session
            for sess, w in others:
                shared.setdefault(sess, []).append(idf * min(w, mine[nid]))
    candidates = set(shared)
    if me["project"]:
        slack = int(SAME_PROJECT_WINDOW_H * 3600)
        candidates.update(r[0] for r in db.execute(
            "SELECT s.id FROM sessions s WHERE s.project = ? AND s.id != ? AND s.ended >= ? AND s.started <= ? "
            "AND (s.summary_node IS NOT NULL OR EXISTS (SELECT 1 FROM session_events e WHERE e.session = s.id)) "
            "LIMIT 100", (me["project"], session_id, me["started"] - slack, me["ended"] + slack)))
    out = []
    for chunk in _chunks(sorted(candidates), 400):
        for row in db.execute(f"SELECT * FROM sessions WHERE id IN ({','.join('?' * len(chunk))})", chunk):
            gap_h = max(0, row["started"] - me["ended"], me["started"] - row["ended"]) / 3600
            same = bool(me["project"]) and row["project"] == me["project"]
            if row["id"] not in shared and not (same and gap_h < SAME_PROJECT_WINDOW_H):
                continue
            score = (sum(shared.get(row["id"], ())) + (SAME_PROJECT_W if same else 0.0)
                     + TIME_W * math.exp(-gap_h / TIME_TAU_H))
            out.append((row, score, len(shared.get(row["id"], ()))))
    out.sort(key=lambda t: (-t[1], -t[0]["ended"], t[0]["id"]))
    return out[:limit]


def summary_text(db: sqlite3.Connection, row) -> str:
    """The best summary we have: the note Claude wrote, else the automatic one, else ''."""
    if row["summary_node"]:
        n = db.execute("SELECT body, summary FROM nodes WHERE id = ?", (row["summary_node"],)).fetchone()
        if n and (n["body"] or n["summary"]):
            return n["body"] or n["summary"]
    return row["summary"] or ""


def _collapse(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def first_prompts(path: Path, n: int = 3) -> list[str]:
    """The first `n` things the user typed in a conversation log (whitespace collapsed, ~80 chars each).
    Reads from the start and stops as soon as it has them, so it stays cheap on long logs."""
    out: list[str] = []
    try:
        with open(path, "rb") as f:
            read = 0
            for raw in f:
                read += len(raw)
                if read > MAX_READ:
                    break
                if b'"user"' not in raw:
                    continue
                try:
                    e = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if not isinstance(e, dict) or e.get("type") != "user" or e.get("isMeta") or e.get("isSidechain"):
                    continue
                content = (e.get("message") or {}).get("content")
                if isinstance(content, list):
                    if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                        continue
                    content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
                if not isinstance(content, str):
                    continue
                text = _collapse(content, 80)
                if not text or text.startswith("<"):       # empty, or a command / system message
                    continue
                if find_secret(content) or find_secret(text):   # never copy a secret into a summary
                    continue
                out.append(text)
                if len(out) >= n:
                    break
    except OSError:
        pass
    return out


def fallback_summary(db: sqlite3.Connection, row, prompts: list[str]) -> str:
    """'<title>. Asked: p1; p2; p3. Notes: t1, t2 ...' (extractive: only the user's own words and note titles)."""
    title = _collapse(row["title"], 120)
    if not title or find_secret(row["title"]):
        title = _collapse(row["project"], 120)
    if not title or find_secret(title):
        title = "Session"
    text = title.rstrip(".") + "."
    if prompts:
        text += " Asked: " + "; ".join(prompts[:3]) + "."
    titles = [r[0] for r in db.execute(
        "SELECT n.title FROM session_events e JOIN nodes n ON n.id = e.node_id "
        "WHERE e.session = ? AND e.kind IN (0, 1) GROUP BY n.id ORDER BY MIN(e.first), n.created LIMIT 8", (row["id"],))]
    if titles:
        text += " Notes: " + ", ".join(_collapse(t, 60) for t in titles) + "."
    return text[:SUMMARY_MAX]


def finish(db: sqlite3.Connection, sid: str, transcript: Path | None) -> bool:
    """SessionEnd: give a session that has no summary an automatic one, if it did anything.
    Returns True if one was written."""
    row = db.execute("SELECT * FROM sessions WHERE sid = ?", (sid,)).fetchone()
    if row is None or row["summary_node"] or row["summary"]:
        return False
    changed = db.execute("SELECT COUNT(*) FROM session_events WHERE session = ? AND kind IN (0, 1)",
                         (row["id"],)).fetchone()[0]
    prompts = first_prompts(transcript, 3) if transcript and transcript.is_file() else []
    if not changed and len(prompts) < 3:
        return False
    with db:
        db.execute("UPDATE sessions SET summary = ? WHERE id = ?", (fallback_summary(db, row, prompts), row["id"]))
    return True


# ============================================================ recall spool (hook -> Stop hook)
SPOOL = "recall.spool"
SPOOL_MAX = 256 * 1024            # a spool this big is not appended to (the Stop hook is behind)
STALE_WORK = 10 * 60              # a claimed file older than this belongs to a hook that died


def spool_recall(directory: Path, sid: str, ids: list[str]) -> bool:
    """Called by the per-message hook (which must not write the database): note which notes it
    attached to this session, as one JSON line. Returns True if a line was written."""
    if not sid or not ids:
        return False
    path = Path(directory) / SPOOL
    try:
        if path.exists() and path.stat().st_size >= SPOOL_MAX:
            return False
        line = json.dumps({"sid": sid, "t": int(time.time()), "ids": list(dict.fromkeys(ids))[:50]}) + "\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
        return True
    except OSError:
        return False


def ingest_spool(db: sqlite3.Connection, directory: Path) -> int:
    """The Stop hook's side: claim the spool (an atomic rename, so a hook appending at the same time
    starts a fresh file), add kind-3 events, delete what was read. Also finishes work files left by
    a Stop hook that died more than STALE_WORK seconds ago. Returns events added."""
    directory = Path(directory)
    spool = directory / SPOOL
    work: list[Path] = []

    def claim(src: Path) -> None:
        """Rename to a name nobody else uses (pid + random: pids get reused) and mark it fresh,
        so a second Stop hook doesn't take it for a dead one. The rename is atomic: only one wins."""
        mine = directory / f"{SPOOL}.{os.getpid()}-{os.urandom(4).hex()}.work"
        try:
            os.replace(src, mine)
            os.utime(mine)
            work.append(mine)
        except OSError:
            pass                               # nothing to claim, or another Stop hook just did

    claim(spool)
    cutoff = time.time() - STALE_WORK
    try:
        stale = [p for p in sorted(directory.glob(SPOOL + ".*.work"))[:20]
                 if p not in work and p.stat().st_mtime < cutoff]
    except OSError:
        stale = []
    for p in stale:
        claim(p)
    added = 0
    for p in work:
        by_sid: dict[str, list[tuple[int, list[str]]]] = {}
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                e = json.loads(line)
                sid, t, ids = str(e["sid"]), int(e["t"]), [i for i in e["ids"] if isinstance(i, str)]
            except (ValueError, KeyError, TypeError):
                continue                       # a torn or foreign line: skip it, keep the rest
            by_sid.setdefault(sid, []).append((t, ids))
        with db:
            for sid, lines in by_sid.items():
                lo = min(t for t, _ in lines)
                row = ensure(db, sid, source="claude-code", started=lo, ended=lo)
                for t, ids in lines:
                    added += add_events(db, row, [(i, RECALLED) for i in ids], t)
        try:
            p.unlink()
        except OSError:
            pass
    return added


# ============================================================ the conversation log (Stop hook)
def _ts(value) -> int | None:
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
    except (ValueError, TypeError):
        return None


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def parse_transcript(path: Path, pos: int = 0) -> dict:
    """Read the part of a Claude Code conversation log we haven't seen yet (from byte `pos`).

    Returns the session id, working folder, a title, the time span, the ids of notes Claude
    *wrote* (saved, updated, merged) and where to continue next time.
    """
    out = {"sid": "", "cwd": "", "title": "", "title_custom": False, "first": None, "last": None,
           "written": [], "pos": pos}
    size = path.stat().st_size
    with open(path, "rb") as f:
        if pos > size:                     # the log was replaced by a shorter one: start over
            pos = 0
        if pos > 0:
            f.seek(pos - 1)
            if f.read(1) != b"\n":         # not at a line start: the log was replaced by a longer one
                pos = 0
        f.seek(pos)
        chunk = f.read(MAX_READ)
        cut = chunk.rfind(b"\n")
        if cut < 0:
            out["pos"] = pos
            if len(chunk) >= MAX_READ:     # one monster line: skip to its end, or wait if it isn't finished
                at = pos + len(chunk)
                while True:
                    block = f.read(1 << 20)
                    if not block:
                        break
                    k = block.find(b"\n")
                    if k >= 0:
                        out["pos"] = at + k + 1
                        break
                    at += len(block)
            return out
    out["pos"] = pos + cut + 1
    # NOTE: a tool_use and its tool_result that land on opposite sides of a MAX_READ boundary are
    # not paired (`uses` lives for one call), so that one save can be missed by adoption. Rare
    # (only huge logs) and harmless: the note just stays under its process session.
    scan = TranscriptScan()
    for raw in chunk[:cut].split(b"\n"):
        scan.feed(raw)
    res = scan.result()
    out.update({k: res[k] for k in ("sid", "cwd", "title", "title_custom", "first", "last", "written")})
    return out


_OPEN_TOOLS = ("memory_get", "memory_get_many")
MAX_PENDING_USES = 256            # tool calls waiting for their result; the oldest are forgotten past this


class TranscriptScan:
    """Reads a conversation log one line at a time (`feed`), pairing each Moonstem tool_use with its
    tool_result. Shared by the Stop hook (parse_transcript) and the backfill sweep.

    result() gives: sid, cwd, title, title_custom, first/last timestamps, `written` (ids of notes
    saved, updated or merged) and `touched`: {(note id, kind): [times, first, last]} for kinds
    CREATED / EDITED / OPENED, timed by the tool_result line."""

    def __init__(self) -> None:
        self.out = {"sid": "", "cwd": "", "title": "", "title_custom": False, "first": None, "last": None}
        self.uses: dict[str, tuple[str, dict]] = {}
        self.written: dict[str, None] = {}
        self.touched: dict[tuple[str, int], list] = {}
        self.last_prompt = ""

    def pending(self) -> list[str]:
        return list(self.uses)

    def feed(self, raw: bytes) -> None:
        out = self.out
        try:
            e = json.loads(raw)
        except ValueError:                 # torn line, bad JSON or not UTF-8: skip it, keep the rest
            return
        if not isinstance(e, dict):
            return
        out["sid"] = out["sid"] or e.get("sessionId") or ""
        out["cwd"] = out["cwd"] or e.get("cwd") or ""
        t = _ts(e.get("timestamp"))
        if t is not None:
            out["first"] = t if out["first"] is None else min(out["first"], t)
            out["last"] = t if out["last"] is None else max(out["last"], t)
        kind = e.get("type")
        if kind == "custom-title" and e.get("customTitle"):
            out["title"], out["title_custom"] = str(e["customTitle"]), True
        elif kind == "last-prompt" and e.get("lastPrompt"):
            self.last_prompt = str(e["lastPrompt"])
        content = (e.get("message") or {}).get("content")
        if not isinstance(content, list):
            return
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and "moonstem" in str(b.get("name", "")):
                tool = str(b["name"]).rsplit("__", 1)[-1]
                if tool in _WRITE_TOOLS or tool in _OPEN_TOOLS:
                    self.uses[b.get("id", "")] = (tool, b.get("input") or {})
                    while len(self.uses) > MAX_PENDING_USES:          # calls that never got a result
                        del self.uses[next(iter(self.uses))]
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in self.uses:
                tool, inp = self.uses.pop(b["tool_use_id"])           # a failed call is dropped, not kept
                if b.get("is_error"):
                    continue
                if tool in _OPEN_TOOLS:
                    ids = inp.get("ids") if tool == "memory_get_many" else [inp.get("id")]
                    pairs = [(i, OPENED) for i in (ids if isinstance(ids, list) else [])
                             if isinstance(i, str) and re.fullmatch(r"[0-9a-f]{12}", i)]
                else:
                    k = EDITED if tool in ("memory_update", "memory_merge") else CREATED
                    pairs = [(i, k) for i in _written_ids(tool, inp, _result_text(b.get("content")))]
                    for i, _ in pairs:
                        self.written[i] = None
                for key in pairs:
                    cur = self.touched.setdefault(key, [0, t, t])
                    cur[0] += 1
                    if t is not None:
                        cur[1] = t if cur[1] is None else min(cur[1], t)
                        cur[2] = t if cur[2] is None else max(cur[2], t)

    def result(self) -> dict:
        out = dict(self.out)
        out["written"] = list(self.written)
        out["touched"] = self.touched
        from .guard import find_secret
        if out["title"] and out.get("title_custom") and find_secret(out["title"]):
            out["title"], out["title_custom"] = "", False     # a title you typed is checked too (it is synced)
        if not out["title"] and self.last_prompt:
            title = " ".join(self.last_prompt.split())[:80]
            # titles go into backups, the sync file on GitHub and the Studio: never one holding a secret
            out["title"] = "" if find_secret(" ".join(self.last_prompt.split())) else title
        return out


def _written_ids(tool: str, inp: dict, text: str) -> list[str]:
    ok = re.compile(r"[0-9a-f]{12}")
    if tool == "memory_update":
        return [inp["id"]] if ok.fullmatch(str(inp.get("id", ""))) else []
    if tool == "memory_merge":
        return [inp["keep_id"]] if ok.fullmatch(str(inp.get("keep_id", ""))) else []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    if tool in ("memory_remember", "memory_session_summary"):
        return [data["id"]] if isinstance(data, dict) and ok.fullmatch(str(data.get("id", ""))) else []
    if tool == "memory_remember_many" and isinstance(data, dict):
        return [m.group(1) for s in data.get("notes") or [] if isinstance(s, str) for m in [_ID.search(s)] if m]
    return []


def ingest(db: sqlite3.Connection, data: dict) -> dict:
    """The Stop hook's job: learn this conversation's session, and adopt the notes it saved."""
    sid, path = data.get("session_id") or "", Path(data.get("transcript_path") or "")
    if not sid or not path.is_file():
        return {}
    row = db.execute("SELECT id, tpos FROM sessions WHERE sid = ?", (sid,)).fetchone()
    info = parse_transcript(path, row["tpos"] if row else 0)
    with db:
        real = ensure(db, sid, source="claude-code", project=project_name(info["cwd"] or data.get("cwd") or ""),
                      title=info["title"], started=info["first"], ended=info["last"],
                      force_title=info["title_custom"])
        moved = 0
        if info["written"]:
            window = (info["first"] - 5, info["last"] + 5) if info["first"] is not None and info["last"] is not None else None
            moved = adopt(db, real, info["written"], window)
        db.execute("UPDATE sessions SET tpos = ? WHERE id = ?", (info["pos"], real))
    return {"session": real, "written": len(info["written"]), "moved": moved}


# ============================================================ sync (Phase 11c)
_TEXT_FIELDS = ("source", "project", "title", "summary", "summary_node")


def merge_synced(local_sessions: list[dict], remote_sessions: list[dict], local_events: list, remote_events: list,
                 node_ids, now: float | None = None, base_sessions: list[dict] | None = None,
                 base_events: list | None = None) -> tuple[list[dict], list[list]]:
    """Merge two computers' sessions and events (the backup format: events are [sid, node, kind, n, first, last]).

    Sessions are matched by sid: started = earliest, ended = latest, inferred = min; each text field (title,
    project, source, summary, summary_node) goes to the side that changed it since the last sync (`base_*`),
    and if both did, or there is no base, to the non-empty / later / larger value, identically on both
    computers. Events are matched by (sid, node, kind): n = max, first = min, last = max.
    With a base, a session or event that this computer removed (e.g. adopted into a real session) and the
    other side left untouched is removed too; without one the two are simply united.
    Then, like prune(): events about vanished notes go (a note deleted on one computer takes its trail with
    it), so do old recall events, old sessions left with no events and no summary, and the 'created' events
    of guessed (inferred) sessions for notes a real session created. Pure: touches no database.
    """
    now = int(now if now is not None else time.time())
    node_ids = set(node_ids)
    def by(rows):       # a summary_node whose note is gone counts as empty (on every side, base included)
        return {r["sid"]: {**r, "summary_node": r.get("summary_node") if r.get("summary_node") in node_ids else None}
                for r in rows or []}
    L, R, B = by(local_sessions), by(remote_sessions), by(base_sessions)
    sess: dict[str, dict] = {}
    for sid in set(L) | set(R):
        l, r, b = L.get(sid), R.get(sid), B.get(sid)
        if l is None or r is None:
            one, was = (l or r), b
            if was is not None and one == was:
                continue                                    # removed on the other computer, untouched here
            sess[sid] = dict(one)
            continue
        row = dict(l)
        for k in _TEXT_FIELDS:
            lv, rv, bv = l.get(k), r.get(k), (b.get(k) if b else None)
            if lv == rv:
                row[k] = lv
            elif b is not None and lv == bv:
                row[k] = rv
            elif b is not None and rv == bv:
                row[k] = lv
            else:
                row[k] = max((lv, rv), key=lambda v: (bool(v), l["ended"] if v == lv else r["ended"], str(v or "")))
        row["started"] = min(l["started"], r["started"])
        row["ended"] = max(l["ended"], r["ended"])
        row["inferred"] = min(l.get("inferred", 0), r.get("inferred", 0))
        sess[sid] = row
    for cur in sess.values():
        if cur.get("summary_node") not in node_ids:
            cur["summary_node"] = None
    keyed = lambda evs: {(e[0], e[1], e[2]): e for e in evs or []}
    LE, RE, BE = keyed(local_events), keyed(remote_events), keyed(base_events)
    events: dict[tuple, list] = {}
    for k in set(LE) | set(RE):
        l, r = LE.get(k), RE.get(k)
        sid, node, kind = k
        if node not in node_ids or sid not in sess:
            continue
        if l is None or r is None:
            one = l or r
            if k in BE and list(one) == list(BE[k]):
                continue                                    # removed on the other computer, untouched here
            ev = list(one)
        else:
            ev = [sid, node, kind, max(l[3], r[3]), min(l[4], r[4]), max(l[5], r[5])]
        if kind == RECALLED and ev[5] < now - RECALL_KEEP_DAYS * 86400:
            continue
        events[k] = ev
    real_created = {k[1] for k in events if k[2] == CREATED and not sess[k[0]].get("inferred")}
    emptied = set()
    for k in [k for k in events if k[2] == CREATED and sess[k[0]].get("inferred") and k[1] in real_created]:
        del events[k]
        emptied.add(k[0])
    used = {k[0] for k in events}
    cutoff = now - PRUNE_AFTER_DAYS * 86400
    kept = {}
    for sid, r in sess.items():
        if sid in used or r.get("summary_node") or r.get("summary"):
            kept[sid] = r
        elif sid not in emptied and r["ended"] >= cutoff:
            kept[sid] = r
    return ([kept[x] for x in sorted(kept)],
            sorted(e for e in events.values() if e[0] in kept))
