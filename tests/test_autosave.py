"""Saving as you go: the save reminder, the visible recall line, and the Stop hook check.

Run with:  python -m unittest -v
"""
import json
import tempfile
import unittest
from pathlib import Path

from moonstem import hook, stophook
from moonstem.install import STOP_MARK, add_hook, remove_hook


def user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def tool_result():
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}}


def assistant(*blocks):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}


def save(title, tool="memory_remember"):
    return {"type": "tool_use", "name": f"mcp__moonstem__{tool}", "input": {"title": title, "body": "x"}}


class AutosaveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "session.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def transcript(self, *entries):
        self.log.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
        return {"transcript_path": str(self.log), "stop_hook_active": False}

    # ---------------------------------------------------------------- before the reply
    def test_save_reminder_only_for_messages_with_substance(self):
        self.assertIn("memory_remember", json.loads(hook.hook_output(None, "I just started a job at the bakery on Main St"))
                      ["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(hook.hook_output(None, "ok thanks"), "")             # acknowledgement: nothing
        self.assertEqual(hook.hook_output(None, "/clear"), "")                # slash command: nothing
        self.assertEqual(hook.hook_output(None), "")                          # old callers: unchanged

    def test_recall_is_shown_to_the_user(self):
        block = "Moonstem memory, auto-recalled...\n## Biology test [id:abc, school]\nFriday.\n- Gym [id:def]\n"
        out = json.loads(hook.hook_output(block, "when is my biology test"))
        self.assertEqual(out["systemMessage"], "🌙 Moonstem recalled: Biology test · Gym")
        self.assertIn("Biology test", out["hookSpecificOutput"]["additionalContext"])

    # ---------------------------------------------------------------- after the reply
    def test_saves_are_shown_and_not_nagged(self):
        data = self.transcript(user("My sister Mia is moving to Seattle in March"),
                               assistant(save("Sister Mia moving to Seattle")), tool_result(),
                               assistant({"type": "text", "text": "Saved that."}))
        out = stophook.decide(data)
        self.assertEqual(out, {"systemMessage": "🌙 Moonstem saved: “Sister Mia moving to Seattle”"})

    def test_a_substantive_exchange_with_no_save_gets_one_nudge(self):
        data = self.transcript(user("old turn"), assistant(save("Old note")), tool_result(),
                               user("I decided to switch my major to computer science next semester"),
                               assistant({"type": "text", "text": "Nice choice!"}))
        out = stophook.decide(data)
        self.assertEqual(out["decision"], "block")                            # the earlier save doesn't count
        self.assertIn("memory_remember", out["reason"])
        self.assertIsNone(stophook.decide({**data, "stop_hook_active": True}))   # never twice in a row

    def test_small_talk_and_commands_are_left_alone(self):
        self.assertIsNone(stophook.decide(self.transcript(user("ok cool thanks"), assistant({"type": "text", "text": "!"}))))
        self.assertIsNone(stophook.decide(self.transcript(user("<command-name>/clear</command-name>"))))
        self.assertIsNone(stophook.decide({"transcript_path": str(Path(self.tmp.name) / "missing.jsonl")}))

    def test_updates_count_as_saving(self):
        data = self.transcript(user("Actually the bakery job starts Monday not Tuesday"),
                               assistant(save("Bakery job", "memory_update")))
        self.assertEqual(stophook.decide(data)["systemMessage"], "🌙 Moonstem updated: “Bakery job”")

    # ---------------------------------------------------------------- installing it
    def test_stop_hook_install_is_separate_and_reversible(self):
        settings = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "someone-else.exe"}]}]}}
        cmd = f'"python" {STOP_MARK}'
        self.assertTrue(add_hook(settings, cmd, "Stop", STOP_MARK))
        self.assertFalse(add_hook(settings, cmd, "Stop", STOP_MARK))           # already there
        self.assertNotIn("UserPromptSubmit", settings["hooks"])                # the other event untouched
        self.assertTrue(remove_hook(settings, "Stop", STOP_MARK))
        self.assertEqual(settings["hooks"]["Stop"], [{"hooks": [{"type": "command", "command": "someone-else.exe"}]}])
        self.assertFalse(remove_hook(settings))                                # no recall hook to remove


if __name__ == "__main__":
    unittest.main()
