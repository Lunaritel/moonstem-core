"""Studio top-bar actions: Sync now and Update. Sync/update functions are mocked: no network, no git."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from moonstem import Vault, sync, update
from moonstem.studio.api import StudioApi

SUMMARY = {"pulled": {"added": 2, "changed": 1, "removed": 0}, "pushed": {"added": 1, "changed": 0, "removed": 0}}


class ActionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "m.db"
        self._env = os.environ.get("MOONSTEM_DB")
        os.environ["MOONSTEM_DB"] = str(self.db)               # state files land next to the temp DB
        with Vault(self.db) as v:
            v.remember("Car", "Honda Civic.", space="habits")
        self.api = StudioApi(self.db)

    def tearDown(self):
        self.api.close()
        if self._env is None:
            os.environ.pop("MOONSTEM_DB", None)
        else:
            os.environ["MOONSTEM_DB"] = self._env
        self.tmp.cleanup()

    # ---- sync
    def test_sync_info_not_configured(self):
        self.assertFalse(self.api.sync_info()["configured"])

    def test_sync_not_configured_does_not_try(self):
        with mock.patch.object(sync, "run") as run:
            r = self.api.sync_now()
        self.assertEqual((r["ok"], r["message"]), (False, "Sync isn't set up on this computer"))
        run.assert_not_called()

    def test_sync_success_message_and_info(self):
        with mock.patch.object(sync, "configured", return_value=True), \
             mock.patch.object(sync, "state", return_value={"last_run": 123.0, "last_error": None}), \
             mock.patch.object(sync, "run", return_value=SUMMARY):
            self.assertEqual(self.api.sync_info(), {"configured": True, "last_sync": 123.0, "last_error": None})
            r = self.api.sync_now()
        self.assertEqual((r["ok"], r["message"], r["last_sync"]), (True, "Synced: 3 down, 1 up", 123.0))
        self.api.overview()                                    # the reader reopens fine afterwards

    def test_sync_error_becomes_message(self):
        with mock.patch.object(sync, "configured", return_value=True), \
             mock.patch.object(sync, "run", side_effect=sync.SyncError("GitHub kept changing")):
            r = self.api.sync_now()
        self.assertEqual((r["ok"], r["message"]), (False, "GitHub kept changing"))

    def test_sync_unexpected_exception_never_escapes(self):
        with mock.patch.object(sync, "configured", return_value=True), \
             mock.patch.object(sync, "run", side_effect=RuntimeError("boom")):
            r = self.api.sync_now()
        self.assertFalse(r["ok"])
        self.assertIn("boom", r["message"])

    def test_second_sync_while_running_is_refused(self):
        started, release = threading.Event(), threading.Event()

        def slow(vault, **kw):
            started.set()
            release.wait(5)
            return SUMMARY
        with mock.patch.object(sync, "configured", return_value=True), mock.patch.object(sync, "run", side_effect=slow):
            first = {}
            t = threading.Thread(target=lambda: first.update(self.api.sync_now()))
            t.start()
            self.assertTrue(started.wait(5))
            second = self.api.sync_now()
            self.api.overview()                                # the map stays usable during a sync
            release.set()
            t.join(5)
        self.assertEqual((second["ok"], second["message"]), (False, "Already syncing"))
        self.assertTrue(first["ok"])

    # ---- update
    def test_update_info_local_does_not_touch_network(self):
        with mock.patch.object(update, "run") as run:
            r = self.api.update_info()
        run.assert_not_called()
        self.assertIsNone(r["available"])

    def test_update_info_check(self):
        with mock.patch.object(update, "run", return_value={"status": "available", "behind": 2, "from": "a", "to": "b"}):
            self.assertTrue(self.api.update_info(check=True)["available"])
        with mock.patch.object(update, "run", return_value={"status": "skipped", "why": "on branch 'x', not 'main'"}):
            r = self.api.update_info(check=True)
        self.assertEqual((r["available"], r["reason"]), (False, "on branch 'x', not 'main'"))
        with mock.patch.object(update, "run", side_effect=update.UpdateError("couldn't reach GitHub")):
            r = self.api.update_info(check=True)                # offline: no raise, availability unknown
        self.assertIsNone(r["available"])
        self.assertIn("reach", r["reason"])

    def test_update_now_up_to_date(self):
        with mock.patch.object(update, "run", return_value={"status": "up-to-date", "version": "abc1234"}):
            r = self.api.update_now()
        self.assertEqual((r["ok"], r["updated"], r["restart_needed"]), (True, False, False))

    def test_update_now_updated_needs_restart(self):
        with mock.patch.object(update, "run", return_value={"status": "updated", "from": "a", "to": "b"}):
            r = self.api.update_now()
        self.assertEqual((r["ok"], r["updated"], r["restart_needed"]), (True, True, True))
        self.assertIn("Restart Studio", r["message"])
        self.assertTrue(self.api.update_info()["restart_needed"])

    def test_update_skipped_and_exceptions(self):
        with mock.patch.object(update, "run", return_value={"status": "skipped", "why": "uncommitted changes"}):
            r = self.api.update_now()
        self.assertFalse(r["ok"])
        self.assertIn("uncommitted", r["message"])
        with mock.patch.object(update, "run", side_effect=RuntimeError("git exploded")):
            r = self.api.update_now()
        self.assertEqual((r["ok"], r["updated"]), (False, False))

    def test_second_update_while_running_is_refused(self):
        started, release = threading.Event(), threading.Event()

        def slow(**kw):
            started.set()
            release.wait(5)
            return {"status": "up-to-date", "version": "x"}
        with mock.patch.object(update, "run", side_effect=slow):
            t = threading.Thread(target=self.api.update_now)
            t.start()
            self.assertTrue(started.wait(5))
            second = self.api.update_now()
            release.set()
            t.join(5)
        self.assertEqual((second["ok"], second["message"]), (False, "Already updating"))


if __name__ == "__main__":
    unittest.main()
