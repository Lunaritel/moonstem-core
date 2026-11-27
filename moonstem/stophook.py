"""Claude Code Stop hook: make sure each exchange with substance gets saved to memory.

Claude Code runs this when Claude finishes a reply, passing JSON on stdin:
  {"session_id", "transcript_path", "stop_hook_active", ...}
We read the conversation log (a JSON-lines file) back to the last message you typed and look at
what Claude did since:
  - it saved or updated notes      → show "🌙 Moonstem saved: ..." and let it finish
  - it didn't, and your message had substance → ask Claude (once) to save anything lasting, or to
                                     finish silently if there's nothing. Claude already has the
                                     conversation in front of it, so this is a small extra step.
  - otherwise (short replies, slash commands, or already nudged) → do nothing
It never blocks twice in a row (stop_hook_active), and any error lets Claude finish normally.
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

SAVE_TOOLS = ("memory_remember", "memory_update", "memory_merge")
NUDGE = ("Moonstem check: before finishing, look at this exchange for anything lasting about the user or "
         "their projects (a fact, decision, preference, plan, person, deadline, something they're learning) "
         "that isn't in memory yet. Save it with memory_remember, or memory_update if a note already covers "
         "it, then mention it in a few words. If there's nothing worth keeping, reply with exactly "
         "\"🌙 nothing new to save\" and nothing else.")


def _text_of(content) -> str | None:
    """The typed text of a user entry, or None if it's a tool result (not something the user typed)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(texts) if texts else None
    return None


def last_turn(transcript: Path) -> tuple[str, list[dict]]:
    """(your last typed message, the Moonstem saves Claude made after it)."""
    saves: list[dict] = []
    lines = transcript.read_text(encoding="utf-8", errors="replace").splitlines()
    for line in reversed(lines[-3000:]):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg = e.get("message") or {}
        if e.get("type") == "assistant":
            for b in msg.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and "moonstem" in b.get("name", "") \
                        and b["name"].rsplit("__", 1)[-1] in SAVE_TOOLS:
                    saves.append({"tool": b["name"].rsplit("__", 1)[-1], **(b.get("input") or {})})
        elif e.get("type") == "user" and not e.get("isMeta"):
            text = _text_of(msg.get("content"))
            if text is not None:
                return text, list(reversed(saves))
    return "", list(reversed(saves))


def decide(data: dict) -> dict | None:
    """What to tell Claude Code: a visible note, a nudge to save, or nothing."""
    from .hook import substantive
    path = Path(data.get("transcript_path") or "")
    if not path.is_file():
        return None
    prompt, saves = last_turn(path)
    if saves:
        names = [f"“{s['title']}”" if s.get("title") else "a note" for s in saves]
        verb = "saved" if any(s["tool"] == "memory_remember" for s in saves) else "updated"
        return {"systemMessage": f"🌙 Moonstem {verb}: " + ", ".join(names[:4]) + (f" +{len(names) - 4}" if len(names) > 4 else "")}
    if data.get("stop_hook_active"):
        return None                      # already nudged this turn: never loop
    if prompt.lstrip().startswith("<") or not substantive(prompt):
        return None                      # system/command messages and "ok", "thanks"
    return {"decision": "block", "reason": NUDGE}


def main() -> int:
    t0 = time.time()
    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
        out = decide(json.loads(raw or "{}"))
        if out:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stdout.write(json.dumps(out, ensure_ascii=False))
            sys.stdout.flush()
    except Exception:                    # never stop Claude from finishing because of us
        try:
            from .db import default_path
            with open(default_path().parent / "hook.log", "a", encoding="utf-8") as f:
                f.write(f"--- stop {time.ctime()} ({time.time() - t0:.2f}s)\n{traceback.format_exc()}\n")
        except Exception:
            pass
    return 0
