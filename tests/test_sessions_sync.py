"""Phase 11c: sessions in backup, sync and the daily maintenance. Everything runs in temp folders.

Run with:  python -m unittest tests.test_sessions_sync -v
"""
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from moonstem import Vault, backup as B, daemon as D, db as _db, sessions as S, sync as Y
from tests.test_sync import Machine, git

DAY = 86400


def add(v, sid, notes, *, kind=S.CREATED, times=1, at=None, summary_node=None, title=""):
    """Record a session that touched these notes (times = how often, so n = times)."""
    with v.db:
        row = S.ensure(v.db, sid, title=title, started=at, ended=at)
        for _ in range(times):
            S.add_events(v.db, row, [(n, kind) for n in notes], at)
        if summary_node:
            v.db.execute("UPDATE sessions SET summary_node = ? WHERE id = ?", (summary_node, row))


def events(v):
    """Events of the sessions the tests made (not the automatic process sessions, 'p:...')."""
    return sorted(tuple(e) for e in B.export_sessions(v.db)[1] if not e[0].startswith("p:"))


def sessions(v):
    return {s["sid"]: s for s in B.export_sessions(v.db)[0] if not s["sid"].startswith("p:")}


class BackupSessionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.v = Vault(self.root / "a.db")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.v.close)
        self.a = self.v.remember("Alpha", "first note").id
        self.b = self.v.remember("Beta", "second note").id
        add(self.v, "s-one", [self.a, self.b], times=3, at=1_700_000_000, title="Planning", summary_node=self.b)

    def test_round_trip_keyed_by_sid(self):
        path = B.write(self.v, self.root / "b.json")
        target = self.root / "restored.db"
        B.restore(path, target)
        with Vault(target, seed=False) as r:
            s = sessions(r)["s-one"]
            self.assertEqual((s["title"], s["summary_node"], s["started"]), ("Planning", self.b, 1_700_000_000))
            mine = [e for e in events(r) if e[0] == "s-one"]
            self.assertEqual(mine, [e for e in events(self.v) if e[0] == "s-one"])
            self.assertTrue(any(e[3] == 3 for e in mine))          # the counter survived

    def test_file_is_compact_and_has_no_local_ids(self):
        text = B.write(self.v, self.root / "b.json").read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertNotIn("tpos", data["sessions"][0])
        self.assertNotIn("id", data["sessions"][0])
        row = json.dumps(data["session_events"][-1], separators=(",", ":"))
        self.assertIn("  " + row, text.splitlines())                # one event per line
        self.assertEqual(len(data["session_events"][0]), 6)

    def test_old_backup_without_sessions_still_restores(self):
        data = B.export(self.v)
        del data["sessions"], data["session_events"]
        path = self.root / "old.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        target = self.root / "old.db"
        self.assertEqual(B.restore(path, target)["notes"], 2)
        with Vault(target, seed=False) as r:
            self.assertEqual(events(r), [])
            self.assertEqual(sessions(r), {})

    def test_damaged_session_rows_are_skipped_and_wrong_type_refused(self):
        data = B.export(self.v)
        data["session_events"] += [["s-one", "nonexistent0", 0, 1, 1, 1], ["ghost", self.a, 0, 1, 1, 1], "junk", [1]]
        data["sessions"] += [{"title": "no sid"}, "junk"]
        path = self.root / "d.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        target = self.root / "d.db"
        B.restore(path, target)
        with Vault(target, seed=False) as r:
            self.assertEqual(list(sessions(r)), ["s-one"])
            self.assertEqual(len(events(r)), 2)
        data["sessions"] = {"x": 1}
        path.write_text(json.dumps(data), encoding="utf-8")
        from moonstem.vault import MoonstemError
        with self.assertRaises(MoonstemError):
            B.restore(path, self.root / "e.db")


class ImportRobustnessTest(unittest.TestCase):
    def test_database_errors_on_one_row_do_not_stop_the_rest(self):
        with tempfile.TemporaryDirectory() as d, Vault(Path(d) / "m.db") as v:
            n = v.remember("Car", "Honda.").id
            v.db.execute("CREATE TRIGGER nope BEFORE INSERT ON sessions WHEN NEW.sid = 'bad' "
                         "BEGIN SELECT RAISE(ABORT, 'no'); END")
            rows = [{"sid": "bad", "started": 1, "ended": 1}, {"sid": "good", "started": 1, "ended": 2}]
            got = B.import_sessions(v.db, rows, [["bad", n, 0, 1, 1, 1], ["good", n, 0, 1, 1, 1]])
            self.assertEqual(got, (1, 1))

    def test_clean_sessions_drops_bad_rows(self):
        big = 2 ** 70
        sessions, events = B.clean_sessions(
            [{"sid": "a", "started": 1, "ended": 2, "title": 5}, {"sid": "b", "started": "x", "ended": 2},
             {"sid": "c", "started": big, "ended": 1}, {"started": 1, "ended": 1}, 7],
            [["a", "n", 0, 1, 1, 1], ["a", "n", 9, 1, 1, 1], ["a", "n", 0, 0, 1, 1], ["a", "n", 0, big, 1, 1],
             ["a", None, 0, 1, 1, 1], ["zz", "n", 0, 1, 1, 1], ["a", "n"], "junk"])
        self.assertEqual([s["sid"] for s in sessions], ["a"])
        self.assertEqual(sessions[0]["title"], "")
        self.assertEqual(events, [["a", "n", 0, 1, 1, 1]])


class MergeHelperTest(unittest.TestCase):
    NOW = 2_000_000_000

    def row(self, sid, **kw):
        return {"sid": sid, "source": "", "project": "", "title": "", "started": 100, "ended": 200,
                "summary_node": None, "summary": None, "inferred": 1, **kw}

    def test_field_rules(self):
        l = self.row("x", title="", started=150, ended=300, inferred=1, summary_node="gone")
        r = self.row("x", title="Remote", summary="rs", started=120, ended=250, inferred=0, summary_node="n2")
        out, _ = S.merge_synced([l], [r], [], [], {"n2"}, self.NOW)
        o = out[0]
        self.assertEqual((o["title"], o["summary"], o["started"], o["ended"], o["inferred"], o["summary_node"]),
                         ("Remote", "rs", 120, 300, 0, "n2"))
        l2 = self.row("x", title="Local")
        out, _ = S.merge_synced([l2], [r], [], [], set(), self.NOW)
        self.assertEqual((out[0]["title"], out[0]["summary_node"]), ("Remote", None))   # both set: later 'ended' wins
        swapped, _ = S.merge_synced([r], [l2], [], [], set(), self.NOW)
        self.assertEqual(swapped[0]["title"], out[0]["title"])            # same answer on either computer
        base = self.row("x", title="Old")
        out, _ = S.merge_synced([self.row("x", title="Old")], [r], [], [], set(), 1000, base_sessions=[base])
        self.assertEqual(out[0]["title"], "Remote")                       # only the remote changed it
        out, _ = S.merge_synced([l2], [self.row("x", title="Old")], [], [], set(), 1000, base_sessions=[base])
        self.assertEqual(out[0]["title"], "Local")                        # only the local one did

    def test_base_removal_is_respected_and_no_base_unites(self):
        now = self.NOW
        s = self.row("p:x", ended=now)
        ev = ["p:x", "n1", 0, 1, 5, 5]
        out, evs = S.merge_synced([], [s], [], [ev], {"n1"}, now, base_sessions=[s], base_events=[ev])
        self.assertEqual((out, evs), ([], []))                 # removed here, untouched there: gone
        out, evs = S.merge_synced([], [s], [], [ev], {"n1"}, now)
        self.assertEqual((len(out), len(evs)), (1, 1))         # no base: union
        edited = [["p:x", "n1", 0, 2, 5, 9]]
        out, evs = S.merge_synced([s], [s], [], edited, {"n1"}, now, base_sessions=[s], base_events=[ev])
        self.assertEqual(len(evs), 1)                          # changed there meanwhile: kept

    def test_inferred_created_events_yield_to_real_ones(self):
        now = self.NOW
        real = self.row("r", ended=now, inferred=0)
        guess = self.row("h:1", ended=now, inferred=1)
        only = self.row("h:2", ended=now, inferred=1)
        keeps = self.row("h:3", ended=now, inferred=1, summary="a summary")
        evs = [["r", "n1", 0, 1, 1, 1], ["h:1", "n1", 0, 1, 1, 1], ["h:1", "n1", 1, 1, 1, 1],
               ["h:2", "n2", 0, 1, 1, 1], ["h:3", "n1", 0, 1, 1, 1]]
        out, ev = S.merge_synced([real, guess, only, keeps], [], evs, [], {"n1", "n2"}, now)
        self.assertEqual(sorted(e[:3] for e in ev), [["h:1", "n1", 1], ["h:2", "n2", 0], ["r", "n1", 0]])
        self.assertEqual([x["sid"] for x in out], ["h:1", "h:2", "h:3", "r"])
        lone = [self.row("h:9", ended=now, inferred=1)]
        out, ev = S.merge_synced([real] + lone, [], [evs[0], ["h:9", "n1", 0, 1, 1, 1]], [], {"n1"}, now)
        self.assertEqual([x["sid"] for x in out], ["r"])                  # emptied by the rule: dropped

    def test_event_rules_and_pruning(self):
        now = self.NOW
        s = [self.row("a", ended=now), self.row("empty", ended=now - 40 * DAY, started=now - 41 * DAY),
             self.row("fresh", ended=now), self.row("old-sum", ended=now - 40 * DAY, summary="kept")]
        le = [["a", "n1", 1, 2, 50, 60], ["a", "n1", 3, 1, now - 100 * DAY, now - 100 * DAY], ["a", "dead", 0, 1, 1, 1]]
        re_ = [["a", "n1", 1, 5, 40, 55], ["a", "n1", 3, 1, now - DAY, now - DAY]]
        out, ev = S.merge_synced(s, [], le, re_, {"n1"}, now)
        self.assertIn(["a", "n1", 1, 5, 40, 60], ev)
        self.assertIn(["a", "n1", 3, 1, now - 100 * DAY, now - DAY], ev)
        self.assertEqual(len(ev), 2)                                   # dead node and the old recall are gone
        self.assertEqual([x["sid"] for x in out], ["a", "fresh", "old-sum"])   # old and empty: dropped; fresh: kept


class SyncSessionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        keys = ("MOONSTEM_BACKUP_DIR", "MOONSTEM_SYNC_DIR", "MOONSTEM_DB")
        self._saved = {k: os.environ.get(k) for k in keys}
        os.environ["MOONSTEM_BACKUP_DIR"] = str(self.root / "backups")
        self.remote = self.root / "remote.git"
        git("init", "--bare", "-b", Y.BRANCH, str(self.remote))
        self.a = Machine(self.root, "a", str(self.remote))
        self.b = Machine(self.root, "b", str(self.remote))

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_sessions_recorded_on_both_sides_meet(self):
        with self.a.vault() as v:
            n = v.remember("Car", "Honda.").id
            add(v, "sess-a", [n], at=int(time.time()) - 500, title="From A")
        self.a.sync()
        self.b.sync()
        with self.b.vault() as v:
            add(v, "sess-b", [n], kind=S.EDITED, at=int(time.time()) - 400)
        self.b.sync()
        self.a.sync()
        for m in (self.a, self.b):
            with m.vault() as v:
                self.assertTrue({"sess-a", "sess-b"} <= set(sessions(v)))
                self.assertEqual(sessions(v)["sess-a"]["title"], "From A")
                have = {(e[0], e[2]) for e in events(v)}
                self.assertTrue({("sess-a", S.CREATED), ("sess-b", S.EDITED)} <= have)

    def test_same_session_different_counts_takes_the_larger(self):
        now = int(time.time())
        with self.a.vault() as v:
            n = v.remember("Car", "Honda.").id
        self.a.sync()
        self.b.sync()
        with self.a.vault() as v:
            add(v, "shared", [n], kind=S.EDITED, times=2, at=now - 1000)
        with self.b.vault() as v:
            add(v, "shared", [n], kind=S.EDITED, times=5, at=now - 2000)
        self.b.sync()
        self.a.sync()
        self.b.sync()
        for m in (self.a, self.b):
            with m.vault() as v:
                row = [e for e in events(v) if e[0] == "shared" and e[2] == S.EDITED]
                self.assertEqual(row, [("shared", n, S.EDITED, 5, now - 2000, now - 1000)])
                self.assertEqual(sessions(v)["shared"]["started"], now - 2000)

    def test_note_deleted_on_one_side_takes_its_events_along(self):
        now = int(time.time())
        with self.a.vault() as v:
            gone = v.remember("Old", "bye.").id
            keep = v.remember("Keep", "stays.").id
            add(v, "s1", [gone, keep], at=now - 100)
        self.a.sync()
        self.b.sync()
        with self.a.vault() as v:
            v.forget(gone)
        self.a.sync()
        self.b.sync()
        for m in (self.a, self.b):
            with m.vault() as v:
                self.assertEqual([e[1] for e in events(v) if e[0] == "s1"], [keep])

    def test_summary_note_deleted_clears_summary_node(self):
        now = int(time.time())
        with self.a.vault() as v:
            sm = v.remember("Summary", "what happened").id
            keep = v.remember("Keep", "stays.").id
            add(v, "s1", [keep], at=now - 100, summary_node=sm)
        self.a.sync()
        self.b.sync()
        with self.a.vault() as v:
            v.forget(sm)
        self.a.sync()
        self.b.sync()
        with self.b.vault() as v:
            self.assertIsNone(sessions(v)["s1"]["summary_node"])

    def test_resync_is_idempotent_and_does_not_grow(self):
        now = int(time.time())
        with self.a.vault() as v:
            n = v.remember("Car", "Honda.").id
            add(v, "s-a", [n], times=2, at=now - 300)
        with self.b.vault() as v:
            m = v.remember("Gym", "Tuesday.").id
            add(v, "s-b", [m], at=now - 200)
        for m_ in (self.a, self.b, self.a, self.b):
            m_.sync()
        snap = []
        for m_ in (self.a, self.b):
            with m_.vault() as v:
                snap.append((events(v), {k: s for k, s in sessions(v).items() if not k.startswith("p:")}))
        self.assertEqual(snap[0], snap[1])

        def head(m_):
            return subprocess.run(["git", "rev-parse", "HEAD"], cwd=m_.home / "sync", capture_output=True,
                                  text=True).stdout
        before = head(self.a)
        r = self.a.sync()
        self.b.sync()
        self.assertFalse(r.get("pushed_now"))
        self.assertEqual(head(self.a), before)
        with self.a.vault() as v:
            self.assertEqual(events(v), snap[0][0])

    def test_old_recall_events_are_dropped(self):
        now = int(time.time())
        with self.a.vault() as v:
            n = v.remember("Car", "Honda.").id
            add(v, "s1", [n], at=now - 10)
            add(v, "s1", [n], kind=S.RECALLED, at=now - 100 * DAY)
        self.a.sync()
        self.b.sync()
        with self.b.vault() as v:
            self.assertEqual([e[2] for e in events(v) if e[0] == "s1"], [S.CREATED])

    def test_sessions_alone_do_not_trip_the_deletion_guards(self):
        now = int(time.time())
        with self.a.vault() as v:
            n = v.remember("Car", "Honda.").id
        self.a.sync()
        self.b.sync()
        with self.b.vault() as v:
            with v.db:
                v.db.execute("DELETE FROM sessions")
            add(v, "only-b", [n], at=now - 5)
        self.b.sync()                                    # must not raise
        self.a.sync()
        with self.a.vault() as v:
            self.assertIn("only-b", sessions(v))

    def head(self, m):
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=m.home / "sync", capture_output=True, text=True).stdout

    def test_different_titles_settle_and_stop_pushing(self):
        now = int(time.time())
        with self.a.vault() as v:
            n = v.remember("Car", "Honda.").id
            add(v, "t", [n], at=now - 500, title="A title")
        with self.b.vault() as v:
            add(v, "t", [n], at=now - 400, title="B title")          # same sid, born on both: no base yet
        for m in (self.a, self.b, self.a, self.b):
            m.sync()
        titles = []
        for m in (self.a, self.b):
            with m.vault() as v:
                titles.append(sessions(v)["t"]["title"])
        self.assertEqual(titles[0], titles[1])
        with self.a.vault() as v:                                    # now both retitle it differently
            with v.db:
                v.db.execute("UPDATE sessions SET title = 'edited on A' WHERE sid = 't'")
        with self.b.vault() as v:
            with v.db:
                v.db.execute("UPDATE sessions SET title = 'edited on B', ended = ended + 10 WHERE sid = 't'")
        for m in (self.a, self.b, self.a, self.b):
            m.sync()
        heads = (self.head(self.a), self.head(self.b))
        for m in (self.a, self.b, self.a, self.b):
            self.assertFalse(m.sync().get("pushed_now"))
        self.assertEqual((self.head(self.a), self.head(self.b)), heads)
        with self.a.vault() as va, self.b.vault() as vb:
            self.assertEqual(sessions(va)["t"]["title"], sessions(vb)["t"]["title"])

    def test_adopted_process_session_is_not_resurrected(self):
        now = int(time.time())
        with self.a.vault() as v:
            n = v.remember("Car", "Honda.").id
            add(v, "p:feedbeef", [n], at=now - 100)
        self.a.sync()
        self.b.sync()
        with self.b.vault() as v:
            self.assertIn("p:feedbeef", {s["sid"] for s in B.export_sessions(v.db)[0]})
        with self.a.vault() as v:
            with v.db:
                real = S.ensure(v.db, "real-one", started=now - 90, ended=now - 90)
                S.adopt(v.db, real, [n])
            self.assertNotIn("p:feedbeef", {s["sid"] for s in B.export_sessions(v.db)[0]})
        for m in (self.a, self.b, self.a, self.b):
            m.sync()
        for m in (self.a, self.b):
            with m.vault() as v:
                self.assertNotIn("p:feedbeef", {s["sid"] for s in B.export_sessions(v.db)[0]})
                self.assertIn("real-one", sessions(v))

    def test_malformed_remote_rows_are_skipped_not_fatal(self):
        now = int(time.time())
        with self.a.vault() as v:
            n = v.remember("Car", "Honda.").id
            add(v, "good", [n], at=now - 50)
        self.a.sync()
        path = self.a.home / "sync" / Y.FILE
        data = json.loads(path.read_text(encoding="utf-8"))
        data["sessions"] += [{"sid": "nostart"}, {"sid": 5, "started": 1, "ended": 1}, "junk",
                             {"sid": "big", "started": 2 ** 80, "ended": 1}]
        data["session_events"] += [["good", n, 0], ["good", n, "x", 1, 1, 1], ["ghost", n, 0, 1, 1, 1],
                                   ["good", n, 77, 1, 1, 1], 4]
        path.write_text(json.dumps(data), encoding="utf-8")
        git("commit", "-am", "junk", cwd=self.a.home / "sync")
        git("push", "-f", "origin", Y.BRANCH, cwd=self.a.home / "sync")
        self.b.sync()
        with self.b.vault() as v:
            self.assertEqual(set(sessions(v)), {"good"})

    def _push_version(self, version, drop_sessions=False):
        path = self.a.home / "sync" / Y.FILE
        data = json.loads(path.read_text(encoding="utf-8"))
        data["schema_version"] = version
        if drop_sessions:                       # what a copy written by an older Moonstem looks like
            data.pop("sessions", None)
            data.pop("session_events", None)
        path.write_text(json.dumps(data), encoding="utf-8")
        git("commit", "-am", f"v{version}", cwd=self.a.home / "sync")
        git("push", "-f", "origin", Y.BRANCH, cwd=self.a.home / "sync")

    def test_newer_or_unknown_remote_schema_refuses_cleanly(self):
        with self.a.vault() as v:
            v.remember("Car", "Honda.")
        self.a.sync()
        for version in (_db.SCHEMA_VERSION + 1, 99, None, "7", True):
            self._push_version(version)
            with self.assertRaises(Y.SyncError) as cm:
                self.b.sync()
            msg = str(cm.exception)
            self.assertIn(f"schema v{version}", msg)
            self.assertIn("this computer is the older one", msg)
            self.assertIn("Nothing was changed", msg)
        self.assertEqual(self.b.titles(), [])

    def test_older_remote_schema_is_upgraded_not_deadlocked(self):
        # After an upgrade, GitHub still holds the old version. The updated computer must merge it and
        # upload the new version; refusing would leave both computers waiting forever.
        with self.a.vault() as v:
            v.remember("Car", "Honda.")
        self.a.sync()
        self._push_version(_db.SCHEMA_VERSION - 1, drop_sessions=True)
        with self.b.vault() as v:
            v.remember("Bike", "Red.")
        self.b.sync()
        self.assertEqual(sorted(self.b.titles()), ["Bike", "Car"])
        up = json.loads((self.b.home / "sync" / Y.FILE).read_text(encoding="utf-8"))
        self.assertEqual(up["schema_version"], _db.SCHEMA_VERSION)
        self.a.sync()                                   # and the other side is happy with it again
        self.assertEqual(sorted(self.a.titles()), ["Bike", "Car"])


class DailyPruneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "m.db"
        self.v = Vault(self.path)                                     # a writer, for the test's own setup
        self.addCleanup(self.v.close)
        self.ro = Vault(self.path, readonly=True)                     # the daemon's connection
        self.addCleanup(self.ro.close)
        self.svc = mock.Mock(vault=self.ro, lock=threading.RLock())

    def test_prunes_old_recalls_and_empty_sessions_through_a_readonly_vault(self):
        now = int(time.time())
        n = self.v.remember("Car", "Honda.").id
        add(self.v, "s1", [n], kind=S.RECALLED, at=now - 100 * DAY)
        with self.v.db:
            S.ensure(self.v.db, "empty-old", started=now - 60 * DAY, ended=now - 60 * DAY)
            S.ensure(self.v.db, "empty-new", started=now, ended=now)
        self.assertTrue(D._daily_sessions(self.svc))
        self.assertEqual([e for e in events(self.v) if e[0] == "s1"], [])
        self.assertNotIn("empty-old", sessions(self.v))
        self.assertIn("empty-new", sessions(self.v))

    def test_failure_is_logged_not_raised(self):
        with mock.patch.object(S, "prune", side_effect=RuntimeError("boom")), \
                mock.patch.object(D, "_log_error") as log:
            self.assertFalse(D._daily_sessions(self.svc))
        log.assert_called_once()

    def test_never_migrates_a_file_of_another_schema(self):
        now = int(time.time())
        with self.v.db:
            S.ensure(self.v.db, "empty-old", started=now - 60 * DAY, ended=now - 60 * DAY)
        self.v.db.execute("PRAGMA user_version = 6")
        try:
            self.assertFalse(D._daily_sessions(self.svc))
            self.assertIn("empty-old", sessions(self.v))
            self.assertEqual(self.v.db.execute("PRAGMA user_version").fetchone()[0], 6)
        finally:
            self.v.db.execute("PRAGMA user_version = 7")


if __name__ == "__main__":
    unittest.main()
