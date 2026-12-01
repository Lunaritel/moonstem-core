"""Backups: the whole memory as one readable JSON file, and restoring from it.

What's in a backup (the "source of truth"): universes, spaces, notes (with keywords), links,
learned associations, and the names you or Claude gave to clusters.
What's NOT (it's derived: rebuilt from the notes on restore): meaning-vectors, the clusters
themselves, the search index. Also not the undo history: a restored memory starts fresh.

Automatic: the background service writes one backup a day (..._auto.json) to ~/.moonstem/backups
and keeps the newest KEEP. Safety backups written before a sync or a restore (..._presync.json,
..._prerestore.json) keep their own, longer allowance. Backups you make by hand are never deleted.
Override the folder with MOONSTEM_BACKUP_DIR.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import db as _db

FORMAT = "moonstem-backup"
FORMAT_VERSION = 1
KEEP = 14               # daily (_auto) backups
KEEP_SAFETY = 20        # _presync / _prerestore backups
SAFETY_SUFFIXES = ('_presync.json', '_prerestore.json')


def backup_dir() -> Path:
    return Path(os.environ.get("MOONSTEM_BACKUP_DIR") or _db.default_path().parent / "backups")


def _rows(conn, sql: str) -> list[dict]:
    return [dict(r) for r in conn.execute(sql)]


def export(vault) -> dict:
    conn = vault.db
    clusters = []
    for c in conn.execute("SELECT id, universe, level, name FROM clusters WHERE name <> ''"):
        members = [r[0] for r in conn.execute(
            "SELECT node_id FROM memberships WHERE cluster_id = ? AND is_primary = 1", (c["id"],))]
        clusters.append({"universe": c["universe"], "level": c["level"], "name": c["name"], "members": members})
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "schema_version": _db.SCHEMA_VERSION,
        "created": time.time(),
        "universes": _rows(conn, "SELECT * FROM universes ORDER BY name"),
        "spaces": _rows(conn, "SELECT * FROM spaces ORDER BY universe, name"),
        "nodes": _rows(conn, f"SELECT {', '.join(_db.NODE_COLS)} FROM nodes ORDER BY created, id"),
        "edges": _rows(conn, f"SELECT {', '.join(_db.EDGE_COLS)} FROM edges ORDER BY src, dst, rel"),
        "associations": _rows(conn, "SELECT a, b, strength, uses, updated FROM associations ORDER BY a, b"),
        "named_clusters": clusters,
    }


def write(vault, path: str | Path | None = None) -> Path:
    """Write a backup file atomically (temp file, then swap in) and return its path."""
    path = Path(path) if path else backup_dir() / f"moonstem-{time.strftime('%Y-%m-%d_%H%M%S')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(export(vault), ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path


def _validate(data, path) -> None:
    """Refuse anything that isn't a complete backup this version can read (before touching any memory)."""
    from .vault import MoonstemError
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise MoonstemError(f"{path} isn't a Moonstem backup")
    fv, sv = data.get("format_version"), data.get("schema_version")
    if not isinstance(fv, int) or fv > FORMAT_VERSION:
        raise MoonstemError(f"{path} has backup format v{fv}, newer than this Moonstem understands (v{FORMAT_VERSION})")
    if not isinstance(sv, int) or sv > _db.SCHEMA_VERSION:
        raise MoonstemError(f"{path} is from a newer Moonstem (schema v{sv}, this one is v{_db.SCHEMA_VERSION}): "
                            f"update Moonstem first")
    for key in ("universes", "spaces", "nodes", "edges", "associations"):
        if not isinstance(data.get(key), list):
            raise MoonstemError(f"{path} is damaged: no '{key}' list")


def _sidecars(path: Path) -> list[Path]:
    return [Path(str(path) + suffix) for suffix in ("-wal", "-shm")]


def _delete_db(path: Path) -> None:
    for p in [path, *_sidecars(path)]:
        try:
            p.unlink()
        except FileNotFoundError:
            pass


def move_base_aside(folder: Path) -> bool:
    """Set a stale sync-base.json aside (as sync-base.json.old) so the next sync is a pure union and
    nothing counts as deleted. Returns True if there was one."""
    base = Path(folder) / "sync-base.json"
    if not base.exists():
        return False
    base.replace(base.with_name("sync-base.json.old"))
    return True


def restore(path: str | Path, target: str | Path | None = None, *, force: bool = False) -> dict:
    """Rebuild a memory from a backup file. Refuses to touch a memory that has notes, unless force.

    All-or-nothing: the backup is checked first, the current memory (if it has notes) is saved to a
    ..._prerestore.json backup, the new memory is built in a temporary file next to it, and only then
    swapped in. Any failure leaves the original exactly as it was.
    """
    from .vault import MoonstemError, Vault
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise MoonstemError(f"can't read {path}: {e}")
    _validate(data, path)
    target = Path(target) if target else _db.default_path()
    has_notes = 0
    if target.exists():
        with Vault(target, seed=False) as v:
            has_notes = v.db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            if has_notes and not force:
                raise MoonstemError(f"{target} already has {has_notes} notes; pass force=True (--force) to replace them")
            if has_notes:
                write(v, backup_dir() / f"moonstem-{time.strftime('%Y-%m-%d_%H%M%S')}_prerestore.json")
                prune()
    tmp = target.with_name(target.name + ".restoring")
    _delete_db(tmp)
    try:
        with Vault(tmp, seed=False) as v:
            conn = v.db
            with conn:
                for table, rows in (("universes", data["universes"]), ("spaces", data["spaces"]),
                                    ("nodes", data["nodes"]), ("edges", data["edges"]),
                                    ("associations", data["associations"])):
                    for r in rows:
                        cols = list(r)
                        conn.execute(f"INSERT INTO {table}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                                     [r[c] for c in cols])
                v.refresh_embeddings()
            v.consolidate()
            renamed = _reapply_cluster_names(v, data.get("named_clusters", []))
    except Exception as e:
        _delete_db(tmp)
        raise MoonstemError(f"restore failed, your memory was not changed: {e}")
    # Swap in. The old -wal/-shm belong to the old file: set them aside first (this also fails, changing
    # nothing, if another program has the memory open), put them back if the swap fails, delete them after it works.
    aside = []
    try:
        for side in _sidecars(target):
            if side.exists():
                gone = side.with_name(side.name + ".replaced")
                side.replace(gone)
                aside.append((side, gone))
        os.replace(tmp, target)
    except OSError as e:
        for side, gone in aside:
            try:
                gone.replace(side)
            except OSError:
                pass
        _delete_db(tmp)
        raise MoonstemError(f"restore failed, your memory was not changed (is it open in another program?): {e}")
    for _, gone in aside:
        try:
            gone.unlink()
        except OSError:
            pass
    for side in _sidecars(tmp):                         # (none expected: closing the temp file merges them in)
        try:
            side.unlink()
        except OSError:
            pass
    move_base_aside(target.parent)                      # the old sync base describes the old memory
    return {"notes": len(data["nodes"]), "links": len(data["edges"]), "clusters_renamed": renamed,
            "path": str(target)}


def _reapply_cluster_names(v, named: list[dict]) -> int:
    """Clusters are rebuilt from scratch; give each saved name to the new cluster with the most
    overlapping members (same universe and level)."""
    from .clusters import MATCH_MIN, jaccard
    done = 0
    for saved in named:
        best, best_score = None, MATCH_MIN
        for c in v.db.execute("SELECT id FROM clusters WHERE universe = ? AND level = ?", (saved["universe"], saved["level"])):
            members = {r[0] for r in v.db.execute(
                "SELECT node_id FROM memberships WHERE cluster_id = ? AND is_primary = 1", (c["id"],))}
            score = jaccard(members, set(saved["members"]))
            if score >= best_score:
                best, best_score = c["id"], score
        if best:
            v.rename_cluster(best, saved["name"])
            done += 1
    return done


def daily(vault) -> Path | None:
    """Write today's automatic backup if there isn't one yet, then prune old ones."""
    folder = backup_dir()
    today = time.strftime("%Y-%m-%d")
    if folder.exists() and any(folder.glob(f"moonstem-{today}*_auto.json")):
        return None
    if not vault.db.execute("SELECT 1 FROM nodes LIMIT 1").fetchone():
        return None                                    # nothing to back up yet
    path = write(vault, folder / f"moonstem-{today}_auto.json")
    prune(folder)
    return path


def prune(folder: Path | None = None, keep: int = KEEP, keep_safety: int = KEEP_SAFETY) -> int:
    """Keep the newest `keep` daily backups and the newest `keep_safety` safety backups.
    Anything else (backups made by hand) is never deleted. Returns how many were removed."""
    files = sorted((folder or backup_dir()).glob("moonstem-*.json"), key=lambda p: p.name, reverse=True)
    auto = [p for p in files if p.name.endswith("_auto.json")]
    safety = [p for p in files if p.name.endswith(SAFETY_SUFFIXES)]
    doomed = auto[keep:] + safety[keep_safety:]
    for old in doomed:
        old.unlink()
    return len(doomed)


def main(argv: list[str]) -> int:
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    from .vault import MoonstemError, Vault
    action = argv[0] if argv else "backup"
    try:
        if action == "backup":
            with Vault() as v:
                path = write(v, argv[1] if len(argv) > 1 else None)
            print(f"✓ backup written: {path} ({path.stat().st_size / 1024:.0f} KB)")
            return 0
        if action == "restore":
            if len(argv) < 2:
                print("usage: python -m moonstem restore <backup.json> [--force]")
                return 2
            r = restore(argv[1], force="--force" in argv)
            print(f"✓ restored {r['notes']} notes and {r['links']} links into {r['path']} "
                  f"({r['clusters_renamed']} cluster names re-applied)")
            return 0
        if action == "backups":
            files = sorted(backup_dir().glob("moonstem-*.json"), reverse=True)
            print(f"{backup_dir()}:" if files else f"no backups yet in {backup_dir()}")
            for f in files:
                print(f"  {f.name}  ({f.stat().st_size / 1024:.0f} KB)")
            return 0
    except MoonstemError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 2
