"""`moonstem install` / `moonstem uninstall`: connect Moonstem to Claude Code (user-wide), or disconnect it.

install:
  1. backs up ~/.claude/settings.json, then ADDS the auto-recall hook (UserPromptSubmit),
     leaving every existing hook (e.g. Orca's) untouched
  2. registers the MCP server for all projects: claude mcp add moonstem -s user -- <python> -m moonstem mcp
  3. creates the memory database if it doesn't exist yet
uninstall: removes exactly those two things. Your memory database is kept.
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

HOOK_MARK = "-m moonstem hook"        # how we recognise our own hook entry
STOP_MARK = "-m moonstem stop-hook"   # ...and our Stop hook (saves each exchange worth keeping)
END_MARK = "-m moonstem session-end"  # ...and our SessionEnd hook (a fallback summary for the session)
SERVER_NAME = "moonstem"


def python_exe() -> str:
    return Path(sys.executable).as_posix()   # forward slashes work in every Windows shell


def curl_exe() -> str:
    """Windows' own curl starts fastest (~85 ms); otherwise whatever curl is on PATH."""
    system = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "curl.exe"
    return system.as_posix() if system.exists() else (shutil.which("curl") or "curl")


def hook_command(create: bool = True, python: str | None = None) -> str:
    """Claude Code runs hooks with bash. Fast path: ask the background service with curl. If it isn't
    running (or doesn't answer), fall back to running the search in a fresh Python, which also starts
    the service so the next message takes the fast path. The message (JSON on stdin) is kept in $p
    so the fallback still gets it after curl has read it.

    The reply is held in $r and printed only if it is complete (curl succeeded) and starts with the
    service's proof, a secret written here and never sent to the port. So a half reply followed by the
    fallback's can't print two answers, and a program squatting on the port can't inject text.

    Fast on Windows, where Git Bash takes ~100 ms to start each program or extra process: on the fast path the
    only program started is curl. The message is read with bash's own `read` (not `$(cat)`) and handed over with
    `<<<` (not a `printf | ...` pipe, which costs one more process). `<<<` adds a newline at the end: harmless
    in JSON."""
    from .daemon import PROOF_HEADER, header_file, port, proof, proof_file
    if create:
        proof(create=True)
    # The proof is read from its file on every message (bash's own `read`: free), not written into this command:
    # so it isn't in settings.json, and the service can start a fresh one each time without changing the hook.
    return (f"IFS= read -r -d '' p; read -r m 2>/dev/null <{_dq(proof_file().as_posix())}; m=${{m%$'\\r'}}; "
            f"r=$({_dq(curl_exe())} -sf -m 3 -X POST -H @{_dq(header_file().as_posix())} "
            f"-H '{PROOF_HEADER}: 1' --data-binary @- http://127.0.0.1:{port()}/hook <<<\"$p\") && [ -n \"$m\" ] && "
            f"case \"$r\" in \"$m\"*) printf '%s' \"${{r#\"$m\"}}\" ;; *) false ;; esac "
            f"|| {_dq(python or python_exe())} {HOOK_MARK} <<<\"$p\"")


def _dq(path: str) -> str:
    """A path inside double quotes for bash, with the characters bash would still act on there escaped
    (`$`, a backtick, `"` and a backslash): Windows allows `$` and backticks in folder names."""
    return '"' + re.sub(r'([\\$`"])', r"\\\1", path) + '"'


def settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def refresh_hooks(path: Path | None = None) -> bool:
    """Bring Moonstem's recall hook up to date in Claude Code's settings, without a manual `install`.

    The background service calls this when it starts (so also after every automatic update). It only
    rewrites a recall hook that is already there AND was installed for this memory (it names this
    memory's key file); it never adds one you removed, and never touches any other hook. The Python
    path in the existing command is kept. Returns True if the settings file changed (a backup is made)."""
    import re
    from .daemon import header_file
    path = path or settings_path()
    try:
        settings = _load(path)
    except (OSError, ValueError):
        return False                                     # unreadable settings: leave them to the user
    if not isinstance(settings, dict) or not isinstance(settings.get("hooks"), dict):
        return False
    fold = str.casefold if os.name == "nt" else (lambda s: s)    # Windows paths ignore letter case
    key = fold(header_file().as_posix())
    changed = False
    for group in settings["hooks"].get("UserPromptSubmit") or []:
        for h in (group.get("hooks") or []) if isinstance(group, dict) else []:
            cmd = h.get("command", "") if isinstance(h, dict) else ""
            if not isinstance(cmd, str) or HOOK_MARK not in cmd or key not in fold(cmd):
                continue
            m = re.search(r'\| "([^"]+)" ' + re.escape(HOOK_MARK) + r'(?: <<<"\$p")?$', cmd)   # (before v0.1.9: piped in)
            if not m:
                continue          # edited by hand: don't guess (this process may be the windowless pythonw)
            new = hook_command(create=True, python=m.group(1))
            if new != cmd:
                h["command"] = new
                changed = True
    if changed:
        _backup(path)
        _save(path, settings)
    return changed


# ------------------------------------------------------------------ settings.json (pure functions, tested)
def stop_command() -> str:
    return f'"{python_exe()}" {STOP_MARK}'


def end_command() -> str:
    return f'"{python_exe()}" {END_MARK}'


def add_hook(settings: dict, command: str, event: str = "UserPromptSubmit", mark: str = HOOK_MARK,
             timeout: int = 10) -> bool:
    """Add our hook for an event if it isn't there. Returns True if settings changed."""
    groups = settings.setdefault("hooks", {}).setdefault(event, [])
    for group in groups:
        for h in group.get("hooks", []):
            if mark in h.get("command", ""):
                if h["command"] == command:
                    return False
                h["command"] = command          # same hook, new Python path: update in place
                return True
    groups.append({"hooks": [{"type": "command", "command": command, "timeout": timeout}]})
    return True


def remove_hook(settings: dict, event: str = "UserPromptSubmit", mark: str = HOOK_MARK) -> bool:
    """Remove only our hook entries. Returns True if anything was removed."""
    hooks = settings.get("hooks", {})
    groups = hooks.get(event)
    if not groups:
        return False
    changed = False
    for group in groups:
        before = len(group.get("hooks", []))
        group["hooks"] = [h for h in group.get("hooks", []) if mark not in h.get("command", "")]
        changed |= len(group["hooks"]) != before
    if changed:
        kept = [g for g in groups if g.get("hooks")]   # drop groups that held only our hook
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    return changed


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)                       # atomic swap: never leaves a half-written settings file


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    dst = path.with_name(f"settings.json.moonstem-backup-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, dst)
    return dst


# ------------------------------------------------------------------ claude mcp
def _claude(*args: str) -> subprocess.CompletedProcess:
    exe = shutil.which("claude", path=os.environ.get("PATH", os.defpath))   # given a path: no current-folder lookup
    if not exe:
        raise RuntimeError("the `claude` command wasn't found on PATH")
    return subprocess.run([exe, *args], capture_output=True, text=True, timeout=60)


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")   # so ✓ prints on Windows consoles
    action = argv[0]
    dry = "--dry-run" in argv
    path = settings_path()
    settings = _load(path)
    say = print

    if action == "install":
        if not dry:
            from .daemon import token
            token(create=True)                      # the background service's secret key
        added_recall = add_hook(settings, hook_command(create=not dry))
        added_stop = add_hook(settings, stop_command(), "Stop", STOP_MARK)
        added_end = add_hook(settings, end_command(), "SessionEnd", END_MARK, timeout=5)
        if dry:
            if added_end:
                say(f"would add SessionEnd hook: {end_command()}")
            if added_recall:
                say(f"would add hook: {hook_command(create=False)}")
            if added_stop:
                say(f"would add Stop hook: {stop_command()}")
        elif added_recall or added_stop or added_end:
            b = _backup(path)
            _save(path, settings)
            if added_recall:
                say(f"✓ auto-recall hook added to {path}" + (f" (backup: {b.name})" if b else ""))
            if added_stop:
                say("✓ save check added: after each reply, anything worth keeping gets saved")
            if added_end:
                say("✓ session summary added: when a session ends, a short summary is filed")
        if not (added_recall or added_stop or added_end):
            say("✓ hooks already installed")

        if dry:
            say(f"would run: claude mcp add {SERVER_NAME} -s user -- {python_exe()} -m moonstem mcp")
        elif _claude("mcp", "get", SERVER_NAME).returncode == 0:
            say("✓ MCP server already registered")
        else:
            r = _claude("mcp", "add", SERVER_NAME, "-s", "user", "--", python_exe(), "-m", "moonstem", "mcp")
            if r.returncode != 0:
                say(f"✗ couldn't register the MCP server:\n{r.stderr or r.stdout}")
                return 1
            say("✓ MCP server registered for all projects (memory_* tools)")

        if not dry:
            from .vault import Vault
            with Vault() as v:
                say(f"✓ memory database: {v.path}")
            # Meaning search is the recommended setup (31 MB model); skip quietly if it can't be set up.
            from . import semantic
            if semantic.numpy_available():
                try:
                    semantic.download(say=lambda m: None)
                    with Vault() as v, v.db:
                        v.refresh_embeddings()
                    say("✓ meaning search on (python -m moonstem semantic disable to turn it off)")
                except Exception as e:
                    say(f"• meaning search not enabled ({e}); word search works without it")
            from .daemon import start_in_background
            start_in_background()
            say("✓ background service starting (python -m moonstem daemon status)")
            from . import opencode
            try:
                opencode.install(python_exe(), say)          # only if OpenCode is set up here
            except Exception as e:
                say(f"• OpenCode not configured ({e}); Claude Code is set up either way")
            from . import desktop
            try:
                desktop.install(python_exe(), say)           # the Claude desktop app's chat, if installed
            except Exception as e:
                say(f"• Claude desktop app not configured ({e})")
        say("\nRestart Claude Code to activate. Undo any time with: python -m moonstem uninstall")
        return 0

    if action == "uninstall":
        if not dry:
            from .daemon import header_file, stop
            if stop():
                say("✓ background service stopped")
            if header_file().exists():
                header_file().unlink()              # without the key file nothing restarts it
            # A broken OpenCode or desktop config must not stop the rest (hooks, MCP) from being removed.
            for name in ("opencode", "desktop"):
                try:
                    __import__(f"moonstem.{name}", fromlist=["uninstall"]).uninstall(say)
                except Exception as e:
                    say(f"• couldn't clean the {'OpenCode' if name == 'opencode' else 'Claude desktop app'} "
                        f"config ({e}); remove Moonstem from it by hand")
        removed_stop = remove_hook(settings, "Stop", STOP_MARK)
        removed_end = remove_hook(settings, "SessionEnd", END_MARK)
        removed_recall = remove_hook(settings)
        if removed_stop or removed_recall or removed_end:
            if not dry:
                _backup(path)
                _save(path, settings)
            if removed_recall:
                say("✓ auto-recall hook removed")
            if removed_stop:
                say("✓ save check removed")
            if removed_end:
                say("✓ session summary hook removed")
        else:
            say("✓ no Moonstem hook found")
        if not dry and _claude("mcp", "get", SERVER_NAME).returncode == 0:
            _claude("mcp", "remove", SERVER_NAME, "-s", "user")
            say("✓ MCP server unregistered")
        from .db import default_path
        say(f"Your memory is kept at {default_path()}. Restart Claude Code to finish.")
        return 0
    return 2
