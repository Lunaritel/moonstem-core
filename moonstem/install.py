"""`moonstem install` / `moonstem uninstall`: connect Moonstem to Claude Code (user-wide), or disconnect it.

install:
  1. backs up ~/.claude/settings.json, then ADDS the auto-recall hook (UserPromptSubmit),
     leaving every existing hook (e.g. OtherApp's) untouched
  2. registers the MCP server for all projects: claude mcp add moonstem -s user -- <python> -m moonstem mcp
  3. creates the memory database if it doesn't exist yet
uninstall: removes exactly those two things. Your memory database is kept.
"""
from __future__ import annotations

import json
import os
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


def hook_command() -> str:
    """Claude Code runs hooks with bash. Fast path: ask the background service with curl. If it isn't
    running (or doesn't answer), fall back to running the search in a fresh Python, which also starts
    the service so the next message takes the fast path. The message (JSON on stdin) is kept in $p
    so the fallback still gets it after curl has read it."""
    from .daemon import header_file, port
    return (f"p=$(cat); printf '%s' \"$p\" | \"{curl_exe()}\" -sf -m 3 -X POST -H @\"{header_file().as_posix()}\" "
            f"--data-binary @- http://127.0.0.1:{port()}/hook || printf '%s' \"$p\" | \"{python_exe()}\" {HOOK_MARK}")


def settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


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
    exe = shutil.which("claude")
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
        added_recall = add_hook(settings, hook_command())
        added_stop = add_hook(settings, stop_command(), "Stop", STOP_MARK)
        added_end = add_hook(settings, end_command(), "SessionEnd", END_MARK, timeout=5)
        if dry:
            if added_end:
                say(f"would add SessionEnd hook: {end_command()}")
            if added_recall:
                say(f"would add hook: {hook_command()}")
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
            from . import opencode
            opencode.uninstall(say)
            from . import desktop
            desktop.uninstall(say)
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
