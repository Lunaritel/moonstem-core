"""Command line interface, for poking at the vault by hand.

    python -m moonstem add "Mitochondria" "Makes energy (ATP) for the cell." --space school --tags biology
    python -m moonstem search "cell energy"
    python -m moonstem get <id>
    python -m moonstem link <id1> <id2> --rel part_of
    python -m moonstem history
    python -m moonstem undo

The database lives at ~/.moonstem/moonstem.db; override with --db or the MOONSTEM_DB environment variable.
"""
from __future__ import annotations

import argparse
import json
import sys



def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def _print_tree(tree: list[dict], depth: int = 0) -> None:
    if not tree and depth == 0:
        print("(no clusters yet: they form once a universe has 30+ notes, or run `consolidate`)")
    for c in tree:
        spaces = ", ".join(f"{k} {n}" for k, n in c["spaces"].items())
        print(f"{'    ' * depth}- {c['name']}  [{c['size']} notes; {spaces}]  id:{c['id']}")
        _print_tree(c["children"], depth + 1)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["hook"]:              # Claude Code hook: fast path, JSON in and out
        from .hook import main as hook_main
        return hook_main()
    if argv[:1] == ["stop-hook"]:         # Claude Code Stop hook: make sure exchanges get saved
        from .stophook import main as stop_main
        return stop_main()
    if argv[:1] == ["session-end"]:       # Claude Code SessionEnd hook: file the conversation, add a fallback summary
        from .stophook import end_main
        return end_main()
    if argv[:1] in (["install"], ["uninstall"]):
        from . import install
        return install.main(argv)
    if argv[:1] == ["shortcut"]:          # Start menu + desktop shortcut for the Studio (--remove to delete)
        from .shortcut import main as shortcut_main
        return shortcut_main(argv[1:])
    if argv[:1] == ["studio"]:            # the desktop window
        from .studio.app import main as studio_main
        return studio_main(argv[1:])
    if argv[:1] in (["backup"], ["restore"], ["backups"]):   # JSON backups: backup [file] | restore <file> | backups
        from .backup import main as backup_main
        return backup_main(argv)
    if argv[:1] == ["release"]:           # sign a release tag (release PC only; asks for the key's passphrase)
        from .signing import release_main
        return release_main(argv[1:])
    if argv[:1] == ["update"]:            # keep this program's own code current from GitHub
        from .update import main as update_main
        return update_main(argv[1:])
    if argv[:1] == ["sync"]:              # keep several computers in step via a private git repo
        from .sync import main as sync_main
        return sync_main(argv[1:])
    if argv[:1] == ["daemon"]:            # background service: run | start | status | stop
        from .daemon import main as daemon_main
        return daemon_main(argv[1:])
    if argv[:1] == ["remote"]:            # read-only memory over HTTPS for Claude Duet: serve | pair | revoke | status
        try:
            from .remote import main as remote_main
        except ImportError as e:          # the [remote] extras aren't installed: say so, no traceback
            if not e.name or e.name.split(".")[0] == "moonstem":   # our own code broke: show the real error
                raise
            print(f"moonstem remote needs the [remote] extras ({e.name} is missing or too old): "
                  'pip install -e ".[remote]"', file=sys.stderr)
            return 1
        return remote_main(argv[1:])
    if argv[:1] == ["semantic"]:          # meaning search: enable / status / disable
        from .semantic_cli import main as semantic_main
        return semantic_main(argv[1:])
    if argv[:1] == ["mcp"]:               # the MCP server Claude Code talks to
        from .mcp_server import main as mcp_main
        return mcp_main()
    from .vault import MoonstemError, Vault  # loaded only here, so the hook path above stays light
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")   # Windows consoles default to an older encoding
    p = argparse.ArgumentParser(prog="moonstem", description="Moonstem memory network")
    p.add_argument("--db", default=None, help="database file (default: ~/.moonstem/moonstem.db)")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="store a new node")
    a.add_argument("title")
    a.add_argument("body", nargs="?", default="")
    a.add_argument("--universe", default="real")
    a.add_argument("--space")
    a.add_argument("--kind", default="note")
    a.add_argument("--summary", default="")
    a.add_argument("--tags", nargs="*", default=[])
    a.add_argument("--importance", type=float, default=0.5)

    g = sub.add_parser("get", help="show a full node and its links")
    g.add_argument("id")

    s = sub.add_parser("search", help="keyword search")
    s.add_argument("query")
    s.add_argument("--universe", default="real", help="'all' searches every universe")
    s.add_argument("--space")
    s.add_argument("--limit", type=int, default=10)

    u = sub.add_parser("update", help="edit a node")
    u.add_argument("id")
    for f in ("title", "summary", "body", "kind", "space"):
        u.add_argument(f"--{f}")
    u.add_argument("--tags", nargs="*")
    u.add_argument("--importance", type=float)

    f = sub.add_parser("forget", help="delete a node (undoable)")
    f.add_argument("id")

    l = sub.add_parser("link", help="connect two nodes")
    l.add_argument("src")
    l.add_argument("dst")
    l.add_argument("--rel", default="related")
    l.add_argument("--weight", type=float, default=0.5)
    l.add_argument("--cross", action="store_true", help="allow a link across universes")

    nu = sub.add_parser("universe", help="create a universe (e.g. a fictional world)")
    nu.add_argument("name")
    nu.add_argument("--kind", default="fiction", choices=["real", "fiction"])
    nu.add_argument("--description", default="")

    ns = sub.add_parser("space", help="create a space inside a universe")
    ns.add_argument("universe")
    ns.add_argument("name")
    ns.add_argument("--description", default="")

    ss = sub.add_parser("sessions", help="recent sessions (where notes came from)")
    ss.add_argument("--limit", type=int, default=20)
    ss.add_argument("--project")
    ss.add_argument("action", nargs="?", choices=["backfill"],
                    help="backfill: give old notes a session (from Claude Code logs, then by time gaps)")
    ss.add_argument("--dry-run", action="store_true", help="backfill: show what would happen, change nothing")
    ss.add_argument("--dir", help="backfill: folder of Claude Code logs (default: ~/.claude/projects)")
    s1 = sub.add_parser("session", help="one session and the notes it touched")
    s1.add_argument("ref", help="row id, session id, or a unique start of one")
    tr = sub.add_parser("trail", help="which sessions created, edited or opened a note")
    tr.add_argument("id")

    h = sub.add_parser("history", help="recent changes")
    h.add_argument("--id")
    h.add_argument("--limit", type=int, default=20)

    un = sub.add_parser("undo", help="reverse recent changes")
    un.add_argument("steps", nargs="?", type=int, default=1)

    sub.add_parser("universes", help="list universes")
    sp = sub.add_parser("spaces", help="list spaces")
    sp.add_argument("--universe")
    sub.add_parser("stats", help="counts")
    rq = sub.add_parser("recall", help="full search pipeline: ranked notes with reasons")
    rq.add_argument("query")
    rq.add_argument("--universe", default="real")
    rq.add_argument("--space")
    rq.add_argument("-k", type=int, default=10)
    cx = sub.add_parser("context", help="prompt-ready memory block within a token budget")
    cx.add_argument("query")
    cx.add_argument("--universe", default="real")
    cx.add_argument("--budget", type=int, default=1500)
    co = sub.add_parser("consolidate", help="re-sort the network into clusters now")
    co.add_argument("--universe")
    cl = sub.add_parser("clusters", help="show the cluster tree")
    cl.add_argument("--universe", default="real")
    cl.add_argument("--json", action="store_true")
    c1 = sub.add_parser("cluster", help="one cluster in detail")
    c1.add_argument("id")
    br = sub.add_parser("bridges", help="notes that sit between sections")
    br.add_argument("--universe", default="real")
    rc = sub.add_parser("rename-cluster", help="give a cluster a name")
    rc.add_argument("id")
    rc.add_argument("name")
    nc = sub.add_parser("node-clusters", help="which clusters a note belongs to")
    nc.add_argument("id")
    m = sub.add_parser("merge", help="fold one note into another (undoable)")
    m.add_argument("keep")
    m.add_argument("drop")
    sm = sub.add_parser("similar", help="notes most similar to a note")
    sm.add_argument("id")
    sm.add_argument("--limit", type=int, default=10)
    sub.add_parser("size", help="disk usage and location")
    sub.add_parser("compact", help="reclaim unused disk space")

    args = p.parse_args(argv)
    try:
        with Vault(args.db) as v:
            if args.cmd == "add":
                n = v.remember(args.title, args.body, universe=args.universe, space=args.space, kind=args.kind,
                               summary=args.summary, tags=args.tags, importance=args.importance)
                _print({**n.card(), "warnings": n.warnings})
            elif args.cmd == "get":
                _print({**v.get(args.id).to_dict(), "links": v.neighbors(args.id)})
            elif args.cmd == "search":
                uni = None if args.universe == "all" else args.universe
                _print([h.to_dict() for h in v.search(args.query, universe=uni, space=args.space, limit=args.limit)])
            elif args.cmd == "update":
                changes = {k: getattr(args, k) for k in ("title", "summary", "body", "kind", "space", "tags", "importance")
                           if getattr(args, k) is not None}
                n = v.update(args.id, **changes)
                _print({**n.card(), "warnings": n.warnings})
            elif args.cmd == "forget":
                v.forget(args.id)
                print(f"forgot {args.id} (undo with: moonstem undo)")
            elif args.cmd == "link":
                e = v.link(args.src, args.dst, args.rel, args.weight, cross_universe=args.cross)
                _print(e.__dict__)
            elif args.cmd == "universe":
                print(v.create_universe(args.name, args.kind, args.description))
            elif args.cmd == "space":
                print(v.create_space(args.universe, args.name, args.description))
            elif args.cmd == "sessions" and args.action == "backfill":
                from .backfill import run as backfill_run
                _print(backfill_run(v.db, args.dir, dry_run=args.dry_run))
            elif args.cmd == "sessions":
                _print(v.sessions(args.limit, args.project))
            elif args.cmd == "session":
                _print(v.get_session(args.ref))
            elif args.cmd == "trail":
                _print(v.trail(args.id))
            elif args.cmd == "history":
                _print(v.history(args.id, args.limit))
            elif args.cmd == "undo":
                _print(v.undo(args.steps))
            elif args.cmd == "universes":
                _print(v.universes())
            elif args.cmd == "spaces":
                _print(v.spaces(args.universe))
            elif args.cmd == "stats":
                _print(v.stats())
            elif args.cmd == "merge":
                _print(v.merge(args.keep, args.drop).card())
            elif args.cmd == "similar":
                _print(v.similar(args.id, args.limit))
            elif args.cmd == "recall":
                _print([h.to_dict() for h in v.recall(args.query, universe=args.universe, space=args.space, k=args.k)])
            elif args.cmd == "context":
                print(v.context(args.query, budget=args.budget, universe=args.universe))
            elif args.cmd == "consolidate":
                _print(v.consolidate(args.universe))
            elif args.cmd == "clusters":
                tree = v.clusters(args.universe)
                if args.json:
                    _print(tree)
                else:
                    _print_tree(tree)
            elif args.cmd == "cluster":
                _print(v.cluster(args.id))
            elif args.cmd == "bridges":
                _print(v.bridges(args.universe))
            elif args.cmd == "rename-cluster":
                _print(v.rename_cluster(args.id, args.name))
            elif args.cmd == "node-clusters":
                _print(v.node_clusters(args.id))
            elif args.cmd == "size":
                _print(v.size())
            elif args.cmd == "compact":
                _print(v.compact())
    except MoonstemError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0
