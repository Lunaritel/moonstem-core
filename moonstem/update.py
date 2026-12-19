"""Keep Moonstem's own code up to date: `python -m moonstem update [status|run|auto|off|on]`.

Moonstem is installed "editable" from a git checkout, so updating the program means updating that folder
from GitHub. This does the safe version of `git pull`:

  - only on the main branch (a computer where you're developing on another branch is left alone),
  - only if you have no uncommitted changes to tracked files,
  - only a fast-forward (it never rewrites or merges your history; if the two have diverged it stops),
  - re-installs only if pyproject.toml changed (new dependencies), then
  - the background service notices the code changed and restarts itself, so nothing else is needed.

Two modes:

  - signed (Phase 17, once a release key is pinned here with `update trust add`): updates go only to version tags
    (v1.2.3) whose signature checks out against the key pinned on THIS computer (see signing.py). `update auto`
    installs them by itself; anything else (no signature, an unknown key, a changed or renamed tag, an older
    version than the one installed, a jump that isn't a fast-forward) is refused and the reason is logged.
  - check-only (no key pinned; how every computer worked from v0.1.10): `update auto` only records that main has
    new commits and Studio shows an Update button; `update run` (the click) fast-forwards to GitHub's main.

`update auto` is started by the background service as its own process, at most once a day (and by a systemd timer
on cocoon). Switch it off with `update off`, or MOONSTEM_NO_AUTO_UPDATE=1.

State, in ~/.moonstem:
  update-state.json   when it last checked, what changed, the last error, whether it's switched off
  update.lock         stops two updates running at once
  update.log          one line per install or refusal, with the reason (kept short)
  release-signers     the pinned public release key(s) (signing.py)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import db as _db
from . import signing

BRANCH = os.environ.get("MOONSTEM_UPDATE_BRANCH", "main")
AUTO_EVERY = 24 * 3600          # automatic checks: at most once a day
RETRY_AFTER_ERROR = 3600        # ...but after a failed one (offline), try again in an hour
LOCK_STALE = 15 * 60            # a lock older than this was left by a crashed update
LOG_MAX = 64 * 1024             # update.log: past this size, keep the newer half
TAG_NS = "refs/moonstem/tags/"  # GitHub's v* tags are fetched here, so they never overwrite this repo's own tags
UNIT = re.compile(r"[A-Za-z0-9@._-]{1,80}\.service")
NO_WINDOW = 0x08000000


class UpdateError(Exception):
    pass


class SetupError(UpdateError):
    """A problem on this computer that retrying won't fix (e.g. an empty or damaged release-signers file).
    The automatic check then waits a day, not an hour, so update.log doesn't get a line every hour."""


def home(h: Path | None = None) -> Path:
    return Path(h) if h else _db.default_path().parent


# Updates are only taken from the official repo. A checkout whose origin points anywhere else (a fork, a mirror,
# an address someone changed) is left alone: an automatic update runs whatever code it downloads.
OFFICIAL = re.compile(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)Lunaritel/moonstem(?:-core)?(?:\.git)?/?",   # (moonstem-core: the public copy)
                      re.IGNORECASE)


# An SSH host alias from ~/.ssh/config (e.g. "git@github-moonstem:Lunaritel/moonstem.git", used with a read-only
# deploy key) is trusted only if ssh itself says the alias really connects to github.com.
ALIAS = re.compile(r"git@([A-Za-z0-9][A-Za-z0-9._-]{0,62}):Lunaritel/moonstem(?:-core)?(?:\.git)?/?", re.IGNORECASE)


def _ssh_hostname(alias: str) -> str:
    """The real host name ssh would connect to for this alias ('' if ssh can't tell)."""
    try:
        r = subprocess.run(["ssh", "-G", alias], capture_output=True, text=True, timeout=10,
                           encoding="utf-8", errors="replace", creationflags=NO_WINDOW if os.name == "nt" else 0)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    for line in r.stdout.splitlines():
        key, _, value = line.partition(" ")
        if key.lower() == "hostname":
            return value.strip().lower()
    return ""


def trusted_origin(url: str) -> bool:
    url = url.strip()
    if OFFICIAL.fullmatch(url):
        return True
    m = ALIAS.fullmatch(url)
    return bool(m) and _ssh_hostname(m.group(1)) == "github.com"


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
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")    # Studio and the background job may write at once
    tmp.write_text(json.dumps(s, indent=1), encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, p)
            break
        except PermissionError:                         # Windows: the other writer has it open for a moment
            if attempt == 4:
                raise
            time.sleep(0.2)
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


def _extras() -> list[str]:
    """The optional parts installed here, found by one module each. uvicorn also comes with [mcp], so [remote] is
    then added too: harmless, it only brings the higher security minimums of what mcp already installed."""
    import importlib.util
    return [x for x, mod in (("mcp", "mcp"), ("studio", "webview"), ("remote", "uvicorn"))
            if importlib.util.find_spec(mod)]


def _uv() -> str | None:
    """uv's path, for an environment made with uv, which has no pip. systemd's PATH is short,
    so ~/.local/bin (where uv's installer puts it) is looked at too."""
    for p in (shutil.which("uv"), Path.home() / ".local" / "bin" / "uv"):
        if p and Path(p).is_file():
            return str(p)
    return None


def _pip_cmd(root: Path) -> list[str]:
    """The reinstall command: pip if this Python has it, else uv pointed at this Python."""
    import importlib.util
    extras = _extras()
    target = f"{root}[{','.join(extras)}]" if extras else str(root)
    if importlib.util.find_spec("pip"):
        return [sys.executable, "-m", "pip", "install", "-e", target, "--quiet"]
    uv = _uv()
    if uv:
        return [uv, "pip", "install", "--python", sys.executable, "-e", target, "--quiet"]
    raise UpdateError("can't re-install: this Python has no pip and uv wasn't found")


def _pip(root: Path) -> None:
    """Re-run the editable install (only called when pyproject.toml changed). Keeps the optional parts
    that are installed here ([mcp], [studio], [remote]), so a new or changed dependency of theirs arrives too."""
    r = subprocess.run(_pip_cmd(root), capture_output=True, text=True, timeout=600,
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


def log(h, message: str) -> None:
    """One line in update.log (what got installed, what was refused and why)."""
    p = home(h) / "update.log"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > LOG_MAX:
            keep = p.read_text(encoding="utf-8", errors="replace")[-LOG_MAX // 2:]
            p.write_text(keep[keep.find("\n") + 1:], encoding="utf-8")
        with p.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + signing.clean(message, 300) + "\n")
    except OSError:
        pass


def signed_mode(h: Path | None = None) -> bool:
    """Signed once a signers file exists, even if it's damaged or empty (then nothing installs)."""
    return signing.pinned_file_exists(h)


def _batch(root: Path, names: list[str]) -> dict[str, tuple[str, bytes] | None]:
    """Many objects in ONE git call (git cat-file --batch): {name: (type, content), or None if missing}."""
    if not names:
        return {}
    try:
        r = subprocess.run(["git", "cat-file", "--batch"], cwd=str(root), input="".join(n + "\n" for n in names).encode(),
                           capture_output=True, timeout=120, creationflags=NO_WINDOW if os.name == "nt" else 0)
    except FileNotFoundError:
        raise UpdateError("git isn't installed or isn't on PATH")
    except subprocess.TimeoutExpired:
        raise UpdateError("git cat-file took too long")
    out, data, pos = {}, r.stdout, 0
    for name in names:
        nl = data.find(b"\n", pos)
        if nl < 0:
            break
        head = data[pos:nl].split(b" ")
        if len(head) != 3 or head[-1] == b"missing" or not head[2].isdigit():
            out[name], pos = None, nl + 1
            continue
        size = int(head[2])
        out[name] = (head[1].decode("ascii", "replace"), data[nl + 1:nl + 1 + size])
        pos = nl + 1 + size + 1
    return out


def _is_ancestor(a: str, b: str, root: Path) -> bool:
    return _git(["merge-base", "--is-ancestor", a, b], root).returncode == 0


def _vstr(v) -> str:
    return "v" + ".".join(map(str, v)) if v else "none"


MAX_CHECKS = 50                 # signature checks per run at most (a flood of fake tags can't stall it)


MAX_TAG_BYTES = 64 * 1024        # a release tag is a few hundred bytes


def _check_one(root: Path, h, name: str, sha: str) -> dict:
    """One tag: the signature, then that it names a real downloaded commit whose pyproject.toml has its version."""
    size = _git(["cat-file", "-s", sha], root).stdout.strip()
    if not size.isdigit() or int(size) > MAX_TAG_BYTES:
        return {"ok": False, "tag": name, "why": "the tag object is too big (or unreadable) to be a release"}
    raw = _batch(root, [sha]).get(sha)
    r = signing.verify_tag(raw[1] if raw and raw[0] == "tag" else b"", name, h)
    if not r["ok"]:
        return r
    got = _batch(root, [r["commit"], f"{r['commit']}:pyproject.toml"])
    obj, text = got.get(r["commit"]), got.get(f"{r['commit']}:pyproject.toml")
    # only ever a real commit is fast-forwarded to (never a tag object: git merge on tags had CVE-2026-114467)
    if not obj or obj[0] != "commit":
        return {"ok": False, "tag": name, "why": "it doesn't point to a downloaded commit"}
    code = signing.pyproject_version(text[1].decode("utf-8", "replace")) if text else None
    if f"v{code}" != name:
        return {"ok": False, "tag": name, "why": f"the code it points to says version {signing.clean(code, 30)}"}
    return r


def _check_signed(root: Path, h, dry_run: bool) -> dict:
    """Signed mode: fast-forward to the newest validly signed tag that's newer than what's installed.
    Tags are looked at newest first and the look stops at the first decision, so old tags cost nothing."""
    if not signing.trusted(h):
        raise SetupError(f"{signing.signers_path(h)} has no usable release key, so nothing will be installed: "
                          "pin one with python -m moonstem update trust add, or delete the file to go back to "
                          "check-only")
    try:
        signing.ssh_keygen()
    except signing.SigningError as e:
        raise UpdateError(str(e))
    f = _git(["fetch", "--no-tags", "--prune", "origin", f"+refs/tags/v*:{TAG_NS}v*"], root)
    if f.returncode != 0:
        raise UpdateError(f"couldn't reach GitHub: {(f.stderr or f.stdout).strip()[:200]}")
    head = _out(["rev-parse", "HEAD"], root)
    history = set(_out(["rev-list", "HEAD"], root).split())
    s = state(h)
    floor = tuple((s.get("installed") or {}).get("version") or ()) or None
    fmt = "--format=%(refname:lstrip=3) %(objecttype) %(objectname) %(*objectname)"
    tags = []
    for line in _out(["for-each-ref", fmt, TAG_NS], root).splitlines():
        name, kind, sha, peeled = (line.split(" ") + ["", "", "", ""])[:4]
        v = signing.version_of(name)
        if v is not None and not (floor and v <= floor and (peeled or sha) in history):   # the past: skip
            tags.append((v, name, kind, sha))
    tags.sort(reverse=True)
    refused, best, base, newest, checks = [], None, None, None, 0
    for i, (v, name, kind, sha) in enumerate(tags):
        if kind != "tag":
            refused.append({"tag": name, "why": "not signed (a plain tag)"})
            continue
        if checks >= MAX_CHECKS:
            refused.append({"tag": f"({len(tags) - i} more)", "why": f"not checked: over {MAX_CHECKS} tags at once"})
            break
        checks += 1
        try:
            g = _check_one(root, h, name, sha)
        except signing.SigningError as e:
            raise UpdateError(str(e))
        if not g["ok"]:
            refused.append(g)
            continue
        newest = newest or g
        if g["commit"] in history:              # already here: this and everything older is the past
            base = g
            break
        if floor and v <= floor:
            refused.append({"tag": name, "why": f"older than the installed {_vstr(floor)}: never going back"})
            continue
        if _is_ancestor(head, g["commit"], root):
            best = g
            break
        refused.append({"tag": name, "why": "not a fast-forward from this copy (it has commits the tag doesn't): "
                                            "needs a human"})
    floor = max([x for x in (floor, base and base["version"]) if x], default=None)
    out = {"mode": "signed", "refused": refused,
           "newest": newest["tag"] if newest else (s.get("installed") or {}).get("tag"),   # older ones were skipped
           "installed": _vstr(floor) if floor else None, "base": base,
           "past_base": int(_out(["rev-list", "--count", f"{base['commit']}..{head}"], root)) if base else None}
    if best is None:
        return {**out, "status": "up-to-date", "version": head[:7], "ahead": 0}
    new = best["commit"]
    changed = _out(["diff", "--name-only", head, new], root).splitlines()
    behind = int(_out(["rev-list", "--count", f"{head}..{new}"], root))
    if dry_run:
        return {**out, "status": "available", "behind": behind, "from": head[:7], "to": new[:7], "tag": best["tag"]}
    with _Lock(h):
        m = _git(["merge", "--ff-only", new], root)
        if m.returncode != 0:
            raise UpdateError(f"couldn't fast-forward: {(m.stderr or m.stdout).strip()[:200]}")
        _save_state(h, installed={"tag": best["tag"], "version": list(best["version"]), "commit": new,
                                  "fingerprint": best["fingerprint"], "at": time.time()}, restart_pending=True)
        if "pyproject.toml" in changed:
            _save_state(h, pip_pending=True)
            _pip(root)
            _save_state(h, pip_pending=False)
    return {**out, "status": "updated", "behind": behind, "from": head[:7], "to": new[:7], "tag": best["tag"],
            "fingerprint": best["fingerprint"], "installed": best["tag"], "files": len(changed),
            "reinstalled": "pyproject.toml" in changed}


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
    if signed_mode(h):
        if state(h).get("pip_pending") and not dry_run:
            try:                                      # a broken install must never stop the release that fixes it
                with _Lock(h):
                    _pip(root)
                    _save_state(h, pip_pending=False)
            except UpdateError as e:
                log(h, f"reinstall still failing (trying again after the next update): {e}")
        return _check_signed(root, h, dry_run)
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


def _record_signed(h, r: dict) -> dict:
    """Remember (and log) what signed mode decided: the installed version, the newest signed tag seen, and
    why anything was refused. A refusal is logged when it's new, not every day."""
    extra = {"newest_seen": r.get("newest"), "refused": r.get("refused", [])[:10]}
    base = r.get("base")
    inst_v = tuple((state(h).get("installed") or {}).get("version") or ())
    if base and tuple(base["version"]) > inst_v:     # first run with a key, or a newer signed version already here
        extra["installed"] = {"tag": base["tag"], "version": list(base["version"]), "commit": base["commit"],
                              "fingerprint": base["fingerprint"], "at": None}
    seen = signing.version_of(state(h).get("newest_seen") or "")
    if seen and (signing.version_of(r.get("newest") or "") or (0,)) < seen and r["status"] != "updated":
        log(h, f"warning: {state(h)['newest_seen']} was on GitHub before and isn't now (deleted, or held back?)")
        extra["newest_seen"] = state(h)["newest_seen"]        # keep showing the highest one ever seen
    before = {(x["tag"], x["why"]) for x in state(h).get("refused") or []}
    for x in extra["refused"]:
        if (x["tag"], x["why"]) not in before:
            log(h, f"refused {x['tag']}: {x['why']}")
    if r["status"] == "updated":
        log(h, f"installed {r['tag']} ({r['from']} -> {r['to']}), signed by {r['fingerprint']}")
    return extra


def run(*, root: Path | None = None, h: Path | None = None, dry_run: bool = False) -> dict:
    """check(), plus remembering the outcome in update-state.json (and update.log in signed mode)."""
    try:
        try:
            r = check(root=root, h=h, dry_run=dry_run)
        except signing.SigningError as e:
            raise UpdateError(str(e))
    except UpdateError as e:
        if not dry_run:
            _save_state(h, last_attempt=time.time(), last_error=str(e), last_error_setup=isinstance(e, SetupError))
            log(h, f"error: {e}")
        raise
    if not dry_run:
        extra = {"last_update": time.time(), "last_change": f"{r['from']} -> {r['to']}"} \
            if r["status"] == "updated" else {}
        if r["status"] in ("updated", "up-to-date"):
            extra["available"] = None                 # whatever was waiting is installed now
        if r.get("mode") == "signed":
            extra.update(_record_signed(h, r))
        _save_state(h, last_attempt=time.time(), last_check=time.time(), last_error=None, last_error_setup=False,
                    last_status=r["status"], last_why=r.get("why"), **extra)
    return r


def enabled(h: Path | None = None) -> bool:
    return not state(h).get("disabled") and not os.environ.get("MOONSTEM_NO_AUTO_UPDATE")


def due(h: Path | None = None) -> bool:
    """Cheap test the background service uses before it starts a process: switched on and a day since the last try?"""
    if not enabled(h):
        return False
    s = state(h)
    # offline? try again soon, not tomorrow. A setup problem (bad key file) won't fix itself, so wait the full
    # day, but only while it's still there: once a key is pinned (or the file deleted) the hourly retry is back.
    stuck = s.get("last_error_setup") and signed_mode(h) and not signing.trusted(h)
    wait = AUTO_EVERY if stuck or not s.get("last_error") else RETRY_AFTER_ERROR
    return time.time() - max(s.get("last_check", 0), s.get("last_attempt", 0)) >= wait


def auto(h: Path | None = None, root: Path | None = None, force: bool = False) -> str:
    """Background entry point (daily). Signed mode: install the newest validly signed version. Check-only mode
    (no release key pinned): only record that a new version is waiting. Never raises. force: skip the
    once-a-day test (cocoon's systemd timer decides when), but never the off switch."""
    if not enabled(h) if force else not due(h):
        return "off or recent"
    try:
        if signed_mode(h):
            r = run(root=root, h=h)
            return r["status"] + (f" {r['tag']}" if r.get("tag") else "") + (f": {r['why']}" if r.get("why") else "")
        r = check(root=root, h=h, dry_run=True)
        waiting = {"behind": r["behind"], "from": r["from"], "to": r["to"]} if r["status"] == "available" else None
        _save_state(h, last_attempt=time.time(), last_check=time.time(), last_error=None, last_error_setup=False,
                    last_status=r["status"], last_why=r.get("why"), available=waiting)
        return r["status"] + (f": {r['why']}" if r.get("why") else "")
    except Exception as e:                                       # background: record, never crash
        _save_state(h, last_attempt=time.time(), last_error=str(e), last_error_setup=isinstance(e, SetupError))
        return f"error: {e}"


def restart_unit(unit: str) -> bool:
    """Cocoon: restart a systemd user service after an install (the name is checked, never passed to a shell)."""
    if not UNIT.fullmatch(unit):
        raise UpdateError(f"not a service name: {signing.clean(unit, 60)}")
    return subprocess.run(["systemctl", "--user", "restart", unit], timeout=60).returncode == 0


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


def _until(k: dict) -> str:
    if k.get("expires") is None:
        return ""
    gone = time.time() >= k["expires"]           # display only: the real check uses online clocks
    return f"  ({'expired' if gone else 'expires'} after {signing.last_day(k['expires'])})"


def _trust_main(args: list[str]) -> int:
    h = None
    if not args or args[0] == "list":
        keys = signing.trusted(h)
        if not keys:
            print("no release key pinned: this computer only checks for updates (python -m moonstem update trust add ...)")
        for k in keys:
            print(f"{k['fingerprint']}  {k['type']}  {k['comment']}{_until(k)}")
        return 0
    if args[0] == "add" and len(args) >= 2:
        text = Path(args[2]).read_text(encoding="utf-8") if args[1] == "--file" and len(args) == 3 \
            else " ".join(args[1:])
        r = signing.trust_add(text, h)
        print(("✓ pinned " if r["added"] else "already pinned: ") + r["fingerprint"]
              + "\n  check this fingerprint matches the one on the release PC. Updates now install by themselves"
                " when they're signed with it.")
        return 0
    if args[0] == "expire" and len(args) == 3:
        try:
            ok = signing.trust_expire(args[1], args[2], h)
        except signing.SigningError as e:
            print(e)
            return 2
        if not ok:
            print(f"no pinned key {signing.clean(args[1], 80)} (see: python -m moonstem update trust list)")
            return 1
        what = "for good" if args[2] == "never" else f"until the end of {args[2]} (UTC, by online clocks)"
        log(h, f"release key {args[1]} is now trusted {what}")
        print(f"✓ {args[1]} is now trusted {what}")
        return 0
    if args[0] == "remove" and len(args) == 2:
        if signing.trust_remove(args[1], h):
            log(h, f"unpinned release key {args[1]}")
            print(f"✓ removed {args[1]}" + ("" if signing.trusted(h) else
                                              ": no key left, so nothing installs until you pin one (to go back "
                                              f"to check-only, delete {signing.signers_path(h)})"))
            return 0
        print(f"no pinned key {signing.clean(args[1], 80)} (see: python -m moonstem update trust list)")
        return 1
    print('usage: python -m moonstem update trust list | add "<public key>" | add --file <key.pub> | remove <SHA256:...>'
          ' | expire <SHA256:...> <YYYY-MM-DD|never>')
    return 2


def _status_lines(s: dict) -> str:
    keys = signing.trusted()
    mode = ("signed (installs verified versions by itself)" if keys else
            "signed, but NO usable key pinned: nothing installs" if signed_mode() else "check-only (no release key pinned)")
    lines = [f"folder: {code_root()}",
             f"mode: {mode}"
             f", daily run {'on' if enabled() else 'off'}"]
    for k in keys:
        lines.append(f"trusted key: {k['fingerprint']} {k['comment']}".rstrip() + _until(k))
    lines.extend(signing.key_warnings())
    inst = s.get("installed") or {}
    if inst:
        lines.append(f"installed: {inst.get('tag')} ({str(inst.get('commit'))[:7]})"
                     + (f", {_ago(inst['at'])}" if inst.get("at") else ", the version found here at setup"))
    if s.get("newest_seen"):
        lines.append(f"newest signed version on GitHub: {s['newest_seen']}")
    lines.append(f"last check: {_ago(s.get('last_check'))}\nlast update: {_ago(s.get('last_update'))}"
                 + (f" ({s['last_change']})" if s.get("last_change") else ""))
    for x in s.get("refused") or []:
        lines.append(f"refused {signing.clean(x.get('tag'), 40)}: {signing.clean(x.get('why'))}")
    if s.get("last_error"):
        lines.append(f"last error: {signing.clean(s['last_error'], 300)}")
    lines.append(f"log: {home() / 'update.log'}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    action = argv[0] if argv else "status"
    try:
        if action == "trust":
            return _trust_main(argv[1:])
        if action == "auto":
            rest = argv[1:]
            unit = rest[rest.index("--restart") + 1] if "--restart" in rest[:-1] else None
            out = auto(force="--force" in rest)
            print(signing.clean(out, 400))
            if unit and state().get("restart_pending"):   # also retried if the last restart (or install) failed
                if not restart_unit(unit):
                    log(None, f"restarting {unit} failed")
                    return 1
                _save_state(None, restart_pending=False)
                log(None, f"restarted {unit}")
            return 0 if not out.startswith("error") else 1
        if action in ("on", "off"):
            _save_state(None, disabled=(action == "off"))
            print(f"automatic updates are now {action}")
            return 0
        if action == "status" and signed_mode():
            try:
                r = run(dry_run=True)
            except UpdateError as e:
                print(_status_lines(state()))
                print(f"not updating: {e}")
                return 1
            s = {**state(), "newest_seen": r.get("newest") or state().get("newest_seen"), "refused": r.get("refused")}
            print(_status_lines(s))
            if r.get("past_base"):
                print(f"note: this copy has {r['past_base']} commit(s) past the last signed version (its own work, or "
                      f"an unsigned update from before): signed updates only arrive once they fast-forward from here")
            print({"available": f"update available: {r.get('tag')} ({r.get('from')} -> {r.get('to')}), installs on "
                                 f"the next daily run, or now with: python -m moonstem update run",
                   "up-to-date": f"up to date ({r.get('installed') or r.get('version')})",
                   "skipped": f"not updating: {r.get('why')}"}[r["status"]])
            return 0
        if action in ("run", "status"):
            r = run(dry_run=(action == "status"))
            s = state()
            if action == "status":
                if r.get("mode") == "signed":            # what this check just saw, not only the stored record
                    s = {**s, "newest_seen": r.get("newest") or s.get("newest_seen"), "refused": r.get("refused")}
                print(_status_lines(s))
                print({"available": f"update available: {r.get('tag') or ''} {r.get('behind')} new commit(s) "
                                     f"({r.get('from')} -> {r.get('to')}). Run: python -m moonstem update run",
                       "up-to-date": f"up to date ({r.get('installed') or r.get('version')})",
                       "skipped": f"not updating: {r.get('why')}"}[r["status"]])
            else:
                print({"updated": f"✓ updated {r.get('tag') or ''} {r.get('from')} -> {r.get('to')} ({r.get('files')} files"
                                   f"{', reinstalled' if r.get('reinstalled') else ''}). The background service "
                                   f"restarts itself on its next check.",
                       "up-to-date": f"✓ already up to date ({r.get('installed') or r.get('version')})",
                       "skipped": f"not updating: {r.get('why')}"}[r["status"]])
                for x in r.get("refused") or []:
                    print(f"refused {x['tag']}: {x['why']}")
            return 0
        print("usage: python -m moonstem update [status|run|auto [--force] [--restart <unit>]|on|off|trust ...]")
        return 2
    except (UpdateError, signing.SigningError, OSError) as e:
        print(f"update failed: {signing.clean(e, 400)}", file=sys.stderr)
        return 1
