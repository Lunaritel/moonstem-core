"""Backfill sweep (Phase 11c): give notes that already exist a session.

Two passes, strongest evidence first:
  1. Transcripts. Claude Code keeps every conversation as <projects>/<folder>/<session id>.jsonl.
     Each is read once, line by line (never whole), looking for Moonstem tool calls. A conversation
     that touched a note which still exists becomes a real session (inferred = 0) with created /
     edited / opened events. Conversations that touched nothing we still have leave no trace.
  2. History. Notes still without a 'created' event are sorted by time and cut into groups wherever
     two notes are more than 2 hours apart. Each group becomes one guessed session (inferred = 1),
     named 'h:<day>-<first note id>' so a re-run finds the same one instead of making another.

Safe to repeat: counts are SET from the evidence by taking max / min against what is stored (never
added), and a conversation whose stored read position already covers the whole file is skipped.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path

from . import sessions as S

MAX_LINE = 4 * 1024 * 1024        # a line longer than this is skipped unread (it is never a Moonstem call)
HISTORY_GAP = 2 * 3600            # notes more than 2 hours apart belong to different guessed sessions
PROJECT_SLACK = 3600              # a transcript session within 1 hour of a group lends it its project
ROW_BYTES = {"session": 160, "event": 55}   # rough disk cost, only for the size estimate
_TS, _CWD = b'"timestamp":"', b'"cwd"'
_TS_SPACED = b'"timestamp": "'      # logs we did not write ourselves may have spaces


def default_dir() -> Path:
    return Path.home() / ".claude" / "projects"


def scan_file(path: Path, start: int = 0) -> dict:
    """Stream one conversation log. Returns TranscriptScan.result() plus `pos` (the byte after the last
    complete line: a half-written last line is left for the live Stop hook) and `size`."""
    scan = S.TranscriptScan()
    first = last = None
    pos = start
    with open(path, "rb") as f:
        f.seek(start)
        while True:
            raw = f.readline(MAX_LINE + 1)
            if not raw:
                break
            if len(raw) > MAX_LINE and not raw.endswith(b"\n"):      # monster line: skip to its end
                line_start, complete = pos, False
                pos += len(raw)
                while True:
                    rest = f.readline(1 << 20)
                    pos += len(rest)
                    if rest.endswith(b"\n"):
                        complete = True
                        break
                    if not rest:
                        break
                if not complete:                                     # still being written
                    pos = line_start
                    break
                continue
            if not raw.endswith(b"\n"):                              # torn last line: not ours yet
                break
            pos += len(raw)
            i, n = raw.find(_TS), len(_TS)
            if i < 0:
                i, n = raw.find(_TS_SPACED), len(_TS_SPACED)
            if i >= 0:
                stamp = raw[i + n:i + n + 40].split(b'"', 1)[0].decode("ascii", "ignore")
                t = S._ts(stamp)
                if t is not None:
                    first = t if first is None else min(first, t)
                    last = t if last is None else max(last, t)
            pending = scan.uses
            if b'"tool_use"' in raw and b"moonstem" in raw:
                scan.feed(raw)
            elif pending and b'"tool_result"' in raw and any(k.encode() in raw for k in pending):
                scan.feed(raw)
            elif b"custom-title" in raw or b"last-prompt" in raw or (not scan.out["cwd"] and _CWD in raw):
                scan.feed(raw)
    res = scan.result()
    for key, t in (("first", first), ("last", last)):
        if t is not None:
            res[key] = t if res[key] is None else (min if key == "first" else max)(res[key], t)
    res["pos"] = pos
    res["size"] = path.stat().st_size
    return res


def transcripts(root: Path) -> list[Path]:
    try:
        return sorted(root.glob("*/*.jsonl"))
    except OSError:
        return []


def _existing(db, ids: list[str]) -> set[str]:
    have: set[str] = set()
    for chunk in S._chunks(ids, 400):
        have.update(r[0] for r in db.execute(
            f"SELECT id FROM nodes WHERE id IN ({','.join('?' * len(chunk))})", chunk))
    return have


def _upsert(db, session: int, node: str, kind: int, n: int, first: int, last: int) -> None:
    db.execute(
        "INSERT INTO session_events(session, node_id, kind, n, first, last) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(session, node_id, kind) DO UPDATE SET n = MAX(n, excluded.n), "
        "first = MIN(first, excluded.first), last = MAX(last, excluded.last)",
        (session, node, kind, n, first, last))


def _title(path: Path, info: dict) -> str:
    from .guard import find_secret
    if info["title_custom"] and not find_secret(info["title"]):   # never store a title holding a secret
        return info["title"]
    prompts = S.first_prompts(path, 1)
    return prompts[0] if prompts else info["title"]


def apply_transcript(db, path: Path, stats: Counter, cwd_names: dict[str, str]):
    """Scan one log and write its session (does not commit).
    Returns (ids it created, (project, started, ended)) when it made or updated a session, else None."""
    sid = path.stem
    size = path.stat().st_size
    row = db.execute("SELECT id, tpos FROM sessions WHERE sid = ?", (sid,)).fetchone()
    if row and row["tpos"] >= size:
        stats["skipped"] += 1
        return None
    info = scan_file(path)
    stats["scanned"] += 1
    touched = info["touched"]
    alive = _existing(db, sorted({nid for nid, _ in touched}))
    touched = {k: v for k, v in touched.items() if k[0] in alive}
    if not touched:
        if row:
            db.execute("UPDATE sessions SET tpos = MAX(tpos, ?) WHERE id = ?", (info["pos"], row["id"]))
        return None
    fallback = int(path.stat().st_mtime)
    first = info["first"] if info["first"] is not None else min(
        (v[1] for v in touched.values() if v[1] is not None), default=fallback)
    last = info["last"] if info["last"] is not None else max(
        (v[2] for v in touched.values() if v[2] is not None), default=first)
    cwd = info["cwd"]
    if cwd not in cwd_names:
        cwd_names[cwd] = S.project_name(cwd)
    if not row:
        stats["sessions"] += 1
    real = S.ensure(db, sid, source="claude-code", project=cwd_names[cwd], title=_title(path, info),
                    started=first, ended=last, force_title=info["title_custom"])
    # notes saved live under a process session (p:...) move to the real one first
    # (one narrow window per note: a conversation can span days, and a wide window would also pull
    # unrelated events out of the process session)
    for (nid, kind), (n, t0, t1) in sorted(touched.items()):
        if kind in (S.CREATED, S.EDITED):
            lo = first if t0 is None else t0
            S.adopt(db, real, [nid], (lo - 5, (lo if t1 is None else t1) + 5))
    for (nid, kind), (n, t0, t1) in sorted(touched.items()):
        t0 = first if t0 is None else t0
        t1 = t0 if t1 is None else t1
        _upsert(db, real, nid, kind, n, t0, t1)
    db.execute("UPDATE sessions SET tpos = MAX(tpos, ?), started = MIN(started, ?), "
               "ended = MAX(ended, ?) WHERE id = ?", (info["pos"], first, last, real))
    return ({nid for (nid, k) in touched if k == S.CREATED}, (cwd_names[cwd], first, last))


def _day(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%Y%m%d")     # your local day, as the Studio shows it


def history_groups(db, skip: frozenset | set = frozenset()) -> list[list[tuple[str, float]]]:
    """Notes with no 'created' event, in time order, cut where the gap is over HISTORY_GAP."""
    rows = db.execute(
        "SELECT id, created FROM nodes WHERE NOT EXISTS "
        "(SELECT 1 FROM session_events e WHERE e.node_id = nodes.id AND e.kind = 0) ORDER BY created, id").fetchall()
    groups: list[list[tuple[str, float]]] = []
    for r in rows:
        if r["id"] in skip:
            continue
        if groups and r["created"] - groups[-1][-1][1] <= HISTORY_GAP:
            groups[-1].append((r["id"], r["created"]))
        else:
            groups.append([(r["id"], r["created"])])
    return groups


def guess_project(known: list, lo: int, hi: int) -> str:
    """Project of real sessions overlapping [lo, hi] +-1h, else the commonest one that day, else ''."""
    near = Counter(p for p, a, b in known if a <= hi + PROJECT_SLACK and b >= lo - PROJECT_SLACK)
    if near:
        return near.most_common(1)[0][0]
    day = Counter(p for p, a, b in known if _day(a) == _day(lo))
    return day.most_common(1)[0][0] if day else ""


def apply_history(db, stats: Counter, skip=frozenset(), extra_known=()) -> None:
    groups = history_groups(db, skip)
    known = [(r["project"], r["started"], r["ended"]) for r in db.execute(
        "SELECT project, started, ended FROM sessions WHERE project != '' AND inferred = 0 ORDER BY id")] + list(extra_known)
    for g in groups:
        lo, hi = int(g[0][1]), int(g[-1][1])
        sid = f"h:{_day(lo)}-{g[0][0][:8]}"
        if not db.execute("SELECT 1 FROM sessions WHERE sid = ?", (sid,)).fetchone():
            stats["history_sessions"] += 1
        real = S.ensure(db, sid, source="history", project=guess_project(known, lo, hi),
                        started=lo, ended=hi, inferred=True)
        for nid, created in g:
            _upsert(db, real, nid, S.CREATED, 1, int(created), int(created))
        stats["history_notes"] += len(g)
    stats["history_groups"] = len(groups)


def run(db, root: Path | None = None, dry_run: bool = False) -> dict:
    """The whole sweep. With dry_run everything is computed and then rolled back."""
    root = Path(root) if root else default_dir()
    stats: Counter = Counter()
    count = lambda t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    cwd_names: dict[str, str] = {}
    files = transcripts(root)
    new_s = new_e = 0
    made: set[str] = set()                # dry run only: what the rolled-back files would have created
    known: list = []
    try:
        for path in files:
            # One savepoint per log keeps the write lock short. A dry run undoes it after counting.
            db.execute("SAVEPOINT bf")
            try:
                s0, e0 = count("sessions"), count("session_events")
                got = apply_transcript(db, path, stats, cwd_names)
                new_s += count("sessions") - s0
                new_e += count("session_events") - e0
            except OSError:
                stats["unreadable"] += 1
                db.execute("ROLLBACK TO bf")
                db.execute("RELEASE bf")
                continue
            if dry_run:
                if got:
                    made |= got[0]
                    known.append(got[1])
                db.execute("ROLLBACK TO bf")
            db.execute("RELEASE bf")
            if not dry_run:
                db.commit()
        db.execute("SAVEPOINT bf")
        s0, e0 = count("sessions"), count("session_events")
        apply_history(db, stats, made, known)
        new_s += count("sessions") - s0
        new_e += count("session_events") - e0
        if dry_run:
            db.execute("ROLLBACK TO bf")
        db.execute("RELEASE bf")
        if not dry_run:
            db.commit()
    except BaseException:
        db.rollback()
        raise
    return {"dry_run": dry_run, "transcripts_found": len(files),
            "transcripts_scanned": stats["scanned"], "transcripts_skipped": stats["skipped"],
            "sessions_from_transcripts": stats["sessions"], "history_groups": stats["history_groups"],
            "history_sessions": stats["history_sessions"], "history_notes": stats["history_notes"],
            "sessions_added": new_s, "events_added": new_e,
            "size_estimate_bytes": max(0, new_s) * ROW_BYTES["session"] + max(0, new_e) * ROW_BYTES["event"]}
