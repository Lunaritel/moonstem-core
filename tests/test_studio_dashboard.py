"""Phase 13c tests: the Studio Home dashboard (counts per week, the universe wall, an empty memory).

Always a temp database, never ~/.moonstem.  Run with:  python -m unittest tests.test_studio_dashboard -v
"""
import tempfile
import time
import unittest
from pathlib import Path

from moonstem import Vault
from moonstem import sessions as S
from moonstem.studio.api import WEEKS, StudioApi

DAY = 86400


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "m.db"
        now = time.time()
        with Vault(self.db) as v:
            v.create_universe("varn", description="fantasy world")
            self.a = v.remember("Car", "Honda Civic.", space="habits").id
            self.b = v.remember("Gym", "I lift on Tuesdays.", space="habits").id
            self.c = v.remember("Old note", "From long ago.", space="school").id
            self.k = v.remember("King Aldric", "Rules Varn.", universe="varn", kind="character").id
            v.remember("Link to [[Nobody yet]]", "makes a placeholder", space="habits")
            # start from a clean slate: the saves above logged history and a process session of their own
            v.db.execute("DELETE FROM session_events")
            v.db.execute("DELETE FROM sessions")
            v.db.execute("DELETE FROM history")
            # when each note was born: this week, 2 weeks ago, and before the 8-week window
            for nid, days in ((self.a, 1), (self.b, 15), (self.c, 70), (self.k, 1)):
                v.db.execute("UPDATE nodes SET created = ? WHERE id = ?", (now - days * DAY, nid))
            # edits: 2 this week, 1 three weeks ago, 1 in the fiction world, 1 too old
            for nid, days in ((self.a, 0.5), (self.b, 2), (self.a, 22), (self.k, 1), (self.c, 80)):
                v.db.execute("INSERT INTO history(at, op, node_id, data) VALUES (?, 'update', ?, '{}')",
                             (now - days * DAY, nid))
            v.db.execute("INSERT INTO history(at, op, node_id, data) VALUES (?, 'link', ?, '{}')", (now, self.a))
            # sessions: two this week (one only touched the fiction world), one last week
            s1 = S.ensure(v.db, "s-now", project="Moonstem", started=int(now - DAY), ended=int(now - DAY + 60))
            s2 = S.ensure(v.db, "s-last", project="Moonstem", started=int(now - 9 * DAY), ended=int(now - 9 * DAY + 60))
            s3 = S.ensure(v.db, "s-world", project="Story", started=int(now - 2 * DAY), ended=int(now - 2 * DAY + 60))
            S.add_events(v.db, s1, [(self.a, S.EDITED)], int(now - DAY))
            S.add_events(v.db, s2, [(self.b, S.CREATED)], int(now - 9 * DAY))
            S.add_events(v.db, s3, [(self.k, S.CREATED)], int(now - 2 * DAY))
            for _ in range(4):                                   # 4 recalls this week (one row, n = 4)
                S.add_events(v.db, s1, [(self.a, S.RECALLED)], int(now - DAY))
            S.add_events(v.db, s3, [(self.k, S.RECALLED)], int(now - DAY))   # fiction: not counted in real
            v.db.commit()
        self.api = StudioApi(self.db)

    def tearDown(self):
        self.api.close()
        self.tmp.cleanup()

    def test_weekly_series_are_bucketed_oldest_first(self):
        d = self.api.dashboard("real")
        self.assertEqual(d["weeks"], WEEKS)
        for key in ("notes", "edits", "sessions", "recalls"):
            self.assertEqual(len(d[key]["series"]), WEEKS, key)
        notes = d["notes"]["series"]
        self.assertEqual(notes[-1], 2)          # Car and the [[link]] note, this week
        self.assertEqual(notes[-3], 1)          # Gym, 15 days ago = two weeks back
        self.assertEqual(sum(notes), 3)         # the 70-day-old note is outside the window
        edits = d["edits"]["series"]
        self.assertEqual((edits[-1], edits[-4], sum(edits)), (2, 1, 3))   # 'link' rows are not edits
        sess = d["sessions"]["series"]
        self.assertEqual((sess[-1], sess[-2], sum(sess)), (1, 1, 2))
        self.assertEqual(d["recalls"]["series"][-1], 4)

    def test_total_skips_placeholders_and_other_worlds(self):
        self.assertEqual(self.api.dashboard("real")["notes"]["total"], 4)   # 3 notes + the [[link]] note
        self.assertEqual(self.api.dashboard("varn")["notes"]["total"], 1)

    def test_universe_wall(self):
        d = self.api.dashboard("varn")
        self.assertEqual(sum(d["edits"]["series"]), 1)
        self.assertEqual(sum(d["sessions"]["series"]), 1)
        self.assertEqual(sum(d["recalls"]["series"]), 1)
        self.assertEqual([s["sid"] for s in d["recent"]], ["s-world"])

    def test_recent_sessions_newest_first(self):
        self.assertEqual([s["sid"] for s in self.api.dashboard("real")["recent"]], ["s-now", "s-last"])

    def test_clock_skew_from_another_computer_counts_as_this_week(self):
        # a note synced from a computer whose clock runs a few minutes ahead must not vanish
        with Vault(self.db) as v:
            v.db.execute("UPDATE nodes SET created = ? WHERE id = ?", (time.time() + 300, self.b))
            v.db.commit()
        self.api.close()                                   # reopen so the read sees the change
        self.assertEqual(self.api.dashboard("real")["notes"]["series"][-1], 3)

    def test_empty_memory_is_all_zeros(self):
        with tempfile.TemporaryDirectory() as tmp:
            api = StudioApi(Path(tmp) / "empty.db")
            try:
                d = api.dashboard("real")
            finally:
                api.close()
        self.assertEqual(d["notes"]["total"], 0)
        for key in ("notes", "edits", "sessions", "recalls"):
            self.assertEqual(d[key]["series"], [0] * WEEKS, key)
        self.assertEqual(d["recent"], [])


if __name__ == "__main__":
    unittest.main()
