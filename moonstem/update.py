"""Keep Moonstem's own code up to date: `python -m moonstem update [status|run|auto|off|on]`.

Moonstem is installed "editable" from a git checkout, so updating the program means updating that folder
from GitHub. This does the safe version of `git pull`:

  - only on the main branch (a computer where you're developing on another branch is left alone),
  - only if you have no uncommitted changes to tracked files,
  - only a fast-forward (it never rewrites or merges your history; if the two have diverged it stops),
  - re-installs only if pyproject.toml changed (new dependencies), then
  - the background service notices the code changed and restarts itself, so nothing else is needed.

Automatic mode (`update auto`) is started by the background service as its own process, at most once a
day. It only CHECKS (notify-only, v0.1.10): it records that a new version is waiting, and Studio shows an Update
button. Nothing is downloaded into the code folder until you click it or run `update run`, so new code never runs
without you choosing it. Switch the check off with `update off`, or MOONSTEM_NO_AUTO_UPDATE=1.

State, in ~/.moonstem:
  update-state.json   when it last checked, what changed, the last error, whether it's switched off
  update.lock         stops two updates running at once
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import db as _db

BRANCH = os.environ.get("MOONSTEM_UPDATE_BRANCH", "main")
AUTO_EVERY = 24 * 3600          # automatic checks: at most once a day
RETRY_AFTER_ERROR = 3600        # ...but after a failed one (offline), try again in an hour
LOCK_STALE = 15 * 60            # a lock older than this was left by a crashed update
NO_WINDOW = 0x08000000


class UpdateError(Exception):
    pass


def home(h: Path | None = None) -> Path:
    return Path(h) if h else _db.default_path().parent


# Updates are only taken from the official repo. A checkout whose origin points anywhere else (a fork, a mirror,
# an address someone changed) is left alone: an automatic update runs whatever code it downloads.
OFFICIAL = re.compile(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)Lunaritel/moonstem(?:-core)?(?:\.git)?/?",   # (moonstem-core: the public copy)
                      re.IGNORECASE)


def trusted_origin(url: str) -> bool:
    return bool(OFFICIAL.fullmatch(url.strip()))


def code_root() -> Path:
    """The folder Moonstem runs from (the git checkout, for an editable install)."""
    return Path(__file__).resolve().parent.parent


def _state_path(h) -> Path:
    return home(h) / "update-state.json"


def state(h: Path | None = None) -> dict:
    try:
        return json.loads(_state_path(h).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(h, **changes) -> dict:
    s = {**state(h), **changes}
    p = _state_path(h)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return s


def _git(args: list[str], root: Path, timeout: int = 90) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace",
                              creationflags=NO_WINDOW if os.name == "nt" else 0)
    except FileNotFoundError:
        raise UpdateError("git isn't installed or isn't on PATH")
    except subprocess.TimeoutExpired:
        raise UpdateError(f"git {args[0]} took too long (network down?)")


def _out(args: list[str], root: Path) -> str:
    r = _git(args, root)
    if r.returncode != 0:
        raise UpdateError(f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout.strip()


def _pip(root: Path) -> None:
    """Re-run the editable install (only called when pyproject.toml changed). Keeps the optional parts
    that are installed here ([mcp], [studio]), so a new or changed dependency of theirs arrives too."""
    import importlib.util
    extras = [x for x, mod in (("mcp", "mcp"), ("studio", "webview")) if importlib.util.find_spec(mod)]
    target = f"{root}[{','.join(extras)}]" if extras else str(root)
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-e", target, "--quiet"],
                       capture_output=True, text=True, timeout=600,
                       creationflags=NO_WINDOW if os.name == "nt" else 0)
    if r.returncode != 0:
        raise UpdateError(f"pip install failed: {(r.stderr or r.stdout).strip()[-200:]}")


class _Lock:
    def __init__(self, h):
        self.path = home(h) / "update.lock"

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > LOCK_STALE:
                        self.path.unlink()
                        continue
                except OSError:
                    pass
                raise UpdateError("another update is already running")
        raise UpdateError("another update is already running")

    def __exit__(self, *exc):
        try:
            self.path.unlink()
        except OSError:
            pass


def check(*, root: Path | None = None, h: Path | None = None, dry_run: bool = False) -> dict:
    """Look at GitHub and (unless dry_run) fast-forward this checkout. Returns a summary dict with
    "status": updated | up-to-date | available (dry run) | skipped, and a "why" for skipped."""
    root = Path(root) if root else code_root()
    if not (root / ".git").exists():
        return {"status": "skipped", "why": f"{root} isn't a git checkout (installed from a package?)"}
    branch = _out(["rev-parse", "--abbrev-ref", "HEAD"], root)
    if branch != BRANCH:
        return {"status": "skipped", "why": f"on branch '{branch}', not '{BRANCH}': not touching it"}
    origin = _git(["remote", "get-url", "origin"], root)
    if origin.returncode != 0:
        return {"status": "skipped", "why": "no 'origin' remote"}
    if not trusted_origin(origin.stdout):
        return {"status": "skipped", "why": "'origin' isn't the official Moonstem repo: not downloading code from it"}
    if _out(["status", "--porcelain", "--untracked-files=no"], root):
        return {"status": "skipped", "why": "you have uncommitted changes to tracked files"}
    f = _git(["fetch", "origin", BRANCH], root)
    if f.returncode != 0:
        raise UpdateError(f"couldn't reach GitHub: {(f.stderr or f.stdout).strip()[:200]}")
    old = _out(["rev-parse", "HEAD"], root)
    new = _out(["rev-parse", "FETCH_HEAD"], root)
    behind = int(_out(["rev-list", "--count", f"{old}..{new}"], root))
    ahead = int(_out(["rev-list", "--count", f"{new}..{old}"], root))
    if behind == 0:
        if state(h).get("pip_pending") and not dry_run:
            # the code arrived last time but its install failed (offline, a locked file): try again
            with _Lock(h):
                _pip(root)
                _save_state(h, pip_pending=False)
            return {"status": "up-to-date", "version": old[:7], "ahead": ahead, "reinstalled": True}
        return {"status": "up-to-date", "version": old[:7], "ahead": ahead}
    if ahead:
        return {"status": "skipped", "why": f"this copy has {ahead} commit(s) GitHub doesn't, and GitHub has "
                                            f"{behind} it doesn't: needs a human to merge"}
    changed = _out(["diff", "--name-only", old, new], root).splitlines()
    if dry_run:
        return {"status": "available", "behind": behind, "from": old[:7], "to": new[:7]}
    with _Lock(h):
        m = _git(["merge", "--ff-only", new], root)
        if m.returncode != 0:
            raise UpdateError(f"couldn't fast-forward: {(m.stderr or m.stdout).strip()[:200]}")
        if "pyproject.toml" in changed:
            _save_state(h, pip_pending=True)        # cleared only once the install worked
            _pip(root)
            _save_state(h, pip_pending=False)
    return {"status": "updated", "behind": behind, "from": old[:7], "to": new[:7], "files": len(changed),
            "reinstalled": "pyproject.toml" in changed}


def run(*, root: Path | None = None, h: Path | None = None, dry_run: bool = False) -> dict:
    """check(), plus remembering the outcome in update-state.json."""
    try:
        r = check(root=root, h=h, dry_run=dry_run)
    except UpdateError as e:
        if not dry_run:
            _save_state(h, last_attempt=time.time(), last_error=str(e))
        raise
    if not dry_run:
        extra = {"last_update": time.time(), "last_change": f"{r['from']} -> {r['to']}"} \
            if r["status"] == "updated" else {}
        if r["status"] in ("updated", "up-to-date"):
            extra["available"] = None                 # whatever was waiting is installed now
        _save_state(h, last_attempt=time.time(), last_check=time.time(), last_error=None,
                    last_status=r["status"], last_why=r.get("why"), **extra)
    return r


def enabled(h: Path | None = None) -> bool:
    return not state(h).get("disabled") and not os.environ.get("MOONSTEM_NO_AUTO_UPDATE")


def due(h: Path | None = None) -> bool:
    """Cheap test the background service uses before it starts a process: switched on and a day since the last try?"""
    if not enabled(h):
        return False
    s = state(h)
    wait = RETRY_AFTER_ERROR if s.get("last_error") else AUTO_EVERY     # offline? try again soon, not tomorrow
    return time.time() - max(s.get("last_check", 0), s.get("last_attempt", 0)) >= wait


def auto(h: Path | None = None, root: Path | None = None) -> str:
    """Background entry point: check GitHub and record whether a new version is waiting. Never installs
    (notify-only: you choose when new code runs, in Studio or with `update run`). Never raises."""
    if not due(h):
        return "off or recent"
    try:
        r = check(root=root, h=h, dry_run=True)
        waiting = {"behind": r["behind"], "from": r["from"], "to": r["to"]} if r["status"] == "available" else None
        _save_state(h, last_attempt=time.time(), last_check=time.time(), last_error=None,
                    last_status=r["status"], last_why=r.get("why"), available=waiting)
        return r["status"] + (f": {r['why']}" if r.get("why") else "")
    except Exception as e:                                       # background: record, never crash
        _save_state(h, last_attempt=time.time(), last_error=str(e))
        return f"error: {e}"


def spawn_background() -> None:
    """Start 'moonstem update auto' as a detached process (used by the background service)."""
    if not due():
        return
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe") if os.name == "nt" and exe.with_name("pythonw.exe").exists() else exe
    env = dict(os.environ)
    root = str(code_root())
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
    subprocess.Popen([str(quiet), "-m", "moonstem", "update", "auto"], **kw)


def _ago(t) -> str:
    if not t:
        return "never"
    s = int(time.time() - t)
    return f"{s // 60} min ago" if s < 3600 else f"{s // 3600} h ago" if s < 86400 else f"{s // 86400} d ago"


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    action = argv[0] if argv else "status"
    try:
        if action == "auto":
            print(auto())
            return 0
        if action in ("on", "off"):
            _save_state(None, disabled=(action == "off"))
            print(f"automatic updates are now {action}")
            return 0
        if action in ("run", "status"):
            r = run(dry_run=(action == "status"))
            s = state()
            if action == "status":
                print(f"folder: {code_root()}\ndaily check: {'on' if enabled() else 'off'} (notify-only)\n"
                      f"last check: {_ago(s.get('last_check'))}\nlast update: {_ago(s.get('last_update'))}"
                      + (f" ({s['last_change']})" if s.get("last_change") else "")
                      + (f"\nlast error: {s['last_error']}" if s.get("last_error") else ""))
                print({"available": f"update available: {r.get('behind')} new commit(s) "
                                     f"({r.get('from')} -> {r.get('to')}). Run: python -m moonstem update run",
                       "up-to-date": f"up to date ({r.get('version')})",
                       "skipped": f"not updating: {r.get('why')}"}[r["status"]])
            else:
                print({"updated": f"✓ updated {r.get('from')} -> {r.get('to')} ({r.get('files')} files"
                                   f"{', reinstalled' if r.get('reinstalled') else ''}). The background service "
                                   f"restarts itself on its next check.",
                       "up-to-date": f"✓ already up to date ({r.get('version')})",
                       "skipped": f"not updating: {r.get('why')}"}[r["status"]])
            return 0
        print("usage: python -m moonstem update [status|run|auto|on|off]")
        return 2
    except UpdateError as e:
        print(f"update failed: {e}", file=sys.stderr)
        return 1
