"""v0.1.1 (audit PR A, 2026-12-03): data-safety bugs found by the full audit. Each test failed before its fix.

Always temp files, never ~/.moonstem.  Run with:  python -m unittest tests.test_audit_a -v
"""
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from moonstem import Vault
from moonstem import db as _db
from moonstem import sync as S
from moonstem.guard import find_secret
from moonstem.sessions import TranscriptScan

from tests.test_sync import Machine, git


class TempDB(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "m.db"

    def tearDown(self):
        self.tmp.cleanup()


class RecallZeroWeightTest(TempDB):
    def test_zero_weight_link_does_not_crash_recall(self):
        with Vault(self.db) as v:
            a = v.remember("Volcano lava", "Lava flows from the volcano.", space="school").id
            b = v.remember("Basalt rock", "Cooled rock from eruptions.", space="school").id
            v.link(a, b, weight=0.0)
            text = v.context("volcano lava")             # raised KeyError before the fix
        self.assertIn("Volcano lava", text)


class UndoBatchRaceTest(TempDB):
    def test_two_programs_saving_at_once_get_different_undo_groups(self):
        Vault(self.db).close()
        v1, v2 = Vault(self.db), Vault(self.db)
        inside = threading.Event()

        def slow_save():
            with v1._op():                               # one action, held open for a moment
                v1.remember("From program one", "first", space="habits")
                inside.set()
                time.sleep(0.6)

        t = threading.Thread(target=slow_save)
        t.start()
        inside.wait(5)
        v2.remember("From program two", "second", space="habits")
        t.join()
        batches = {r[0]: r[1] for r in v2.db.execute(
            "SELECT n.title, h.batch FROM history h JOIN nodes n ON n.id = h.node_id WHERE h.op = 'create'")}
        self.assertNotEqual(batches["From program one"], batches["From program two"])
        v2.undo(session_only=True)                       # undoing program two must leave program one's note
        titles = {r[0] for r in v2.db.execute("SELECT title FROM nodes")}
        self.assertIn("From program one", titles)
        self.assertNotIn("From program two", titles)
        v1.close()
        v2.close()


class MigrationRaceTest(TempDB):
    def test_several_programs_upgrading_an_old_file_at_once(self):
        # Real processes (threads in one process don't race here): right after an update, the daemon, the
        # MCP server and the hook can all open the old file at once. Before the fix one of them crashed
        # with "duplicate column name: keywords" or "table sessions already exists".
        import subprocess
        import sys
        repo = str(Path(__file__).resolve().parents[1])
        real, failures = _db.SCHEMA_VERSION, []
        for round_ in range(4):                          # a race: give it several chances
            path = Path(self.tmp.name) / f"old{round_}.db"
            _db.SCHEMA_VERSION = 5                       # a v5 file, as an older Moonstem made it
            try:
                _db.connect(path).close()
            finally:
                _db.SCHEMA_VERSION = real
            go = time.time() + 1.5                       # every process starts at the same moment
            code = (f"import sys, time; sys.path.insert(0, {repo!r}); from moonstem import db; "
                    f"time.sleep(max(0, {go} - time.time())); db.connect({str(path)!r}).close()")
            procs = [subprocess.Popen([sys.executable, "-c", code], stderr=subprocess.PIPE) for _ in range(6)]
            for p in procs:
                err = p.communicate(timeout=60)[1].decode(errors="replace")
                if p.returncode:
                    failures.append(err.strip().splitlines()[-1])
            conn = _db.connect(path)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], real)
            conn.close()
        self.assertEqual(failures, [])


class GuardHolesTest(unittest.TestCase):
    def test_excused_first_password_does_not_hide_a_real_one(self):
        self.assertEqual(find_secret("My password is stored in Bitwarden. Bank pin: 4821"), "a password")

    def test_password_that_starts_with_an_excuse_word(self):
        self.assertEqual(find_secret("wifi password: Short!Cake99"), "a password")
        self.assertEqual(find_secret("password is hidden-valley-42"), "a password")

    def test_card_followed_by_more_digits(self):
        self.assertEqual(find_secret("card 4111111111111111 12/27"), "a payment card number")
        self.assertEqual(find_secret("card 4111 1111 1111 1111 12 27"), "a payment card number")

    def test_descriptions_are_still_allowed(self):
        for text in ("My password is stored in Bitwarden.", "the wifi password is short.",
                     "my pin was changed yesterday", "order 12345678 shipped 2026", "call 416 555 0199 tomorrow"):
            self.assertIsNone(find_secret(text), text)


class SessionTitleSecretTest(unittest.TestCase):
    def test_last_prompt_with_a_token_is_not_used_as_the_title(self):
        scan = TranscriptScan()
        token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
        scan.feed(json.dumps({"type": "last-prompt", "lastPrompt": f"use my token {token} to push"}).encode())
        self.assertEqual(scan.result()["title"], "")
        scan = TranscriptScan()
        scan.feed(json.dumps({"type": "last-prompt", "lastPrompt": "fix the hook"}).encode())
        self.assertEqual(scan.result()["title"], "fix the hook")


class McpLockTest(TempDB):
    def test_tool_calls_take_turns(self):
        from moonstem import mcp_server
        busy, overlaps = [0], []

        @mcp_server.friendly
        def tool():
            busy[0] += 1
            if busy[0] > 1:
                overlaps.append(True)
            time.sleep(0.02)
            busy[0] -= 1

        threads = [threading.Thread(target=tool) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(overlaps, [])

    def test_parallel_saves_through_the_tools(self):
        from moonstem import daemon, mcp_server
        saved = (os.environ.get("MOONSTEM_DB"), mcp_server._vault, daemon.start_in_background)
        os.environ["MOONSTEM_DB"] = str(self.db)
        mcp_server._vault = None
        daemon.start_in_background = lambda *a, **k: None
        errors = []

        def save(i):
            try:
                mcp_server.memory_remember(title=f"Parallel note {i}", body=f"number {i} of many", space="habits")
                mcp_server.memory_context(query=f"parallel note {i}")
            except Exception as e:
                errors.append(repr(e))

        try:
            threads = [threading.Thread(target=save, args=(i,)) for i in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            v = mcp_server._vault
            rows = v.db.execute("SELECT batch FROM history WHERE op = 'create'").fetchall()
            self.assertEqual(len(rows), len({r[0] for r in rows}))      # one undo group per save
        finally:
            if mcp_server._vault is not None:
                mcp_server._vault.close()
            mcp_server._vault, daemon.start_in_background = saved[1], saved[2]
            if saved[0] is None:
                os.environ.pop("MOONSTEM_DB", None)
            else:
                os.environ["MOONSTEM_DB"] = saved[0]


class DaemonWatchTest(unittest.TestCase):
    def test_one_bad_tick_does_not_kill_the_watcher(self):
        from moonstem import backup, daemon, sync, update
        calls = {"n": 0, "shutdown": 0}

        def flaky_stamp():
            calls["n"] += 1
            if calls["n"] == 1:
                raise FileNotFoundError("a file vanished mid-update")
            return "new code"

        class FakeVault:
            path = __file__                              # exists

        class FakeService:
            vault, stamp, last, lock = FakeVault(), "old code", time.time(), threading.Lock()

            def shutdown(self):
                calls["shutdown"] += 1

        saved = (daemon.CHECK_EVERY, daemon.code_stamp, daemon._daily_sessions, backup.daily,
                 sync.spawn_background, update.spawn_background, daemon._log_error)
        daemon.CHECK_EVERY = 0.01
        daemon.code_stamp = flaky_stamp
        daemon._daily_sessions = backup.daily = lambda *a, **k: None
        sync.spawn_background = update.spawn_background = lambda *a, **k: None   # never a real sync/update
        daemon._log_error = lambda: None
        try:
            t = threading.Thread(target=daemon._watch, args=(FakeService(),), daemon=True)
            t.start()
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual(calls["shutdown"], 1)       # it survived the error and noticed the new code
        finally:
            (daemon.CHECK_EVERY, daemon.code_stamp, daemon._daily_sessions, backup.daily,
             sync.spawn_background, update.spawn_background, daemon._log_error) = saved


class SyncAuditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._saved = {k: os.environ.get(k) for k in ("MOONSTEM_BACKUP_DIR", "MOONSTEM_SYNC_DIR", "MOONSTEM_DB")}
        os.environ["MOONSTEM_BACKUP_DIR"] = str(self.root / "backups")
        remote = self.root / "remote.git"
        git("init", "--bare", "-b", S.BRANCH, str(remote))
        self.a = Machine(self.root, "a", str(remote))
        self.b = Machine(self.root, "b", str(remote))

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_learned_ties_survive_two_syncs_in_a_row(self):
        with self.a.vault() as v:
            x = v.remember("Guitar practice", "Scales every evening.", space="hobbies").id
            y = v.remember("Music theory", "Circle of fifths.", space="hobbies").id
        self.a.sync()
        self.b.sync()
        with self.a.vault() as v:
            v.recaller.reinforce([x, y])                 # a learned tie: a "loose" change, not pushed at once
            v.db.commit()
        first = self.a.sync()
        self.assertFalse(first.get("pushed_now"))
        with self.b.vault() as v:                        # meanwhile a real change on the other computer
            v.remember("Piano lesson", "Saturdays at ten.", space="hobbies")
        self.b.sync()
        self.a.sync()                                    # applied the merge and removed the tie before the fix
        with self.a.vault() as v:
            self.assertEqual(v.db.execute("SELECT COUNT(*) FROM associations").fetchone()[0], 1)

    def test_renamed_section_name_does_not_linger_or_flip_back(self):
        base = {"named_clusters": [{"universe": "real", "level": 1, "name": "Zeta", "members": ["n1"]}]}
        local = {"named_clusters": [{"universe": "real", "level": 1, "name": "Alpha", "members": ["n1"]}]}
        names = self._merge_names(base, local, base)
        self.assertEqual(names, ["Alpha"])               # was ['Alpha', 'Zeta'] (and Zeta won on re-apply)
        self.assertEqual(self._merge_names(base, base, local), ["Alpha"])   # renamed on the other computer
        self.assertEqual(self._merge_names({}, base, local), ["Alpha", "Zeta"])   # no base: keep both

    @staticmethod
    def _merge_names(base, local, remote):
        node = {"id": "n1", "universe": "real", "space": None, "created": 1, "updated": 1, "version": 1}
        snap = lambda d: {"schema_version": _db.SCHEMA_VERSION, "universes": [], "spaces": [], "nodes": [node],
                          "edges": [], "associations": [], **d}
        merged = S.merge(snap(base) if base else None, snap(local), snap(remote))
        return [c["name"] for c in merged["named_clusters"]]


if __name__ == "__main__":
    unittest.main()
