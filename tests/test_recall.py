"""Phase 4 tests: recall pipeline, token budgets, "I don't know", learning from use.

Run with:  python -m unittest -v      (quality report:  python -m tests.eval)
"""
import os
import shutil
import tempfile
import time
import unittest

from moonstem import Vault
from moonstem import recall as R
from moonstem.text import est_tokens
from tests.eval import evaluate, unknown_rejected
from tests.eval_data import build

_TEMPLATE = None


def eval_vault(tmpdir: str) -> Vault:
    """Building + consolidating the eval memory takes a moment, so build once and copy the file."""
    global _TEMPLATE
    if _TEMPLATE is None:
        _TEMPLATE = os.path.join(tempfile.mkdtemp(), "template.db")
        with Vault(_TEMPLATE) as v:
            build(v)
            v.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    path = os.path.join(tmpdir, "eval.db")
    shutil.copy(_TEMPLATE, path)
    return Vault(path)


class RecallQualityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = eval_vault(self.tmp.name)

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def test_pipeline_finds_every_answer_in_top_5(self):
        r = evaluate(self.v, "pipeline")
        self.assertEqual(r["recall@5"], 1.0, r["misses"])
        self.assertGreaterEqual(r["recall@1"], 0.8)

    def test_pipeline_beats_keyword_search(self):
        pipe, kw = evaluate(self.v, "pipeline"), evaluate(self.v, "keyword")
        self.assertGreater(pipe["recall@5"], kw["recall@5"])
        self.assertGreaterEqual(pipe["mrr"], kw["mrr"])

    def test_multi_hop_question(self):
        # essay → Dune → Paul: the answer shares almost no words with the question
        hits = self.v.recall("who is the main character of the book my english essay is about", k=5)
        paul = [h for h in hits if h.node.title == "Paul Atreides"]
        self.assertTrue(paul)
        self.assertTrue(any(w.startswith("via ") for w in paul[0].why))

    def test_unknown_questions(self):
        self.assertEqual(self.v.recall("quantum entanglement experiment results"), [])
        self.assertGreaterEqual(unknown_rejected(self.v), 2 / 3)
        ctx = self.v.context("quantum entanglement experiment results")
        self.assertIn("No memories about this", ctx)
        self.assertIn("remember", ctx)          # tells the AI what to do next

    def test_weak_matches_are_labelled(self):
        self.assertIn("Only loose matches", self.v.context("write a haiku about snow"))
        self.assertNotIn("Only loose matches", self.v.context("what's on my biology test"))

    def test_meaning_search_rejects_word_only_coincidences(self):
        # "name" matches "The Name of the Wind" by word, but the meaning is unrelated
        from moonstem import semantic
        if not semantic.installed():
            self.skipTest("meaning model not installed")
        self.assertEqual(self.v.recall("what is my dog's name"), [])

    def test_wall_keeps_fiction_out_of_real_life(self):
        for h in self.v.recall("who is the main character of my novel", k=10):
            self.assertEqual(h.node.universe, "real")
        self.assertEqual(self.v.recall("who is the main character of my novel", universe="varn")[0].node.title, "Mira")

    def test_space_filter(self):
        hits = self.v.recall("essay", space="school")
        self.assertTrue(hits)
        self.assertTrue(all(h.node.space == "school" for h in hits))

    def test_routes_to_clusters(self):
        result = self.v.recaller.run("mitochondria cellular respiration glucose", "real")
        self.assertTrue(result["route"])
        self.assertIn("biology", result["route"][0])


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = eval_vault(self.tmp.name)

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def test_never_exceeds_budget(self):
        for budget in (60, 150, 300, 800, 1500):
            for q in ("what's on my biology test", "what do I do on weekends", "dune"):
                self.assertLessEqual(est_tokens(self.v.context(q, budget=budget)), budget, (q, budget))

    def test_degrades_full_then_summary_then_title(self):
        big = self.v.context("biology test", budget=1500)
        small = self.v.context("biology test", budget=60)
        self.assertIn("Covers [[Cellular respiration]]", big)
        self.assertIn("Biology test", small)
        self.assertLess(len(small), len(big))

    def test_no_filler(self):
        ctx = self.v.context("what's on my biology test", budget=1500)
        self.assertLess(est_tokens(ctx), 700)          # unused budget stays unused
        self.assertNotIn("Personal website", ctx)

    def test_pointers_when_budget_is_tight(self):
        # notes that don't fit in full still appear as "- Title [id:...]" (or a More list) to open later
        ctx = self.v.context("what's on my biology test", budget=120)
        self.assertRegex(ctx, r"(- .+ \[id:\w+\]|More \(open with get\))")


class LearningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = eval_vault(self.tmp.name)

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def assoc(self):
        return self.v.db.execute("SELECT a, b, strength, uses FROM associations").fetchall()

    def test_opening_notes_from_one_recall_ties_them(self):
        hits = self.v.recall("biology test")
        a, b = hits[0].node.id, hits[1].node.id
        self.v.get(a)
        self.assertEqual(self.assoc(), [])            # one note alone: nothing to tie
        self.v.get(b)
        rows = self.assoc()
        self.assertEqual(len(rows), 1)
        self.assertEqual({rows[0][0], rows[0][1]}, {a, b})
        self.assertAlmostEqual(rows[0][2], R.ASSOC_STEP)

    def test_notes_not_from_the_recall_are_not_tied(self):
        self.v.recall("biology test")
        other = self.v.recall("guitar")[0].node.id    # a newer recall replaces the old one
        self.v.get(other)
        self.v.get(self.v.search("mitochondria")[0].node.id)
        self.assertEqual(self.assoc(), [])

    def test_ties_are_capped_and_fade(self):
        ids = [h.node.id for h in self.v.recall("biology test")[:2]]
        for _ in range(20):
            self.v.reinforce(ids)
        self.assertAlmostEqual(self.assoc()[0][2], R.ASSOC_MAX)
        half = R._faded(1.0, time.time() - R.ASSOC_HALF_LIFE_DAYS * 86400, time.time())
        self.assertAlmostEqual(half, 0.5, places=3)

    def test_learned_ties_carry_activation(self):
        quiet = self.v.search("bakery")[0].node.id       # unrelated to guitar
        guitar = self.v.search("chords")[0].node.id
        old_cutoff, R.TAIL_CUTOFF = R.TAIL_CUTOFF, 0.0    # look at raw activation, without the filler filter
        try:
            before = {h.node.id: h.score for h in self.v.recall("what chords do I know", k=50)}
            for _ in range(6):
                self.v.reinforce([guitar, quiet])
            after = {h.node.id: h for h in self.v.recall("what chords do I know", k=50)}
        finally:
            R.TAIL_CUTOFF = old_cutoff
        self.assertGreater(after[quiet].score, before.get(quiet, 0))
        self.assertTrue(any(w.startswith("via ") for w in after[quiet].why))

    def test_learned_ties_alone_dont_push_in_unrelated_notes(self):
        quiet = self.v.search("bakery")[0].node.id
        guitar = self.v.search("chords")[0].node.id
        for _ in range(6):
            self.v.reinforce([guitar, quiet])
        self.assertNotIn(quiet, [h.node.id for h in self.v.recall("what chords do I know")])


class SpeedTest(unittest.TestCase):
    def test_recall_is_fast(self):
        with tempfile.TemporaryDirectory() as d:
            v = eval_vault(d)
            t = time.time()
            for _ in range(20):
                v.recall("what's on my biology test")
            self.assertLess((time.time() - t) / 20, 0.05)
            v.close()




class TinyMemoryTest(unittest.TestCase):
    """Regression: with 1 note, absent question words outweighed matching ones (found in first real use)."""

    def test_recall_works_with_one_note(self):
        with tempfile.TemporaryDirectory() as d, Vault(os.path.join(d, "t.db")) as v:
            v.remember("Moonstem", "My AI memory network project, built in Python and SQLite. #coding",
                       space="projects", importance=0.8)
            self.assertEqual([h.node.title for h in v.recall("what is my memory project called and why")], ["Moonstem"])
            self.assertEqual(v.recall("what is quantum entanglement"), [])


if __name__ == "__main__":
    unittest.main()
