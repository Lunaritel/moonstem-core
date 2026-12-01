"""OpenCode integration: the memory tools (MCP entry in opencode.jsonc) + automatic recall (plugin).

OpenCode's config is JSONC (JSON with // comments), which Python's json module can't read or
write without destroying the comments. So we edit it as TEXT: our entry goes between two marker
comments, which makes it easy to find, update and remove without touching anything else. Every
edit is checked by actually parsing the result (comments stripped) before anything is written,
and the original file is backed up first.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

BEGIN = "// >>> moonstem: shared long-term memory (added by `python -m moonstem install`)"
END = "// <<< moonstem"


def config_dir() -> Path:
    return Path(os.environ.get("MOONSTEM_OPENCODE_DIR") or Path.home() / ".config" / "opencode")


def config_path() -> Path | None:
    for name in ("opencode.jsonc", "opencode.json"):
        p = config_dir() / name
        if p.exists():
            return p
    return None


def plugin_path() -> Path:
    return config_dir() / "plugins" / "moonstem.js"


# ------------------------------------------------------------------------------- JSONC handling
def strip_jsonc(text: str) -> str:
    """JSONC → plain JSON: drop // and /* */ comments (outside strings) and trailing commas."""
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\":
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            i = text.find("\n", i)
            if i == -1:
                break
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end == -1:
                break                                   # unterminated comment: the rest is comment
            i = end + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def parse(text: str) -> dict:
    return json.loads(strip_jsonc(text))


def _next_significant(text: str, i: int) -> str:
    """The next character after position i that isn't whitespace or inside a comment."""
    rest = strip_jsonc(text[i:]).lstrip()
    return rest[:1]


def _entry(python: str, indent: str) -> str:
    cmd = json.dumps([python, "-m", "moonstem", "mcp"])
    return (f'{indent}"moonstem": {{\n{indent}  "type": "local",\n{indent}  "command": {cmd},\n'
            f'{indent}  "enabled": true\n{indent}}}')


def add_mcp(text: str, python: str) -> str:
    """Return the config text with Moonstem's MCP entry added (or refreshed). Comments preserved."""
    text = remove_mcp(text)
    m = re.search(r'"mcp"\s*:\s*\{', text)
    if m:
        line_start = text.rfind("\n", 0, m.start()) + 1
        indent = re.match(r"\s*", text[line_start:]).group(0) + "  "
        comma = "," if _next_significant(text, m.end()) != "}" else ""
        block = f"\n{indent}{BEGIN}\n{_entry(python, indent)}{comma}\n{indent}{END}"
        return text[:m.end()] + block + text[m.end():]
    # no "mcp" section yet: add one before the final closing brace of the top-level object
    end = text.rstrip().rfind("}")
    before = strip_jsonc(text[:end]).rstrip()
    lead = "" if before.endswith(("{", ",")) else ","
    block = (f"\n  {BEGIN}\n  {lead}\"mcp\": {{\n{_entry(python, '    ')}\n  }}\n  {END}\n")
    return text[:end].rstrip() + block + text[end:]


def remove_mcp(text: str) -> str:
    """Remove exactly our marked block (and its own line breaks); everything else stays."""
    return re.sub(r"\n[ \t]*" + re.escape(BEGIN) + r".*?" + re.escape(END), "", text, flags=re.S)


# ------------------------------------------------------------------------------- install / remove
def _backup(path: Path) -> Path:
    dst = path.with_name(f"{path.name}.moonstem-backup-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, dst)
    return dst


def install(python: str, say=print, dry: bool = False) -> bool:
    cfg = config_path()
    if cfg is None:
        return False                                      # OpenCode not set up on this machine
    old = cfg.read_text(encoding="utf-8")
    new = add_mcp(old, python)
    data = parse(new)                                     # refuse to write anything that won't parse
    assert data["mcp"]["moonstem"]["command"][0] == python
    if dry:
        say(f"would add Moonstem to {cfg} and write {plugin_path()}")
        return True
    if new != old:
        b = _backup(cfg)
        cfg.write_text(new, encoding="utf-8")
        say(f"✓ OpenCode: memory tools added to {cfg.name} (backup: {b.name})")
    else:
        say("✓ OpenCode: memory tools already configured")
    template = (Path(__file__).parent / "opencode_plugin.js").read_text(encoding="utf-8")
    plugin_path().parent.mkdir(parents=True, exist_ok=True)
    plugin_path().write_text(template.replace("__MOONSTEM_PYTHON__", python), encoding="utf-8")
    say(f"✓ OpenCode: automatic recall plugin at {plugin_path()}")
    return True


def uninstall(say=print) -> None:
    cfg = config_path()
    if cfg is not None:
        old = cfg.read_text(encoding="utf-8")
        new = remove_mcp(old)
        if new != old:
            parse(new)
            _backup(cfg)
            cfg.write_text(new, encoding="utf-8")
            say("✓ OpenCode: memory tools removed from config")
    if plugin_path().exists():
        plugin_path().unlink()
        say("✓ OpenCode: recall plugin removed")
