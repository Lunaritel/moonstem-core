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

SAVE_TOOLS = ("memory_remember", "memory_remember_many", "memory_update", "memory_merge")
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
        return "\n".join(texts)        # "" for an image/attachment-only message: still the user's turn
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
                    tool, inp = b["name"].rsplit("__", 1)[-1], b.get("input") or {}
                    if tool == "memory_remember_many":          # one entry per note in the batch
                        notes = inp.get("notes") if isinstance(inp.get("notes"), list) else []
                        for n in reversed(notes):
                            saves.append({"tool": "memory_remember", **(n if isinstance(n, dict) else {})})
                    else:
                        saves.append({"tool": tool, **inp})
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
        data = json.loads(raw or "{}")
        out = decide(data)
        if out:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stdout.write(json.dumps(out, ensure_ascii=False))
            sys.stdout.flush()
    except Exception:                    # never stop Claude from finishing because of us
        _log_error("stop", t0)
        return 0
    try:
        record_session(data)
    except Exception:
        _log_error("stop/session", t0)
    return 0


def _connect_current():
    """A connection to the existing, current-schema database, or None. Never creates or migrates
    one: a hook must not touch a memory file it didn't find ready."""
    import sqlite3
    from .db import SCHEMA_VERSION, connect, default_path
    path = default_path()
    if not path.is_file():
        return None
    probe = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        if probe.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            return None
    finally:
        probe.close()
    return connect(path, timeout=1)


def record_session(data: dict) -> dict:
    """Learn which session this is and which notes it saved (sessions, Phase 11), and file the
    recall spool the per-message hook left (which notes were attached to which session)."""
    from .sessions import ingest, ingest_spool
    if not data.get("session_id"):
        return {}
    conn = _connect_current()
    if conn is None:
        return {}
    try:
        out = ingest(conn, data)
        try:
            from .db import default_path
            n = ingest_spool(conn, default_path().parent)
            if n:
                out = {**out, "recalled": n}
        except Exception:
            _log_error("stop/spool", time.time())     # recall events are a bonus: never fail the hook
        return out
    finally:
        conn.close()


def session_end(data: dict) -> bool:
    """Claude Code's SessionEnd hook: file the rest of the conversation, then give the session an
    automatic summary if Claude wrote none. True if a summary was written."""
    from .sessions import finish
    sid = data.get("session_id")
    if not sid:
        return False
    try:
        record_session(data)
    except Exception:
        _log_error("session-end/record", time.time())     # the summary below is still worth writing
    conn = _connect_current()
    if conn is None:
        return False
    try:
        tp = data.get("transcript_path")
        return finish(conn, sid, Path(tp) if tp else None)
    finally:
        conn.close()


def end_main() -> int:
    t0 = time.time()
    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
        session_end(json.loads(raw or "{}"))
    except Exception:
        _log_error("session-end", t0)
    return 0


def _log_error(where: str, t0: float) -> None:
    try:
        from .db import default_path
        with open(default_path().parent / "hook.log", "a", encoding="utf-8") as f:
            f.write(f"--- {where} {time.ctime()} ({time.time() - t0:.2f}s)\n{traceback.format_exc()}\n")
    except Exception:
        pass
