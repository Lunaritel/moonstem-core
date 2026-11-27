"""The Claude desktop app (its chat): connect Moonstem's memory tools.

The desktop app reads local tool servers ("MCP servers") from claude_desktop_config.json. Unlike
Claude Code it has no hooks, so memory can't be added to every message automatically: instead the
memory tools are connected and Claude is told (in the server's instructions) to look things up
itself at the start of a conversation.

Where the config lives:
  Windows, installer version    %APPDATA%\\Claude\\claude_desktop_config.json
  Windows, Microsoft Store      %LOCALAPPDATA%\\Claude-Data\\claude_<id>\\claude_desktop_config.json
  macOS                         ~/Library/Application Support/Claude/claude_desktop_config.json
Only the "moonstem" entry is added or removed; everything else in the file is kept as it was.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

NAME = "moonstem"


def config_paths() -> list[Path]:
    """Config files of desktop apps installed on this computer (the file may not exist yet)."""
    if os.environ.get("MOONSTEM_CLAUDE_DESKTOP_CONFIG"):          # tests point this at a temp file
        return [Path(os.environ["MOONSTEM_CLAUDE_DESKTOP_CONFIG"])]
    found = []
    if os.name == "nt":
        appdata, local = os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")
        if appdata and (Path(appdata) / "Claude").is_dir():
            found.append(Path(appdata) / "Claude" / "claude_desktop_config.json")
        if local:
            found += [d / "claude_desktop_config.json" for d in sorted((Path(local) / "Claude-Data").glob("claude_*"))
                      if d.is_dir()]
    elif sys.platform == "darwin":
        d = Path.home() / "Library" / "Application Support" / "Claude"
        if d.is_dir():
            found.append(d / "claude_desktop_config.json")
    else:
        d = Path.home() / ".config" / "Claude"
        if d.is_dir():
            found.append(d / "claude_desktop_config.json")
    return found


def entry(python: str) -> dict:
    return {"command": python, "args": ["-m", "moonstem", "mcp"]}


def _load(path: Path) -> dict:
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _save(path: Path, data: dict) -> None:
    if path.exists():
        shutil.copy2(path, path.with_name(f"{path.name}.moonstem-backup-{time.strftime('%Y%m%d-%H%M%S')}"))
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)                                # atomic: never a half-written config


def install(python: str, say=print) -> int:
    """Add Moonstem to every desktop app config found. Returns how many were changed."""
    changed = 0
    paths = config_paths()
    if not paths:
        say("• Claude desktop app not found; skipped")
        return 0
    for path in paths:
        try:
            data = _load(path)
        except json.JSONDecodeError:
            say(f"✗ {path} isn't valid JSON; left it alone")
            continue
        servers = data.setdefault("mcpServers", {})
        if servers.get(NAME) == entry(python):
            say(f"✓ Claude desktop app already connected ({path.parent.name})")
            continue
        servers[NAME] = entry(python)
        _save(path, data)
        changed += 1
        say(f"✓ memory tools connected to the Claude desktop app ({path})")
    if changed:
        say("  Fully quit the Claude desktop app (also from the tray) and open it again to load them.")
    return changed


def uninstall(say=print) -> int:
    changed = 0
    for path in config_paths():
        try:
            data = _load(path)
        except json.JSONDecodeError:
            continue
        if NAME in data.get("mcpServers", {}):
            del data["mcpServers"][NAME]
            _save(path, data)
            changed += 1
            say(f"✓ removed from the Claude desktop app ({path.parent.name})")
    return changed
