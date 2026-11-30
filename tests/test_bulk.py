"""Bulk tools: many notes in or out in one call (memory_remember_many / memory_get_many / memory_list).

Run with:  python -m unittest -v
"""
import os
import tempfile
import time
import unittest
from pathlib import Path

from moonstem import Vault


class BulkVaultTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = Vault(Path(self.tmp.name) / "m.db")

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def test_many_notes_one_action_one_undo(self):
        items = [{"title": f"Fact {i}", "body": f"Something true about topic {i}.", "space": "habits"} for i in range(30)]
        t0 = time.time()
        res = self.v.remember_many(items, source="test")
        took = time.time() - t0
        self.assertEqual(sum("node" in r for r in res), 30)
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM nodes WHERE kind != 'stub'").fetchone()[0], 30)
        self.assertEqual(len({h["batch"] for h in self.v.history(limit=500)}), 1)    # one action...
        self.v.undo()                                                               # ...one undo
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM nodes WHERE kind != 'stub'").fetchone()[0], 0)
        self.assertLess(took, 30)

    def test_bad_items_are_skipped_not_fatal(self):
        res = self.v.remember_many([
            {"title": "Good one", "body": "fine"},
            {"title": "", "body": "no title"},
            {"title": "Wifi", "body": "password is hunter2-Xq9!vZ#77"},
            {"title": "Odd space", "space": "nonsense"},
            {"title": "Good two", "body": "also fine", "keywords": ["x"]},
        ])
        self.assertEqual(["node" in r for r in res], [True, False, False, False, True])
        self.assertIn("title", res[1]["error"])
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM nodes WHERE kind != 'stub'").fetchone()[0], 2)

    def test_notes_in_one_batch_link_to_each_other(self):
        res = self.v.remember_many([
            {"title": "Biology test", "body": "Biology test on cells and mitosis next Friday."},
            {"title": "Mitosis study plan", "body": "Study cells and mitosis for the biology test."},
        ])
        a, b = (r["node"].id for r in res)
        linked = {n["id"] for n in self.v.neighbors(a)}
        self.assertIn(b, linked)                    # the second note saw the first one

    def test_sections_resort_once_at_the_end(self):
        calls = []
        orig = self.v._maybe_consolidate
        self.v._maybe_consolidate = lambda u: (None if self.v._defer_consolidate else calls.append(u), orig(u))
        self.v.remember_many([{"title": f"N{i}", "body": f"note {i}"} for i in range(5)])
        self.assertEqual(calls, ["real"])


class BulkToolsTest(unittest.TestCase):
    """The MCP tools themselves, against a throwaway memory."""

    def setUp(self):
        try:
            from moonstem import mcp_server
        except ImportError:
            self.skipTest("mcp not installed")
        self.tmp = tempfile.TemporaryDirectory()
        self.m = mcp_server
        self.old = self.m._vault
        self.m._vault = Vault(Path(self.tmp.name) / "m.db")

    def tearDown(self):
        self.m._vault.close()
        self.m._vault = self.old
        self.tmp.cleanup()

    def test_remember_many_get_many_and_list(self):
        out = self.m.memory_remember_many([
            {"title": "Snowboarding", "body": "I snowboard most winter weekends.", "space": "hobbies"},
            {"title": "Lifeguard job", "body": "I work as a lifeguard in summer.", "space": "habits"},
            {"title": "Secret", "body": "api key sk-" + "a1B2" * 12},
        ])
        self.assertEqual(out["saved"], 2)
        self.assertEqual(out["skipped"][0]["title"], "Secret")
        ids = [line.split("[id:")[1].rstrip("]") for line in out["notes"]]
        got = self.m.memory_get_many(ids + ["nope"])
        self.assertEqual([g.get("title") for g in got[:2]], ["Snowboarding", "Lifeguard job"])
        self.assertIn("error", got[2])
        listed = self.m.memory_list(space="hobbies")
        self.assertEqual(listed["total"], 1)
        self.assertTrue(listed["notes"][0].startswith("Snowboarding [id:"))
        page = self.m.memory_list(limit=1)
        self.assertEqual((page["total"], len(page["notes"]), page["next_offset"]), (2, 1, 1))
        with self.assertRaises(Exception):
            self.m.memory_remember_many([{"title": f"n{i}"} for i in range(101)])

    def _ties(self):
        return self.m._vault.db.execute("SELECT COUNT(*) FROM associations").fetchone()[0]

    def test_notes_opened_together_learn_a_tie_but_bulk_opens_do_not(self):
        v = self.m._vault
        ids = [v.remember(f"Topic {i}", f"unique body {i}").id for i in range(8)]
        self.m.memory_get_many(ids[:1])                     # one note: nothing to tie
        self.assertEqual(self._ties(), 0)
        self.m.memory_get_many(ids[:2])                     # a small batch: used together
        self.assertEqual(self._ties(), 1)
        self.m.memory_get_many(ids)                         # eight at once is a bulk read, not a statement
        self.assertEqual(self._ties(), 1)

    def test_a_batch_after_a_recall_is_counted_once_and_duplicates_collapse(self):
        v = self.m._vault
        a = v.remember("Chords", "guitar chords I know").id
        b = v.remember("Strings", "guitar strings I like").id
        v.recall("guitar")                                   # a recall is open: get() alone would also tie
        self.m.memory_get_many([a, b, a])                    # duplicate id collapses, tie counted once
        row = v.db.execute("SELECT uses FROM associations").fetchone()
        self.assertEqual(row[0], 1)
        self.m.memory_get_many([a, a])                       # one distinct note: nothing to tie
        self.assertEqual(self._ties(), 1)


if __name__ == "__main__":
    unittest.main()
