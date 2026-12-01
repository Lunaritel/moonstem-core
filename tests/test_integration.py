"""Phase 5 tests: secret guard, hook, MCP tools, installer. Run with:  python -m unittest -v"""
import asyncio
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from moonstem import MoonstemError, SecretError, Vault
from moonstem.guard import find_secret, luhn_ok
from moonstem.install import HOOK_MARK, add_hook, remove_hook


class GuardTest(unittest.TestCase):
    SECRETS = ["my instagram password is hunter22", "Password: Tr0ub4dor&3", "wifi pin = 4471",
               "key sk-ant-api03-abcdefghijklmnopqrstuvwxyz123", "card 4111 1111 1111 1111 exp 04/27",
               "ghp_" + "a" * 36, "AKIAIOSFODNN7EXAMPLE", "ssn 123-45-6789",
               "-----BEGIN OPENSSH PRIVATE KEY-----", "the password for wifi is bluefish99"]
    HARMLESS = ["I use a password manager", "my password is stored in 1Password", "I changed my password yesterday",
                "Biology test on Friday Nov 14", "Phone number 555-123-4567", "order #1234 5678 9012 3456",
                "x = (-b ± sqrt(b² - 4ac)) / 2a", "Saving $900, have $420", "pass the salt",
                "Dates 2024-11-05 and 1914", "my PIN is 4 digits long", "ISBN 978-0-441-17271-9"]

    def test_catches_secrets(self):
        for t in self.SECRETS:
            self.assertIsNotNone(find_secret(t), t)

    def test_no_false_alarms(self):
        for t in self.HARMLESS:
            self.assertIsNone(find_secret(t), t)

    def test_luhn(self):
        self.assertTrue(luhn_ok("4111111111111111"))
        self.assertFalse(luhn_ok("4111111111111112"))

    def test_vault_refuses_secrets_everywhere(self):
        with tempfile.TemporaryDirectory() as d, Vault(os.path.join(d, "t.db")) as v:
            with self.assertRaises(SecretError) as ctx:
                v.remember("Wifi", "the wifi password is bluefish99", space="habits")
            self.assertNotIn("bluefish99", str(ctx.exception))       # never echo the secret back
            n = v.remember("Wifi", "home network is called Fishbowl", space="habits")
            with self.assertRaises(SecretError):
                v.update(n.id, body="password: bluefish99")
            with self.assertRaises(SecretError):
                v.remember("Key", tags=["sk-ant-api03-abcdefghijklmnopqrstuvwxyz123"])
            self.assertEqual(v.stats()["nodes"], 1)


class HookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "m.db"
        with Vault(self.path) as v:
            v.create_universe("Varn")
            v.remember("Biology test", "Unit test Friday Nov 14 on cellular respiration.", space="school")
            v.remember("King Aldric", "King Aldric rules Varn from the Ember Throne.", universe="varn")

    def tearDown(self):
        self.tmp.cleanup()

    def ctx(self, prompt):
        from moonstem.hook import build_context
        return build_context(prompt, self.path)

    def test_attaches_relevant_memory(self):
        c = self.ctx("when is my biology test again?")
        self.assertIn("Biology test", c)
        self.assertIn("Moonstem memory", c)

    def test_quiet_for_trivial_or_unknown(self):
        for p in ("ok", "yes!", "continue", "/help", "", "what is quantum entanglement"):
            self.assertIsNone(self.ctx(p), p)

    def test_one_topic_questions_are_not_treated_as_ok(self):
        # regression: "what are X for" has one meaningful word but is a real question
        self.assertIn("Biology test", self.ctx("biology test?"))
        for p in ("ok", "yeah sure", "sounds good thanks", "continue", "alr bet"):
            self.assertIsNone(self.ctx(p), p)

    def test_world_name_picks_universe_but_isnt_a_search_word(self):
        # regression: "in Varn, <unknown thing>" matched every Varn note through the word "Varn"
        self.assertIsNone(self.ctx("in Varn, what's the dragon's name"))

    def test_picks_fiction_universe_when_named(self):
        self.assertIn("King Aldric", self.ctx("in Varn, who sits on the ember throne?"))
        self.assertIsNone(self.ctx("who sits on the ember throne?"))     # real life: the wall holds

    def test_no_database_no_problem(self):
        from moonstem.hook import build_context
        missing = Path(self.tmp.name) / "nope.db"
        self.assertIsNone(build_context("when is my biology test", missing))
        self.assertFalse(missing.exists())                                # didn't create one

    def test_end_to_end_process(self):
        env = {**os.environ, "MOONSTEM_DB": str(self.path)}
        run = lambda payload: subprocess.run([sys.executable, "-m", "moonstem", "hook"], input=payload,
                                             capture_output=True, env=env, timeout=30)
        bom = b"\xef\xbb\xbf"                     # some shells (PowerShell) add this marker
        out = run(bom + json.dumps({"prompt": "when is my biology test?"}).encode())
        data = json.loads(out.stdout.decode("utf-8"))
        self.assertEqual(data["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("Biology test", data["hookSpecificOutput"]["additionalContext"])
        bad = run(b"this is not json")
        self.assertEqual((bad.returncode, bad.stdout), (0, b""))          # broken input never blocks you


class McpToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        import moonstem.mcp_server as srv
        self.srv = srv
        srv._vault = Vault(Path(self.tmp.name) / "m.db")

    def tearDown(self):
        self.srv._vault.close()
        self.srv._vault = None
        self.tmp.cleanup()

    def call(self, _tool, **args):
        r = asyncio.run(self.srv.server.call_tool(_tool, args))
        text = r.content[0].text
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    def test_tool_list(self):
        names = {t.name for t in asyncio.run(self.srv.server.list_tools())}
        self.assertEqual(names, {"memory_context", "memory_get", "memory_remember", "memory_update", "memory_merge",
                                 "memory_forget", "memory_link", "memory_undo", "memory_overview",
                                 "memory_rename_cluster", "memory_universe",
                                 "memory_remember_many", "memory_get_many", "memory_list",
                                 "memory_session_summary", "memory_sessions", "memory_session_get"})

    def test_remember_get_context_flow(self):
        a = self.call("memory_remember", title="Mitochondria", body="Makes ATP for the cell. #biology", space="school")
        b = self.call("memory_remember", title="Cellular respiration", body="Cells make ATP from glucose, in the [[Mitochondria]].",
                      space="school")
        self.assertTrue(any("Mitochondria" in l for l in b["linked_to"]))
        got = self.call("memory_get", id=a["id"])
        self.assertEqual(got["title"], "Mitochondria")
        self.assertIn("Cellular respiration", self.call("memory_context", query="how do cells make ATP"))

    def test_duplicate_warning_reaches_claude(self):
        self.call("memory_remember", title="Mercury", body="Closest planet to the sun.", space="school")
        r = self.call("memory_remember", title="Mercury", body="Liquid metal element.", space="school")
        self.assertEqual(r["warnings"][0]["type"], "same_title")

    def test_errors_are_readable(self):
        from mcp.server.mcpserver.exceptions import ToolError
        with self.assertRaises(ToolError) as ctx:
            self.call("memory_remember", title="X", space="math")
        self.assertIn("Known: habits, hobbies, projects, school, writing", str(ctx.exception))
        with self.assertRaises(ToolError) as ctx:
            self.call("memory_remember", title="Wifi", body="wifi password is bluefish99")
        self.assertIn("never stores secrets", str(ctx.exception))

    def test_universe_and_undo(self):
        self.call("memory_universe", name="Varn", description="my fantasy world")
        n = self.call("memory_remember", title="Halveth", body="Capital of Varn.", universe="varn")
        self.assertEqual(n["universe"], "varn")
        self.call("memory_undo")
        self.assertEqual(self.call("memory_overview")["universes"]["varn"]["notes"], 0)


class InstallerTest(unittest.TestCase):
    OTHER = {"hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "C:/otherapp/otherapp-agent-hook.exe claude", "timeout": 10}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "C:/otherapp/otherapp-agent-hook.exe claude", "timeout": 10}]}],
    }, "theme": "dark"}

    def test_adds_without_touching_existing_hooks(self):
        s = copy.deepcopy(self.OTHER)
        self.assertTrue(add_hook(s, f'"py" {HOOK_MARK}'))
        ups = s["hooks"]["UserPromptSubmit"]
        self.assertEqual(len(ups), 2)
        self.assertEqual(ups[0], self.OTHER["hooks"]["UserPromptSubmit"][0])   # OtherApp's hook untouched
        self.assertEqual(s["hooks"]["SessionStart"], self.OTHER["hooks"]["SessionStart"])
        self.assertEqual(s["theme"], "dark")

    def test_idempotent_and_updates_path(self):
        s = copy.deepcopy(self.OTHER)
        add_hook(s, f'"py" {HOOK_MARK}')
        self.assertFalse(add_hook(s, f'"py" {HOOK_MARK}'))            # second install: no change
        self.assertTrue(add_hook(s, f'"newpy" {HOOK_MARK}'))         # Python moved: updated in place
        self.assertEqual(len(s["hooks"]["UserPromptSubmit"]), 2)

    def test_uninstall_removes_only_ours(self):
        s = copy.deepcopy(self.OTHER)
        add_hook(s, f'"py" {HOOK_MARK}')
        self.assertTrue(remove_hook(s))
        self.assertEqual(s, self.OTHER)
        self.assertFalse(remove_hook(s))
        self.assertFalse(remove_hook({}))                            # no hooks at all: fine

    def test_empty_settings(self):
        s = {}
        add_hook(s, f'"py" {HOOK_MARK}')
        self.assertTrue(remove_hook(s))
        self.assertEqual(s, {"hooks": {}})




class RealUseBugsTest(unittest.TestCase):
    """Regressions for bugs that only show up with two processes (hook + MCP server) and two sessions."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "m.db"
        with Vault(self.path) as v:
            self.bio = v.remember("Biology test", "Unit test Friday on cellular respiration", space="school").id

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self):
        env = {**os.environ, "MOONSTEM_DB": str(self.path)}
        return subprocess.run([sys.executable, "-m", "moonstem", "hook"], capture_output=True, env=env, timeout=60,
                              input=json.dumps({"prompt": "when is my biology test"}).encode())

    def test_hook_does_not_write(self):
        self.run_hook()
        with Vault(self.path) as v:
            self.assertEqual(v.get(self.bio, touch=False).hits, 0)

    def test_hook_is_not_blocked_by_a_writer(self):
        import sqlite3, time
        blocker = sqlite3.connect(self.path)
        blocker.execute("BEGIN IMMEDIATE")                  # another process mid-save
        blocker.execute("UPDATE nodes SET importance = importance")
        try:
            t = time.time()
            out = self.run_hook()
            self.assertLess(time.time() - t, 3.0)
            self.assertIn(b"Biology test", out.stdout)
        finally:
            blocker.rollback()
            blocker.close()

    def test_hook_upgrades_an_old_schema(self):
        import sqlite3
        from moonstem import db as _db
        old = Path(self.tmp.name) / "old.db"                # a genuine schema-v4 file
        raw = sqlite3.connect(old)
        raw.executescript(f"BEGIN; {_db.SCHEMA_V1} PRAGMA user_version = 1; COMMIT;")
        for ver in (2, 3, 4):
            raw.executescript(f"BEGIN; {_db.MIGRATIONS[ver]} PRAGMA user_version = {ver}; COMMIT;")
        raw.execute("INSERT INTO universes VALUES ('real', 'real', '', 0)")
        raw.execute("INSERT INTO nodes(id, universe, title, body, created, updated, accessed) "
                    "VALUES ('b1', 'real', 'Biology test', 'Unit test Friday on cellular respiration', 0, 0, 0)")
        raw.commit(); raw.close()
        self.path = old
        self.assertIn(b"Biology test", self.run_hook().stdout)
        with Vault(old) as v:
            self.assertEqual(v.db.execute("PRAGMA user_version").fetchone()[0], _db.SCHEMA_VERSION)

    def test_undo_is_scoped_to_the_session(self):
        a, b = Vault(self.path), Vault(self.path)           # two Claude sessions
        try:
            a.remember("Note from A", "alpha", space="school")
            b.remember("Note from B", "bravo", space="habits")   # auto-links to A's note: a side effect
            a.undo(session_only=True)                       # A undoes ITS note, not B's newer one
            titles = {r[0] for r in a.db.execute("SELECT title FROM nodes")}
            self.assertNotIn("Note from A", titles)
            self.assertIn("Note from B", titles)
            with self.assertRaises(MoonstemError):
                a.undo(session_only=True)                   # nothing of A's left
        finally:
            a.close(); b.close()

    def test_undo_refuses_to_clobber_another_sessions_edit(self):
        a, b = Vault(self.path), Vault(self.path)
        try:
            a.update(self.bio, body="Moved to Monday")
            b.update(self.bio, body="Moved to Monday, room 214")   # B edits the same note afterwards
            with self.assertRaises(MoonstemError) as ctx:
                a.undo(session_only=True)
            self.assertIn("another session", str(ctx.exception))
            self.assertEqual(a.get(self.bio, touch=False).body, "Moved to Monday, room 214")
        finally:
            a.close(); b.close()

    def test_context_shows_dates(self):
        import re
        with Vault(self.path) as v:
            self.assertRegex(v.context("biology test"), r"\[id:\w+, school, \d{4}-\d{2}-\d{2}\]")


if __name__ == "__main__":
    unittest.main()
