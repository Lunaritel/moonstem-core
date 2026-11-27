"""Backups: the whole memory as one readable JSON file, and restoring from it.

What's in a backup (the "source of truth"): universes, spaces, notes (with keywords), links,
learned associations, and the names you or Claude gave to clusters.
What's NOT (it's derived: rebuilt from the notes on restore): meaning-vectors, the clusters
themselves, the search index. Also not the undo history: a restored memory starts fresh.

Automatic: the background service writes one backup a day to ~/.moonstem/backups and keeps the
last KEEP. Override the folder with MOONSTEM_BACKUP_DIR.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import db as _db

FORMAT = "moonstem-backup"
FORMAT_VERSION = 1
KEEP = 14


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


def restore(path: str | Path, target: str | Path | None = None, *, force: bool = False) -> dict:
    """Rebuild a memory from a backup file. Refuses to touch a memory that has notes, unless force."""
    from .vault import MoonstemError, Vault
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("format") != FORMAT:
        raise MoonstemError(f"{path} isn't a Moonstem backup")
    target = Path(target) if target else _db.default_path()
    if target.exists():
        with Vault(target, seed=False) as v:
            has_notes = v.db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        if has_notes and not force:
            raise MoonstemError(f"{target} already has {has_notes} notes; pass force=True (--force) to replace them")
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(target) + suffix)
            if p.exists():
                p.unlink()
    with Vault(target, seed=False) as v:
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
    """Write today's automatic backup if there isn't one yet, and delete all but the newest KEEP."""
    folder = backup_dir()
    today = time.strftime("%Y-%m-%d")
    if folder.exists() and any(p.name.startswith(f"moonstem-{today}") for p in folder.glob("moonstem-*.json")):
        return None
    if not vault.db.execute("SELECT 1 FROM nodes LIMIT 1").fetchone():
        return None                                    # nothing to back up yet
    path = write(vault, folder / f"moonstem-{today}_auto.json")
    prune(folder)
    return path


def prune(folder: Path | None = None, keep: int = KEEP) -> int:
    files = sorted((folder or backup_dir()).glob("moonstem-*.json"), key=lambda p: p.name, reverse=True)
    for old in files[keep:]:
        old.unlink()
    return max(0, len(files) - keep)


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
