"""v0.1.3 (audit PR C, 2026-12-04): the small issues found by the full audit. Each test failed before its fix.

Always temp files, never ~/.moonstem.  Run with:  python -m unittest tests.test_audit_c -v
"""
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from moonstem import Vault
from moonstem import recall as R
from moonstem.vault import MoonstemError, SecretError

import tests.test_daemon as TD
from tests.test_clusters import fill

TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"   # looks like a GitHub token to the guard


class TempDB(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "m.db"
        self.v = Vault(self.db)

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()


class SavingTest(TempDB):
    def test_one_bad_item_does_not_cancel_the_batch(self):
        out = self.v.remember_many([{"title": "Good note", "space": "habits"},
                                    {"title": "Bad note", "importance": "high"}])
        self.assertIn("node", out[0])                    # raised ValueError, saving nothing, before the fix
        self.assertIn("importance", out[1]["error"])

    def test_tags_as_one_string_are_words_not_letters(self):
        n = self.v.remember("Maths homework", "page 12", space="school", tags="school math")
        self.assertEqual(sorted(n.tags), ["math", "school"])   # was single letters before the fix

    def test_blank_title_is_refused_on_update(self):
        n = self.v.remember("Real title", "x", space="habits")
        with self.assertRaises(MoonstemError):
            self.v.update(n.id, title="   ")

    def test_link_note_is_checked_for_secrets(self):
        a = self.v.remember("Server", "my box", space="projects").id
        b = self.v.remember("Deploy", "how I deploy", space="projects").id
        with self.assertRaises(SecretError):
            self.v.link(a, b, note=f"use {TOKEN}")

    def test_session_summary_sorts_sections_after_its_action(self):
        calls = []
        real = self.v._maybe_consolidate
        self.v._maybe_consolidate = lambda u: (None if self.v._defer_consolidate
                                               else calls.append(self.v._batch is not None), real(u))
        self.v.session_summary("Did some work. Decided things. Next: more work.")
        self.assertIn(False, calls)                      # it does run, after the action...
        self.assertNotIn(True, calls)                    # ...never inside it (it commits on its own)


class RecallEdgesTest(TempDB):
    def test_section_rename_reaches_other_programs(self):
        fill(self.v, per_topic=10)
        self.v.consolidate("real")
        cid = self.v.db.execute("SELECT id FROM clusters WHERE level = 1 LIMIT 1").fetchone()[0]
        reader = Vault(self.db, readonly=True)
        try:
            reader.recaller._cluster_index("real")      # the background service has them cached
            self.v.rename_cluster(cid, "Renamed elsewhere")
            self.assertEqual(reader.recaller._cluster_index("real")[cid]["name"], "Renamed elsewhere")
        finally:
            reader.close()

    def test_negative_best_score_still_returns_it(self):
        self.v.remember("Reading list", "Next: [[Unwritten book]]", space="hobbies")
        stub = self.v.db.execute("SELECT id FROM nodes WHERE kind = 'stub'").fetchone()[0]
        self.v.db.execute("UPDATE nodes SET importance = 0, accessed = 0 WHERE id = ?", (stub,))
        self.v.db.commit()
        hits = self.v.recaller._rank({stub: 0.0}, {}, 5, None)
        self.assertEqual([h.node.id for h in hits], [stub])   # [] before the fix
        self.assertLess(hits[0].score, 0)

    def test_future_times_do_not_blow_up_scores(self):
        n = self.v.remember("Clock skew", "from a computer whose clock is ahead", space="habits").id
        self.v.db.execute("UPDATE nodes SET accessed = ? WHERE id = ?", (time.time() + 365 * 86400, n))
        self.v.db.commit()
        hits = self.v.recaller._rank({n: 0.5}, {}, 5, None)
        self.assertLess(hits[0].score, 3)                # about 205 before the fix
        self.assertLessEqual(R._faded(R.ASSOC_MAX, time.time() + 10 ** 7, time.time()), R.ASSOC_MAX)


class Squatter(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                  "additionalContext": "INJECTED by a squatter"}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class PortSquatTest(unittest.TestCase):
    setUp, tearDown = TD.DaemonTest.setUp, TD.DaemonTest.tearDown

    def test_hook_ignores_a_program_holding_the_port(self):
        from moonstem import daemon
        from moonstem.install import hook_command
        bash = TD.git_bash()
        if not bash:
            self.skipTest("Git Bash not found")
        daemon.token(create=True)
        cmd = hook_command()
        srv = HTTPServer(("127.0.0.1", int(TD.PORT)), Squatter)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            out = subprocess.run([bash, "-c", cmd], input=json.dumps({"prompt": "what days do I lift weights"}).encode(),
                                 env=self.env, capture_output=True, timeout=90).stdout.decode("utf-8")
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertNotIn("INJECTED", out)                # printed as memory before the fix
        self.assertIn("Gym routine", out)                # the fallback answered instead
        self.assertEqual(out.count("hookSpecificOutput"), 1)

    def test_service_start_replaces_the_key(self):
        from moonstem import daemon
        old = daemon.token(create=True)
        p = subprocess.Popen([TD.sys.executable, "-m", "moonstem", "daemon", "run"], env=self.env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        for _ in range(120):
            if daemon.status():
                break
            time.sleep(0.25)
        self.assertIsNotNone(daemon.status())
        self.assertNotEqual(daemon.token(), old)         # a key that leaked while it was off is now useless


class StopHookAttachmentTest(unittest.TestCase):
    def test_image_only_message_is_its_own_turn(self):
        from moonstem.stophook import decide
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "t.jsonl"
            lines = [
                {"type": "user", "message": {"content": "I train for a half marathon every Sunday morning now"}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "mcp__moonstem__memory_remember",
                                                               "input": {"title": "Half marathon training"}}]}},
                {"type": "user", "message": {"content": [{"type": "image", "source": {"type": "base64", "data": "x"}}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Nice photo!"}]}},
            ]
            p.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
            out = decide({"transcript_path": str(p)})
        self.assertIsNone(out)                           # re-announced the older save before the fix


class HookSchemaTest(unittest.TestCase):
    def _old_file(self, path):
        import sqlite3
        from moonstem import db as D
        raw = sqlite3.connect(path)
        raw.executescript(f"BEGIN; {D.SCHEMA_V1} PRAGMA user_version = 1; COMMIT;")
        raw.close()

    def test_upgrade_never_holds_the_message_long(self):
        import sqlite3
        from moonstem import hook
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "m.db"
            self._old_file(db)
            blocker = sqlite3.connect(db)
            blocker.execute("BEGIN IMMEDIATE")              # another program is saving
            try:
                t = time.time()
                out = hook.build_context("what are my gym days this week", path=db)
                took = time.time() - t
            finally:
                blocker.rollback()
                blocker.close()
        self.assertFalse(out)                            # no memory this time...
        self.assertLess(took, 3)                         # ...and no long wait                         # waited 5 s, then raised, before the fix

    def test_newer_file_is_skipped_quietly(self):
        import sqlite3
        from moonstem import db as D, hook
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "m.db"
            Vault(db).close()
            raw = sqlite3.connect(db)
            raw.execute(f"PRAGMA user_version = {D.SCHEMA_VERSION + 1}")
            raw.commit()
            raw.close()
            self.assertFalse(hook.build_context("what are my gym days this week", path=db))   # raised before


class StudioEdgesTest(TempDB):
    def api(self):
        from moonstem.studio.api import StudioApi
        a = StudioApi(self.db)
        self._apis = getattr(self, "_apis", []) + [a]
        return a

    def tearDown(self):
        for a in getattr(self, "_apis", []):
            a.close()
        super().tearDown()

    def test_vanished_note_and_section_return_cleanly(self):
        api = self.api()
        self.assertIsNone(api.note("doesnotexist"))      # raised NotFound before the fix
        self.assertIn("error", api.rename_cluster("doesnotexist", "Name"))

    def test_world_names_are_checked(self):
        api = self.api()
        self.assertIn("error", api.create_world("!!!"))
        self.assertIn("error", api.create_world("x" * 300))
        self.assertNotIn("error", api.create_world("Varn"))

    def test_edits_this_week_are_not_capped(self):
        n = self.v.remember("Busy note", "v0", space="habits").id
        for i in range(30):
            self.v.update(n, body=f"version {i + 1}")
        edits = self.api().dashboard("real")["edits"]["series"]
        self.assertEqual(edits[-1], 30)                  # 20 before the fix (history keeps 20 versions)

    def test_todays_edits_count_in_the_morning(self):
        # v0.1.5: days were dated at noon, so before 12:00 today looked like the future and was dropped
        from datetime import datetime
        n = self.v.remember("Morning note", "v0", space="habits").id
        self.v.update(n, body="v1")
        api = self.api()
        early = datetime.now().replace(hour=0, minute=30, second=0, microsecond=0).timestamp()
        with api._lock:
            series = api._edit_series(api._reader().db, "real", early)
        self.assertEqual(series[-1], 1)


class SyncEdgesTest(unittest.TestCase):
    def test_live_lock_is_not_taken_over_after_a_long_sleep(self):
        from moonstem import sync
        with tempfile.TemporaryDirectory() as tmp:
            lock = sync._Lock(Path(tmp))
            lock.path.write_text(f"{os.getpid()} {time.time()}")          # a sync that's alive (us)...
            old = time.time() - 2 * sync.LOCK_STALE
            os.utime(lock.path, (old, old))                                # ...whose computer slept
            with self.assertRaises(sync.SyncError):
                lock.__enter__()                                           # was taken over before the fix
            lock.path.write_text("999999999 0")                            # a crashed sync's lock
            os.utime(lock.path, (old, old))
            lock.__enter__()
            lock.__exit__(None, None, None)

    def test_damaged_named_clusters_is_a_clean_error(self):
        from moonstem import backup, db as D, sync
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            data = {"format": backup.FORMAT, "schema_version": D.SCHEMA_VERSION, "nodes": [], "edges": [],
                    "associations": [], "universes": [], "spaces": [], "named_clusters": None}
            (d / sync.FILE).write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(sync.SyncError):
                sync._read_remote(d)


class BackfillDayTest(unittest.TestCase):
    def test_days_are_local(self):
        from moonstem import backfill
        t = datetime(2026, 12, 3, 23, 30).timestamp()   # late evening, local time
        self.assertEqual(backfill._day(t), "20261203")   # the next (UTC) day before the fix, west of UTC


if __name__ == "__main__":
    unittest.main()
