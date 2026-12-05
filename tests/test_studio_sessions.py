"""Phase 12 tests: the Studio's session views (a note's trail, the sessions lane, one session).

Always a temp database, never ~/.moonstem.  Run with:  python -m unittest tests.test_studio_sessions -v
"""
import json
import tempfile
import time
import unittest
from pathlib import Path

from moonstem import Vault
from moonstem import sessions as S
from moonstem.studio.api import TRAIL_CAP, StudioApi

T0 = 1_700_000_000       # a fixed starting second, so ordering never depends on the clock


class StudioSessionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "m.db"
        with Vault(self.db) as v:
            v.create_universe("varn", description="fantasy world")
            self.car = v.remember("Car", "Honda Civic.", space="habits").id
            self.gym = v.remember("Gym", "I lift on Tuesdays.", space="habits").id
            self.king = v.remember("King Aldric", "Rules Varn.", universe="varn", kind="character").id
            # the saves above made a process session of their own: start from a clean slate
            v.db.execute("DELETE FROM session_events")
            v.db.execute("DELETE FROM sessions")
            self.old = S.ensure(v.db, "abc-old", project="Moonstem", title="Fix the hook", started=T0, ended=T0 + 100)
            self.new = S.ensure(v.db, "abc-new", project="Moonstem", title="", started=T0 + 5000, ended=T0 + 5200)
            self.proc = S.ensure(v.db, "p:deadbeef0123", project="", title="", started=T0 + 9000, ended=T0 + 9100)
            self.world = S.ensure(v.db, "abc-world", project="Story", title="Worldbuilding",
                                  started=T0 + 20000, ended=T0 + 20100)
            S.add_events(v.db, self.old, [(self.car, S.CREATED), (self.gym, S.CREATED)], T0 + 10)
            for i in range(3):
                S.add_events(v.db, self.new, [(self.car, S.EDITED)], T0 + 5100 + i)
            S.add_events(v.db, self.new, [(self.car, S.CREATED)], T0 + 5099)        # (oddly) also created: fine
            for i in range(5):
                S.add_events(v.db, self.new, [(self.car, S.RECALLED)], T0 + 5150 + i)
            S.add_events(v.db, self.proc, [(self.car, S.OPENED)], T0 + 9050)
            S.add_events(v.db, self.world, [(self.king, S.CREATED), (self.car, S.OPENED)], T0 + 20050)
            v.db.commit()
        self.api = StudioApi(self.db)

    def tearDown(self):
        self.api.close()
        self.tmp.cleanup()

    # ------------------------------------------------------------------ the note's trail
    def test_trail_is_newest_first_with_counts(self):
        trail = self.api.note(self.car)["sessions"]
        self.assertEqual([s["sid"] for s in trail], ["abc-world", "p:deadbeef0123", "abc-new", "abc-old"])
        by = {s["sid"]: s for s in trail}
        self.assertEqual(by["abc-new"]["kinds"], {"created": 1, "edited": 3, "opened": 0, "recalled": 5})
        self.assertEqual(by["abc-old"]["kinds"], {"created": 1, "edited": 0, "opened": 0, "recalled": 0})
        self.assertEqual((by["abc-new"]["first"], by["abc-new"]["last"]), (T0 + 5099, T0 + 5154))
        self.assertEqual((by["abc-old"]["project"], by["abc-old"]["started"], by["abc-old"]["ended"]),
                         ("Moonstem", T0, T0 + 100))
        self.assertFalse(by["abc-old"]["inferred"])
        json.dumps(trail)

    def test_labels_hide_process_ids(self):
        by = {s["sid"]: s for s in self.api.note(self.car)["sessions"]}
        self.assertEqual(by["abc-old"]["title"], "Fix the hook")
        self.assertTrue(by["abc-new"]["title"].startswith("Moonstem · "))     # no title: project + date
        self.assertTrue(by["p:deadbeef0123"]["title"].startswith("Session · "))
        for s in by.values():
            self.assertNotIn("p:", s["title"])
            self.assertNotIn("deadbeef", s["title"])

    def test_note_without_sessions_has_an_empty_trail(self):
        with Vault(self.db) as v:
            n = v.remember("Lonely", "No trail yet", space="hobbies")
            v.db.execute("DELETE FROM session_events")
            v.db.commit()
        self.assertEqual(self.api.note(n.id)["sessions"], [])

    def test_trail_is_capped(self):
        with Vault(self.db) as v:
            for i in range(TRAIL_CAP + 12):
                sid = S.ensure(v.db, f"many-{i:03d}", project="Bulk", started=T0 + 100000 + i, ended=T0 + 100000 + i)
                S.add_events(v.db, sid, [(self.gym, S.EDITED)], T0 + 100000 + i)
            v.db.commit()
        trail = self.api.note(self.gym)["sessions"]
        self.assertEqual(len(trail), TRAIL_CAP)
        self.assertEqual(trail[0]["sid"], f"many-{TRAIL_CAP + 11:03d}")       # newest kept, oldest dropped
        self.assertNotIn("abc-old", [s["sid"] for s in trail])

    # ------------------------------------------------------------------ the lane
    def test_lane_filters_by_universe_and_counts_notes(self):
        real = self.api.sessions("real")
        self.assertEqual([s["sid"] for s in real], ["abc-world", "p:deadbeef0123", "abc-new", "abc-old"])
        self.assertEqual({s["sid"]: s["notes"] for s in real},
                         {"abc-world": 1, "p:deadbeef0123": 1, "abc-new": 1, "abc-old": 2})   # Aldric is not real
        varn = self.api.sessions("varn")
        self.assertEqual([(s["sid"], s["notes"]) for s in varn], [("abc-world", 1)])
        self.assertEqual(varn[0]["title"], "Worldbuilding")
        self.assertEqual(self.api.sessions("nowhere"), [])

    def test_lane_limit_and_hidden_ids(self):
        self.assertEqual(len(self.api.sessions("real", limit=2)), 2)
        for s in self.api.sessions("real"):
            self.assertNotIn("p:", s["title"])

    # ------------------------------------------------------------------ one session
    def test_session_lists_only_this_universes_notes(self):
        d = self.api.session("abc-world", "real")
        self.assertEqual([(n["id"], n["title"]) for n in d["notes"]], [(self.car, "Car")])
        self.assertEqual(d["notes"][0]["kinds"], {"created": 0, "edited": 0, "opened": 1, "recalled": 0})
        d = self.api.session("abc-world", "varn")
        self.assertEqual([(n["id"], n["title"]) for n in d["notes"]], [(self.king, "King Aldric")])
        self.assertEqual((d["title"], d["project"], d["started"], d["ended"]),
                         ("Worldbuilding", "Story", T0 + 20000, T0 + 20100))

    def test_session_has_summary_and_related(self):
        with Vault(self.db) as v:
            v.db.execute("UPDATE sessions SET summary = 'Fixed the hook. Saved Car.' WHERE sid = 'abc-old'")
            v.db.commit()
        d = self.api.session("abc-old", "real")
        self.assertEqual(d["summary"], "Fixed the hook. Saved Car.")
        self.assertEqual({n["title"] for n in d["notes"]}, {"Car", "Gym"})
        rel = {r["sid"]: r for r in d["related"]}
        self.assertIn("abc-new", rel)                                          # shares Car, same project
        self.assertEqual(rel["abc-new"]["shared"], 1)
        self.assertTrue(rel["abc-new"]["title"].startswith("Moonstem · "))
        self.assertNotIn("abc-old", rel)
        self.assertTrue(all("p:" not in r["title"] for r in d["related"]))

    def test_exact_sid_wins_over_a_longer_sid_sharing_its_prefix(self):
        with Vault(self.db) as v:
            S.ensure(v.db, "abc-new2", project="Other", title="Longer id", started=T0 + 30000, ended=T0 + 30001)
            v.db.commit()
        d = self.api.session("abc-new", "real")
        self.assertNotIn("error", d)
        self.assertEqual(d["sid"], "abc-new")

    def test_unknown_session_is_a_clean_error(self):
        self.assertEqual(self.api.session("nope", "real"), {"error": "no such session"})
        self.assertEqual(self.api.session("", "real"), {"error": "no such session"})
        self.assertEqual(self.api.session("%", "real"), {"error": "no such session"})

    def test_session_notes_are_capped(self):
        import moonstem.studio.api as api_mod
        with Vault(self.db) as v:
            sid = S.ensure(v.db, "big", project="Bulk", started=T0 + 200000, ended=T0 + 200000)
            for i in range(7):
                n = v.remember(f"Bulk note {i}", f"unique body {i}", space="hobbies")
                S.add_events(v.db, sid, [(n.id, S.CREATED)], T0 + 200000 + i)
            v.db.commit()
        old, api_mod.SESSION_NOTES_CAP = api_mod.SESSION_NOTES_CAP, 5
        try:
            d = self.api.session("big", "real")
        finally:
            api_mod.SESSION_NOTES_CAP = old
        self.assertEqual([n["title"] for n in d["notes"]], [f"Bulk note {i}" for i in range(5)])

    def test_works_when_the_session_tables_are_missing(self):
        with Vault(self.db) as v:
            v.db.execute("DROP TABLE session_events")
            v.db.execute("DROP TABLE sessions")
            v.db.commit()
        self.api.close()
        api = StudioApi(self.db)
        try:
            self.assertEqual(api.sessions("real"), [])
            self.assertEqual(api.session("abc-old", "real"), {"error": "no such session"})
            self.assertEqual(api.note(self.car)["sessions"], [])
        finally:
            api.close()


if __name__ == "__main__":
    unittest.main()
