"""Sync: keep one Moonstem memory identical on several computers through a private git repo.

How it works, in short
  * Every computer remembers a "base": the memory as it was at its last successful sync.
  * To sync, this computer downloads GitHub's copy ("remote"), reads its own memory ("local"),
    and merges the three (base, local, remote) note by note:
      - changed on one side only      -> take that change (a deletion counts as a change)
      - added on one side             -> keep it
      - edited here, deleted there    -> keep the edit (never lose writing)
      - edited on both sides          -> the most recently edited version wins
  * The merged memory is written into this computer's database and pushed back to GitHub.
  * Before this computer's memory is changed, a safety backup is written to the backups folder.

Where things live (next to the database, in ~/.moonstem):
  sync/              a git clone of the data branch (one file: moonstem-backup.json)
  sync-base.json     the base
  sync-state.json    when it last ran, the last error, the repo address
  sync.lock          stops two syncs running at once
"""
from __future__ import annotations

import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from . import backup as _backup
from . import db as _db
from . import sessions as _sessions

FILE = "moonstem-backup.json"
BRANCH = "data-backup"
COUNTERS = ("hits", "accessed")        # change on every recall: not real edits
AUTO_EVERY = 3300                      # seconds between automatic syncs (a bit under an hour)
RETRY_EVERY = 300                      # ...but after a failed attempt, try again sooner (doubling per failure, up to AUTO_EVERY)
SOON_QUIET = 60                        # a save is synced once nothing newer has been saved for this long (seconds)
SOON_MIN_GAP = 120                     # the daemon starts a "sync soon" at most this often
FULL_PUSH_EVERY = 86400                # counters-only changes are pushed at most once a day
LOCK_STALE = 1800                      # a lock untouched this long (seconds) was left by a crashed sync
MASS_DELETE_MIN = 10                   # a sync may remove at most this many notes...
MASS_DELETE_SHARE = 0.2                # ...or this share of them, whichever is larger, without being told to
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class SyncError(Exception):
    pass


class LockBusy(SyncError):
    """Another sync holds the lock. A fresh lock is normal and never recorded as a failure; one held
    longer than LOCK_STALE by a live program (`age` seconds) is recorded, so 'sync status' shows it."""
    def __init__(self, msg: str, age: float = 0.0):
        super().__init__(msg)
        self.age = age


# ---------------------------------------------------------------- locations

def home(h: Path | None = None) -> Path:
    return Path(h) if h else _db.default_path().parent


def sync_dir(h: Path | None = None) -> Path:
    return Path(os.environ.get("MOONSTEM_SYNC_DIR") or home(h) / "sync")


def configured(h: Path | None = None) -> bool:
    return (sync_dir(h) / ".git").exists()


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.{os.urandom(3).hex()}.tmp")   # unique: writers can't clash
    try:
        tmp.write_text(_backup.dumps(data), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def state(h: Path | None = None) -> dict:
    return _read_json(home(h) / "sync-state.json", {}) or {}


def _failed(st: dict) -> bool:
    return bool(st.get("last_error")) and st.get("last_attempt", 0) > st.get("last_run", 0)


def retry_interval(st: dict) -> float:
    """Seconds to wait before the next automatic try: AUTO_EVERY normally; after failures 5 min, 10, 20...
    (doubling per consecutive failure) but never longer than AUTO_EVERY."""
    if not _failed(st):
        return AUTO_EVERY
    try:
        n = min(max(int(st.get("fail_count") or 1), 1), 12)
    except (TypeError, ValueError, OverflowError):      # a damaged state file (text, inf...) must not stop retries
        n = 1
    return min(AUTO_EVERY, RETRY_EVERY * 2 ** (n - 1))


def _note_failure(h, message: str) -> None:
    try:
        n = state(h).get("fail_count") or 0
        n = n if isinstance(n, int) and n > 0 else 0
        _save_state(h, last_attempt=time.time(), last_error=_redact(message), fail_count=n + 1)
    except OSError:
        pass                                            # recording a failure must never hide the real error


def _save_state(h: Path | None, **changes) -> None:
    s = state(h)
    s.update(changes)
    _write_json(home(h) / "sync-state.json", s)


# ---------------------------------------------------------------- git

def _git(args: list[str], cwd: Path | None = None, *, check: bool = True, timeout: int = 120,
         anonymous: bool = False) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    cmd = ["git"] + (["-c", "credential.helper="] if anonymous else []) + args
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=env, creationflags=NO_WINDOW)
    except FileNotFoundError:
        raise SyncError("git is not installed (or not on PATH); sync needs it")
    except subprocess.TimeoutExpired:
        raise SyncError(f"git {args[0]} took too long (network down?)")
    if check and r.returncode != 0:
        raise SyncError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r


def _is_public(url: str) -> bool:
    """True if anyone can read this repo without logging in (so it must not hold personal notes)."""
    r = _git(["ls-remote", "--exit-code", url, "HEAD"], check=False, timeout=30, anonymous=True)
    return r.returncode == 0


def _redact(url: str) -> str:
    """A repo address without any user name or token in it (https://user:TOKEN@host/... -> https://***@host/...),
    for messages and state files: Studio shows them, and they shouldn't carry a password."""
    return re.sub(r"(//)[^/@\s]*@", r"\1***@", url or "")


def _check_private(url: str) -> None:
    if url.startswith(("http://", "https://")) and _is_public(url):
        raise SyncError(f"{_redact(url)} is PUBLIC: anyone could read your memory. Make the repo private first "
                        "(GitHub > Settings > Danger zone > Change visibility).")


# ---------------------------------------------------------------- the merge

def _newer(a: dict, b: dict) -> dict:
    """The more recently edited of two versions of the same note (ties broken the same way on every computer)."""
    key = lambda n: (n.get("updated", 0), n.get("version", 0), json.dumps(n, sort_keys=True))
    return a if key(a) >= key(b) else b


def _three_way(base: dict, local: dict, remote: dict, same, pick_both) -> dict:
    """Merge three {key: row} maps (see the module notes for the rules)."""
    out = {}
    for k in set(base) | set(local) | set(remote):
        b, l, r = base.get(k), local.get(k), remote.get(k)
        if l is not None and r is not None:
            if same(l, r):
                pick = pick_both(l, r)
            elif b is not None and same(l, b):
                pick = r                                    # only the other computer changed it
            elif b is not None and same(r, b):
                pick = l                                    # only this one did
            else:
                pick = pick_both(l, r)                      # both changed it
        elif l is not None:
            pick = l if (b is None or not same(l, b)) else None   # (deleted there) untouched here: gone
        elif r is not None:
            pick = r if (b is None or not same(r, b)) else None
        else:
            pick = None
        if pick is not None:
            out[k] = pick
    return out


def _without(row: dict, skip) -> dict:
    return {k: v for k, v in row.items() if k not in skip}


def _node_same(a: dict, b: dict) -> bool:
    return _without(a, COUNTERS) == _without(b, COUNTERS)


def _node_pick(a: dict, b: dict) -> dict:
    won = dict(_newer(a, b) if not _node_same(a, b) else a)
    for c in COUNTERS:
        won[c] = max(a.get(c, 0), b.get(c, 0))
    return won


def _assoc_same(a: dict, b: dict) -> bool:
    return (a["strength"], a["uses"]) == (b["strength"], b["uses"])


def merge(base: dict | None, local: dict, remote: dict | None) -> dict:
    """Merge two snapshots (backup.export format), given their common ancestor. Pure: touches nothing."""
    base = base or {}
    remote = remote or {}
    ident = lambda a, b: a
    by = lambda d, table, *keys: {tuple(r[k] for k in keys) if len(keys) > 1 else r[keys[0]]: r
                                  for r in d.get(table, [])}
    sets = {}
    for table, keys, same, pick in (
            ("universes", ("name",), lambda a, b: a == b, ident),
            ("spaces", ("universe", "name"), lambda a, b: a == b, ident),
            ("nodes", ("id",), _node_same, _node_pick),
            ("edges", ("src", "dst", "rel"), lambda a, b: a == b, ident),
            ("associations", ("a", "b"), _assoc_same, lambda a, b: a if a["updated"] >= b["updated"] else b)):
        sets[table] = _three_way(by(base, table, *keys), by(local, table, *keys), by(remote, table, *keys), same, pick)

    nodes, spaces, universes = sets["nodes"], sets["spaces"], sets["universes"]
    for side in (local, remote):                                # recall counters: keep the larger from either side
        for other in side.get("nodes", []):
            n = nodes.get(other["id"])
            if n is not None:
                nodes[other["id"]] = {**n, **{c: max(n.get(c, 0), other.get(c, 0)) for c in COUNTERS}}
    pool = {"universes": {}, "spaces": {}}
    for d in (remote, base, local):
        for table, keys in (("universes", ("name",)), ("spaces", ("universe", "name"))):
            for r in d.get(table, []):
                pool[table][tuple(r[k] for k in keys) if len(keys) > 1 else r[keys[0]]] = r
    for n in nodes.values():
        if n["universe"] not in universes and n["universe"] in pool["universes"]:
            universes[n["universe"]] = pool["universes"][n["universe"]]
        if n["space"] and (n["universe"], n["space"]) not in spaces and (n["universe"], n["space"]) in pool["spaces"]:
            spaces[(n["universe"], n["space"])] = pool["spaces"][(n["universe"], n["space"])]
    spaces = {k: v for k, v in spaces.items() if v["universe"] in universes}

    edges = {k: v for k, v in sets["edges"].items() if k[0] in nodes and k[1] in nodes}
    assoc = {k: v for k, v in sets["associations"].items() if k[0] in nodes and k[1] in nodes}

    # Section names, three-way like everything else (a plain union kept every old name forever, and a
    # rename could flip back). A name is (universe, level, name); its member list drifts as notes are
    # added, so it isn't compared: a name present at the base and gone on one side was renamed or
    # dropped there. When both sides have it, this computer's member list is kept.
    named = [{**c, "members": [m for m in c["members"] if m in nodes]}
             for c in _three_way(by(base, "named_clusters", "universe", "level", "name"),
                                 by(local, "named_clusters", "universe", "level", "name"),
                                 by(remote, "named_clusters", "universe", "level", "name"),
                                 lambda a, b: True, lambda a, b: a).values()]
    named.sort(key=lambda c: (c["universe"], c["level"], c["name"]))

    sessions, events = _sessions.merge_synced(
        local.get("sessions", []), remote.get("sessions", []),
        local.get("session_events", []), remote.get("session_events", []), nodes,
        base_sessions=base.get("sessions"), base_events=base.get("session_events"))
    return {
        "format": _backup.FORMAT, "format_version": _backup.FORMAT_VERSION,
        "schema_version": local["schema_version"], "created": time.time(),
        "universes": sorted(universes.values(), key=lambda r: r["name"]),
        "spaces": sorted(spaces.values(), key=lambda r: (r["universe"], r["name"])),
        "nodes": sorted(nodes.values(), key=lambda r: (r["created"], r["id"])),
        "edges": sorted(edges.values(), key=lambda r: (r["src"], r["dst"], r["rel"])),
        "associations": sorted(assoc.values(), key=lambda r: (r["a"], r["b"])),
        "named_clusters": named,
        "sessions": sessions,
        "session_events": events,
    }


def _view(d: dict, loose: bool, with_sessions: bool = True) -> str:
    """A comparable fingerprint. loose=True ignores recall counters and learned-link strengths."""
    nodes = sorted(({k: v for k, v in n.items() if not (loose and k in COUNTERS)} for n in d["nodes"]),
                   key=lambda n: n["id"])
    edges = sorted(d["edges"], key=lambda e: (e["src"], e["dst"], e["rel"]))
    names = sorted(json.dumps({**c, "members": sorted(c["members"])}, sort_keys=True)
                   for c in d.get("named_clusters", []))
    assoc = [] if loose else sorted(d["associations"], key=lambda a: (a["a"], a["b"]))
    if not with_sessions:
        sess, events = [], []
    elif loose:     # ignore what changes with every recall: the 'ended' time and recall events
        sess = sorted(json.dumps({k: v for k, v in s.items() if k != "ended"}, sort_keys=True)
                      for s in d.get("sessions", []))
        events = sorted(e for e in d.get("session_events", []) if e[2] != _sessions.RECALLED)
    else:
        sess = sorted(json.dumps(s, sort_keys=True) for s in d.get("sessions", []))
        events = sorted(d.get("session_events", []))
    return json.dumps([sorted(d["universes"], key=lambda r: r["name"]),
                       sorted(d["spaces"], key=lambda r: (r["universe"], r["name"])),
                       nodes, edges, assoc, names, sess, events], sort_keys=True)


def same_data(a: dict, b: dict, loose: bool = True, with_sessions: bool = True) -> bool:
    return _view(a, loose, with_sessions) == _view(b, loose, with_sessions)


def sessions_differ(a: dict, b: dict) -> bool:
    """Do two snapshots disagree about sessions or their events (exactly, counters and times included)?"""
    key = lambda d: (sorted(json.dumps(x, sort_keys=True) for x in d.get("sessions", [])),
                     sorted(d.get("session_events", [])))
    return key(a) != key(b)


def _counts(old: dict, new: dict) -> dict:
    o = {n["id"]: n for n in old["nodes"]}
    n_ = {n["id"]: n for n in new["nodes"]}
    return {"added": len(n_.keys() - o.keys()), "removed": len(o.keys() - n_.keys()),
            "changed": sum(1 for i in o.keys() & n_.keys() if not _node_same(o[i], n_[i]))}


# ---------------------------------------------------------------- applying a merge to the live database

def apply(vault, merged: dict, local: dict, *, in_tx: bool = False) -> None:
    """Make the database equal to merged (inside one transaction), then rebuild the derived data.

    in_tx=True: the caller already opened a transaction (and will commit it); only the stored data is
    changed here, and the caller must call rebuild() after committing.
    """
    conn = vault.db
    ids = {n["id"] for n in merged["nodes"]}
    edge_keys = {(e["src"], e["dst"], e["rel"]) for e in merged["edges"]}
    assoc_keys = {(a["a"], a["b"]) for a in merged["associations"]}
    old = {n["id"]: n for n in local["nodes"]}
    new = {n["id"]: n for n in merged["nodes"]}
    changed = sorted((old.keys() ^ new.keys()) | {i for i in old.keys() & new.keys() if not _node_same(old[i], new[i])})

    columns = {}

    def upsert(table, row, keys):
        if table not in columns:
            columns[table] = _backup.table_columns(conn, table)
        row = {k: v for k, v in row.items() if k in columns[table]}   # never paste a key from the file into SQL
        where = " AND ".join(f"{k} = ?" for k in keys)
        if conn.execute(f"SELECT 1 FROM {table} WHERE {where}", [row[k] for k in keys]).fetchone():
            rest = [c for c in row if c not in keys]
            if rest:
                conn.execute(f"UPDATE {table} SET {', '.join(c + ' = ?' for c in rest)} WHERE {where}",
                             [row[c] for c in rest] + [row[k] for k in keys])
        else:
            cols = list(row)
            conn.execute(f"INSERT INTO {table}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         [row[c] for c in cols])

    def write():
        for n in local["nodes"]:
            if n["id"] not in ids:
                conn.execute("DELETE FROM nodes WHERE id = ?", (n["id"],))      # links etc. go with it
        for e in local["edges"]:
            if (e["src"], e["dst"], e["rel"]) not in edge_keys:
                conn.execute("DELETE FROM edges WHERE src = ? AND dst = ? AND rel = ?", (e["src"], e["dst"], e["rel"]))
        for a in local["associations"]:
            if (a["a"], a["b"]) not in assoc_keys:
                conn.execute("DELETE FROM associations WHERE a = ? AND b = ?", (a["a"], a["b"]))
        for r in merged["universes"]:
            upsert("universes", r, ("name",))
        for r in merged["spaces"]:
            upsert("spaces", r, ("universe", "name"))
        for r in merged["nodes"]:
            upsert("nodes", r, ("id",))
        for r in merged["edges"]:
            upsert("edges", r, ("src", "dst", "rel"))
        for r in merged["associations"]:
            upsert("associations", r, ("a", "b"))
        write_sessions(conn, merged, local)
        if changed:                       # tell undo that sync touched these notes (it must not revert them)
            batch = conn.execute("SELECT COALESCE(MAX(batch), 0) + 1 FROM history").fetchone()[0]
            now = time.time()
            conn.executemany("INSERT INTO history(at, op, node_id, data, batch, session) VALUES (?,?,?,?,?,?)",
                             [(now, "sync", i, "{}", batch, "sync") for i in changed])
            vault._prune(changed)

    if in_tx:
        write()
        return
    with conn:
        write()
    rebuild(vault, merged)


def write_sessions(conn, merged: dict, local: dict) -> None:
    """Make the sessions tables equal to the merge. Matched by sid: this computer's row numbers stay its own."""
    live = {n["id"] for n in merged["nodes"]}                     # (a hand-made merge may keep rows of vanished notes)
    want = {s["sid"] for s in merged.get("sessions", [])}
    for s in local.get("sessions", []):
        if s["sid"] not in want:
            conn.execute("DELETE FROM sessions WHERE sid = ?", (s["sid"],))      # its events go with it
    cols = [c for c in _backup.SESSION_COLS if c != "sid"]
    for s in merged.get("sessions", []):
        row = [s.get(c) if c != "summary_node" or s.get(c) in live else None for c in cols]
        conn.execute(f"INSERT INTO sessions(sid, {', '.join(cols)}) VALUES (?{',?' * len(cols)}) "
                     f"ON CONFLICT(sid) DO UPDATE SET {', '.join(c + ' = excluded.' + c for c in cols)}", [s["sid"], *row])
    ids = {r[0]: r[1] for r in conn.execute("SELECT sid, id FROM sessions")}
    merged_events = [e for e in merged.get("session_events", []) if e[1] in live and e[0] in ids]
    keep = {(e[0], e[1], e[2]) for e in merged_events}
    for e in local.get("session_events", []):
        if (e[0], e[1], e[2]) not in keep and e[0] in ids:
            conn.execute("DELETE FROM session_events WHERE session = ? AND node_id = ? AND kind = ?", (ids[e[0]], e[1], e[2]))
    for sid, node, kind, n, first, last in merged_events:
        conn.execute("INSERT INTO session_events(session, node_id, kind, n, first, last) VALUES (?,?,?,?,?,?) "
                     "ON CONFLICT(session, node_id, kind) DO UPDATE SET n = excluded.n, first = excluded.first, "
                     "last = excluded.last", (ids[sid], node, kind, n, first, last))


def rebuild(vault, merged: dict) -> None:
    """Re-derive vectors, sections and cluster names after a merge was committed."""
    vault.refresh_embeddings()
    vault.consolidate()
    _backup._reapply_cluster_names(vault, merged.get("named_clusters", []))
    sim = getattr(vault, "sim", None)
    if sim is not None and hasattr(sim, "invalidate"):
        sim.invalidate()


# ---------------------------------------------------------------- setup and run

def setup(url: str, *, allow_public: bool = False, pull_only: bool = False, h: Path | None = None) -> dict:
    """Connect this computer to the repo: make the sync folder and download the data branch if it exists.

    pull_only: this computer only downloads and never uploads (a read-only copy, e.g. the Duet server).
    """
    if configured(h):
        raise SyncError(f"already set up ({sync_dir(h)}). Delete that folder and sync-state.json to start over "
                        f"(an old sync-base.json is set aside automatically, so nothing counts as deleted).")
    if not allow_public:
        _check_private(url)
    _backup.move_base_aside(home(h))
    d = sync_dir(h)
    d.mkdir(parents=True, exist_ok=True)
    _git(["init", "-b", BRANCH], d)
    _git(["remote", "add", "origin", url], d)
    _git(["config", "user.name", "Moonstem sync"], d)             # a generic identity: no personal details
    _git(["config", "user.email", "sync@moonstem.local"], d)
    found = _git(["fetch", "origin", BRANCH], d, check=False).returncode == 0
    if found:
        _git(["reset", "--hard", "FETCH_HEAD"], d)
    _save_state(h, url=_redact(url), branch=BRANCH, set_up=time.time(), pull_only=bool(pull_only))
    return {"url": _redact(url), "remote_has_data": found, "folder": str(d), "pull_only": bool(pull_only)}


LOCK_DEAD = 24 * 3600           # a lock this old is stale even if its pid now belongs to another program


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)                                     # signal 0: only checks it exists (not on Windows)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True                                         # exists, owned by someone else


class _Lock:
    """One sync at a time. The file holds our pid and time; its mtime is refreshed while we work, so
    a slow sync is never mistaken for a crashed one."""
    def __init__(self, h):
        self.path = home(h) / "sync.lock"

    def _owner(self) -> int | None:
        try:
            return int(self.path.read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            return None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        age = 0.0
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                    # Old AND its program is gone: left by a crash. A sync whose computer slept past
                    # LOCK_STALE is still alive, so it keeps its lock (a day is the hard limit).
                    if age > LOCK_STALE and (age > LOCK_DEAD or not _pid_alive(self._owner())):
                        self.path.unlink()
                        continue
                except OSError:
                    pass
                raise LockBusy("another sync is already running", age)
            with os.fdopen(fd, "w") as f:
                f.write(f"{os.getpid()} {time.time()}")
            return self
        raise LockBusy("another sync is already running", age)

    def touch(self) -> None:
        try:
            os.utime(self.path)
        except OSError:
            pass

    def __exit__(self, *exc):
        try:
            if self.path.read_text(encoding="utf-8").split()[:1] == [str(os.getpid())]:
                self.path.unlink()                            # only if it's still ours
        except OSError:
            pass


def _fetch(d: Path) -> bool:
    """Download GitHub's copy. True = got it, False = the data branch doesn't exist yet (first sync).

    Anything else (no network, GitHub down, bad login) raises. That difference matters: treating
    "couldn't download" as "GitHub is empty" made the merge think every note had been deleted on
    another computer, and wiped this one (found 2026-11-30).
    """
    r = _git(["ls-remote", "--exit-code", "--heads", "origin", BRANCH], d, check=False, timeout=60)
    if r.returncode == 2:                       # reached GitHub, and the branch isn't there
        return False
    if r.returncode != 0:
        raise SyncError(f"couldn't reach GitHub, nothing changed; will try again later "
                        f"({(r.stderr or r.stdout).strip()[:200]})")
    _git(["fetch", "origin", BRANCH], d)        # raises SyncError on failure
    return True


def _check_upload(local: dict, base: dict | None, remote: dict | None, merged: dict, allow: bool,
                  pull_only: bool = False) -> None:
    """Safety nets for bugs: refuse a sync that would delete a large part of either copy of the memory.

    pull_only: this computer never uploads, so only the nets for this computer's copy apply.
    """
    if allow:
        return
    have = {n["id"] for n in local["nodes"]}
    keep = {n["id"] for n in merged["nodes"]}
    if not have and len((base or {}).get("nodes", [])) > MASS_DELETE_MIN:   # (deleting your last few notes is fine)
        raise SyncError("stopped: the local memory looks empty or missing, but it had notes at the last sync. "
                        "Nothing was changed or uploaded. Restore a backup (python -m moonstem restore <file> --force), "
                        "or run  python -m moonstem sync run --allow-deletions  if that's really what you want.")
    gone = len(have - keep)
    if gone and (gone > max(MASS_DELETE_MIN, MASS_DELETE_SHARE * len(have)) or (have and not keep)):
        raise SyncError(f"stopped: this sync would delete {gone} of your {len(have)} notes. Nothing was changed. "
                        f"If you really deleted them on another computer, run  python -m moonstem sync run --allow-deletions")
    if pull_only:
        return
    theirs = {n["id"] for n in (remote or {}).get("nodes", [])}
    removed = len(theirs - keep)
    if removed and removed > max(MASS_DELETE_MIN, MASS_DELETE_SHARE * len(theirs)):
        raise SyncError(f"stopped: this sync would remove {removed} of the {len(theirs)} notes on GitHub. "
                        f"Nothing was changed or uploaded. If you really deleted them here, run  "
                        f"python -m moonstem sync run --allow-deletions")


MAX_REMOTE_BYTES = 200 * 1024 * 1024     # a backup file bigger than this is refused (memory is ~1 MB per 1000 notes)
FUTURE_SLACK = 300                       # seconds: an edit "from the future" (another clock, or forged) is clamped


def _read_remote(d: Path) -> dict:
    try:
        if (d / FILE).stat().st_size > MAX_REMOTE_BYTES:
            raise SyncError(f"{FILE} on GitHub is over {MAX_REMOTE_BYTES >> 20} MB; nothing changed")
    except OSError:
        pass
    remote = _read_json(d / FILE)
    if remote is None:                      # the branch exists but its file is missing or unreadable
        raise SyncError(f"{FILE} on GitHub is missing or unreadable; nothing changed")
    if not isinstance(remote, dict) or remote.get("format") != _backup.FORMAT:
        raise SyncError(f"{FILE} on GitHub isn't a Moonstem backup")
    for key in ("nodes", "edges", "associations", "universes", "spaces"):
        if not isinstance(remote.get(key), list):
            raise SyncError(f"{FILE} on GitHub is damaged (no '{key}' list); nothing changed")
    for key in _backup.COMPACT_KEYS:                # optional, but a wrong type means the file is damaged
        if key in remote and not isinstance(remote[key], list):
            raise SyncError(f"{FILE} on GitHub is damaged ('{key}' isn't a list); nothing changed")
    if "named_clusters" in remote and not isinstance(remote["named_clusters"], list):
        raise SyncError(f"{FILE} on GitHub is damaged ('named_clusters' isn't a list); nothing changed")
    for key, need in (("nodes", ("id", "universe")), ("edges", ("src", "dst", "rel")),
                      ("named_clusters", ("universe", "level", "name"))):
        if any(not isinstance(r, dict) or any(k not in r for k in need) for r in remote.get(key) or []):
            raise SyncError(f"{FILE} on GitHub is damaged (a '{key}' row is incomplete); nothing changed")
    # Every value must be text or a number, and the keys that rows are matched by must be text: anything else
    # would crash the merge (or worse). Unknown keys are dropped later, against the real table columns.
    for key, ids in (("nodes", ("id", "universe")), ("edges", ("src", "dst", "rel")), ("associations", ("a", "b")),
                     ("universes", ()), ("spaces", ())):
        for r in remote[key]:
            if not isinstance(r, dict) or any(not isinstance(v, _backup.SCALAR) for v in r.values()) \
                    or any(not isinstance(r.get(k), str) for k in ids):
                raise SyncError(f"{FILE} on GitHub is damaged (a '{key}' row has a wrong value); nothing changed")
    for c in remote.get("named_clusters") or []:
        if not isinstance(c.get("members", []), list) or not isinstance(c.get("name"), str):
            raise SyncError(f"{FILE} on GitHub is damaged (a named section is malformed); nothing changed")
    latest = time.time() + FUTURE_SLACK
    for n in remote["nodes"]:                # a forged far-future date would win every edit conflict forever
        for k in ("updated", "created", "accessed"):
            if isinstance(n.get(k), (int, float)) and n[k] > latest:
                n[k] = latest
    remote["sessions"], remote["session_events"] = _backup.clean_sessions(
        remote.get("sessions"), remote.get("session_events"))   # skip bad rows instead of crashing on them
    theirs = remote.get("schema_version")
    # An OLDER copy on GitHub is fine: this computer reads it (old copies just lack the newer tables)
    # and uploads the merge in its own, newer format. The not-yet-updated computer then refuses until
    # it updates. Refusing here too would deadlock: nobody would ever write the new version.
    older = isinstance(theirs, int) and not isinstance(theirs, bool) and 1 <= theirs < _db.SCHEMA_VERSION
    if theirs != _db.SCHEMA_VERSION and not older:
        raise SyncError(f"GitHub's copy is schema v{theirs} but this computer is v{_db.SCHEMA_VERSION}: "
                        "this computer is the older one. Update Moonstem here, then sync again. Nothing was changed.")
    return remote


def run(vault, *, dry_run: bool = False, h: Path | None = None, allow_deletions: bool = False) -> dict:
    """One full sync: download, merge, update this computer, upload. Returns a summary."""
    if not configured(h):
        raise SyncError("sync isn't set up: run  python -m moonstem sync setup <repo-url>")
    d = sync_dir(h)
    url = state(h).get("url", "")
    pull_only = bool(state(h).get("pull_only"))     # a read-only copy: download only, never upload
    base_path = home(h) / "sync-base.json"
    try:
        with _Lock(h) as lock:
            _check_private(_git(["remote", "get-url", "origin"], d).stdout.strip())
            for attempt in range(3):
                lock.touch()
                found = _fetch(d)
                lock.touch()
                remote = None
                if found:
                    _git(["reset", "--hard", "FETCH_HEAD"], d)
                    remote = _read_remote(d)
                # No copy on GitHub yet: nothing was deleted anywhere, so merge without a base
                # (a base would make every note look "deleted on the other computer").
                base = _read_json(base_path) if remote is not None else None
                if not isinstance(base, dict) or base.get("url") != url:
                    base = None                     # from another repo (or an old format): plain union
                else:
                    base["sessions"], base["session_events"] = _backup.clean_sessions(
                        base.get("sessions"), base.get("session_events"))
                # Everything from reading this computer's memory to writing the merge happens in one
                # transaction holding the write lock, so a save made meanwhile can't be overwritten.
                try:
                    vault.db.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as e:
                    raise SyncError(f"the memory file is busy ({e}); nothing changed, try again")
                rebuild_needed = False
                try:
                    local = _backup.export(vault)
                    merged = merge(base, local, remote)
                    if not dry_run:
                        _check_upload(local, base, remote, merged, allow_deletions, pull_only=pull_only)
                    pull = _counts(local, merged)
                    push = _counts(remote, merged) if remote else _counts({"nodes": []}, merged)
                    if pull_only:
                        push = {"added": 0, "changed": 0, "removed": 0}
                    result = {"pulled": pull, "pushed": push, "dry_run": dry_run, "pull_only": pull_only}
                    if dry_run:
                        return result
                    notes_differ = not same_data(merged, local, with_sessions=False)
                    if notes_differ or sessions_differ(merged, local):
                        if notes_differ:                # (a sessions-only change isn't worth a full safety backup)
                            safety = _backup.backup_dir() / f"moonstem-{time.strftime('%Y-%m-%d_%H%M%S')}_presync.json"
                            _backup.write(vault, safety)
                            _backup.prune()
                            result["safety_backup"] = str(safety)
                        apply(vault, merged, local, in_tx=True)
                        rebuild_needed = notes_differ
                    mark_now = change_mark(vault.db)    # after our own writes, inside the write lock
                    vault.db.commit()
                finally:
                    if vault.db.in_transaction:
                        vault.db.rollback()         # guards, dry run, or any error: nothing changed
                if rebuild_needed:
                    rebuild(vault, merged)
                    # Rebuilding can change what the mark covers (a pulled section name). If no save was made
                    # meanwhile (the history counter is unchanged), count that as synced too.
                    later = change_mark(vault.db)
                    if later.split(":", 1)[0] == mark_now.split(":", 1)[0]:
                        mark_now = later
                lock.touch()

                st = state(h)
                due = time.time() - st.get("last_push", 0) > FULL_PUSH_EVERY and not same_data(merged, remote or merged, loose=False)
                if not pull_only and (remote is None or not same_data(merged, remote) or due):
                    merged["created"] = time.time()
                    _write_json(d / FILE, merged)
                    _git(["add", FILE], d)
                    _git(["commit", "-m", f"Sync from {platform.node() or 'a computer'}"], d)
                    if _git(["push", "origin", BRANCH], d, check=False).returncode != 0:
                        _git(["reset", "--hard", "HEAD~1"], d)           # someone pushed first: merge again
                        continue
                    _save_state(h, last_push=time.time())
                    result["pushed_now"] = True
                lock.touch()
                # The base is "what both computers last agreed on", which is what's on GitHub now. If we
                # didn't upload (only learned ties / recall events changed here), that's the remote copy,
                # not our merge: writing the merge would make those local-only rows look "deleted on the
                # other computer" at the next sync, and they'd be removed.
                agreed = merged if result.get("pushed_now") else remote
                if agreed is not None:                  # (pull-only with nothing on GitHub yet: no base)
                    _write_json(base_path, {**agreed, "url": url})
                _save_state(h, last_run=time.time(), last_error=None, last_result=result,
                            synced_mark=mark_now, fail_count=0)
                return result
            raise SyncError("GitHub kept changing while syncing; try again")
    except SyncError as e:
        if not dry_run:
            if not isinstance(e, LockBusy):
                _note_failure(h, str(e))
            elif e.age > LOCK_STALE:                    # a fresh lock is normal; an old one may be a stuck sync
                _note_failure(h, f"sync lock held since {time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() - e.age))}"
                                 " (another sync may be stuck)")
        raise
    except Exception as e:                              # a crash (disk, database...) counts as a failed attempt too
        if not dry_run:
            _note_failure(h, f"{type(e).__name__}: {e}")
        raise


def auto(h: Path | None = None) -> str:
    """Background entry point: sync if set up and not done within the last ~hour. Never raises."""
    if not configured(h):
        return "not set up"
    st = state(h)
    if time.time() - max(st.get("last_run", 0), st.get("last_attempt", 0)) < retry_interval(st):
        return "recent"
    return _run_with_new_vault(h)


def _run_with_new_vault(h) -> str:
    from .vault import Vault
    if not _db.default_path().exists():
        return "no memory file yet"                             # a background sync must never create a database
    try:
        vault = Vault(seed=False)
    except Exception as e:                                      # background: record, never crash
        _note_failure(h, str(e))
        return f"error: {e}"
    try:
        with vault as v:
            r = run(v, h=h)
        return f"ok: pulled {r['pulled']}, pushed {r['pushed']}"
    except LockBusy:
        return "another sync is already running"                # quiet (run() records a lock stuck for hours)
    except Exception as e:                                      # run() already recorded it
        return f"error: {e}"


def change_mark(conn) -> str:
    """A cheap fingerprint of what you see and sync, compared for equality (not ordered). It covers: the
    history counter (AUTOINCREMENT: never goes down, even when undo deletes rows), note count / newest edit
    time / version sum, link count, universe and space names + descriptions, and your own cluster names
    (universe, level, name). It leaves out recall counters, learned ties, sessions and derived data
    (vectors, auto-made sections), which change without you saving anything."""
    import zlib
    row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'history'").fetchone()
    n = conn.execute("SELECT COUNT(*), COALESCE(MAX(updated), 0), COALESCE(SUM(version), 0) FROM nodes").fetchone()
    e = conn.execute("SELECT COUNT(*) FROM edges").fetchone()

    def fp(sql):
        rows = conn.execute(sql).fetchall()
        return f"{len(rows)}.{zlib.crc32(repr([tuple(r) for r in rows]).encode('utf-8'))}"
    u = fp("SELECT name, kind, description FROM universes ORDER BY name")
    sp = fp("SELECT universe, name, description FROM spaces ORDER BY universe, name")
    cl = fp("SELECT universe, level, name FROM clusters WHERE name <> '' ORDER BY universe, level, name")
    return f"{row[0] if row else 0}:{n[0]}:{n[1]!r}:{n[2]}:{e[0]}:{u}:{sp}:{cl}"


def _ro_uri(path) -> str:
    """A read-only SQLite URI for a path. Not resolve()/as_uri(): resolve turns a mapped drive into a network
    path, and as_uri() then writes file://server/share, which SQLite refuses (it wants an empty authority:
    file:////server/share/...). Characters like space ? # & % are percent-encoded."""
    from urllib.parse import quote
    p = os.path.abspath(path).replace("\\", "/")
    if p.startswith("//"):
        uri = "file://" + quote(p, safe="/")                 # file:////server/share/...
    elif p.startswith("/"):
        uri = "file://" + quote(p, safe="/")                 # file:///home/...
    else:
        uri = "file:///" + quote(p, safe="/:")               # file:///C:/...
    return uri + "?mode=ro"


class SoonWatcher:
    """For the background service: notice un-synced saves and start a sync once things go quiet (debounce).

    check() is called every few seconds; it returns True when it started a sync. `now` (default
    time.monotonic()) times the debounce; `wall` (default time.time()) is compared with the saved state."""
    def __init__(self, db_path, h: Path | None = None):
        self.db_path, self.h = db_path, h
        self.seen = None            # the last mark seen
        self.changed_at = 0.0       # when it last changed (or when we first looked)
        self.last_spawn = -1e18

    def _mark(self) -> str | None:
        """The current mark, or None if there is no readable database (never creates one)."""
        path = Path(self.db_path)
        try:
            if not path.is_file():
                return None
            conn = sqlite3.connect(_ro_uri(path), uri=True, timeout=1.0)
        except (OSError, sqlite3.Error):
            return None
        try:
            return change_mark(conn)
        except sqlite3.Error:                               # older schema, busy file...: try next tick
            return None
        finally:
            conn.close()

    def check(self, now: float | None = None, wall: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        wall = time.time() if wall is None else wall
        if not configured(self.h):
            return False
        st = state(self.h)
        if st.get("pull_only"):
            return False                                    # can't upload: keeps its timer
        mark = self._mark()
        if mark is None:
            return False
        if mark != self.seen:
            self.seen, self.changed_at = mark, now
        if mark == st.get("synced_mark"):
            return False
        if now - self.changed_at < SOON_QUIET or now - self.last_spawn < SOON_MIN_GAP:
            return False
        if _failed(st) and wall - st.get("last_attempt", 0) < retry_interval(st):
            return False                                    # it failed: wait out the retry interval
        try:                                                # a sync is running right now: don't pile on
            if wall - (home(self.h) / "sync.lock").stat().st_mtime < LOCK_STALE:
                return False
        except OSError:
            pass
        self.last_spawn = now
        spawn_background("run")
        return True


def spawn_background(mode: str = "auto") -> None:
    """Start 'moonstem sync auto|run' as a detached process (used by the background service)."""
    if not configured():
        return
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe") if os.name == "nt" and exe.with_name("pythonw.exe").exists() else exe
    env = dict(os.environ)
    root = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join([root] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p])
    from .db import PATH_SETTINGS
    for key in PATH_SETTINGS:                            # relative settings would move with the folder
        if env.get(key) and not os.path.isabs(env[key]):
            env[key] = os.path.abspath(env[key])
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
              cwd=root, env=env)          # python -m imports from its folder first: never a writable data folder
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200 | NO_WINDOW
    else:
        kw["start_new_session"] = True
    subprocess.Popen([str(quiet), "-m", "moonstem", "sync", mode], **kw)


# ---------------------------------------------------------------- command line

def _ago(t) -> str:
    if not t:
        return "never"
    s = int(time.time() - t)
    return f"{s // 60} min ago" if s < 3600 else f"{s // 3600} h ago" if s < 86400 else f"{s // 86400} d ago"


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    from .vault import Vault
    action = argv[0] if argv else "status"
    try:
        if action == "setup":
            if len(argv) < 2:
                print("usage: python -m moonstem sync setup <repo-url> [--allow-public] [--pull-only]")
                return 2
            r = setup(argv[1], allow_public=("--allow-public" in argv), pull_only=("--pull-only" in argv))
            print(f"✓ connected to {r['url']}" + ("" if r["remote_has_data"] else " (no data there yet)") +
                  (" (pull-only: this computer never uploads)" if r["pull_only"] else ""))
            print("  now run:  python -m moonstem sync run")
            return 0
        if action == "auto":
            print(auto())
            return 0
        if action in ("run", "status"):
            try:
                vault = Vault(seed=False)
            except Exception as e:
                if action == "run":
                    _note_failure(None, f"{type(e).__name__}: {e}")     # so the background retry gate engages
                raise
            with vault as v:
                r = run(v, dry_run=(action == "status"), allow_deletions=("--allow-deletions" in argv))
            p, q = r["pulled"], r["pushed"]
            if action == "status":
                s = state()
                print(f"repo: {s.get('url', '?')}\nlast sync: {_ago(s.get('last_run'))}" +
                      (f"\nlast error: {s['last_error']}" if s.get("last_error") else ""))
                print(f"would download: {p['added']} new, {p['changed']} changed, {p['removed']} removed")
                print("would upload:   nothing (pull-only)" if r.get("pull_only") else
                      f"would upload:   {q['added']} new, {q['changed']} changed, {q['removed']} removed")
            else:
                print(f"✓ synced. downloaded {p['added']} new, {p['changed']} changed, {p['removed']} removed; "
                      f"uploaded {q['added']} new, {q['changed']} changed, {q['removed']} removed")
                if r.get("safety_backup"):
                    print(f"  (safety backup of your previous memory: {r['safety_backup']})")
            return 0
    except SyncError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except Exception as e:                      # (run() records its own failures; opening the memory is recorded above)
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print("usage: python -m moonstem sync setup <repo-url> [--pull-only] | run [--allow-deletions] | status | auto")
    return 2
