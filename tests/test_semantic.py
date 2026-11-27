"""Phase 6 tests: keywords, meaning search, embedding upkeep. Run with:  python -m unittest -v"""
import os
import tempfile
import unittest

from moonstem import Vault, semantic
from moonstem.semantic import normalize, pre_tokenize

HAVE_MODEL = semantic.installed()


class TokenizerTest(unittest.TestCase):
    """The text-cleaning steps of the lean encoder (no model needed)."""

    def test_normalize(self):
        self.assertEqual(normalize("Café NAÏVE\tTab\x00"), "cafe naive tab")
        self.assertEqual(normalize("日本"), " 日  本 ")

    def test_pre_tokenize(self):
        self.assertEqual(pre_tokenize("don't stop! (now)"), ["don", "'", "t", "stop", "!", "(", "now", ")"])


class KeywordsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = Vault(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def test_keywords_make_a_note_findable_by_other_words(self):
        n = self.v.remember("Car", "2012 Honda Civic, silver.", space="habits", keywords=["Vehicle", "drive"])
        self.assertEqual(n.keywords, ["vehicle", "drive"])
        self.assertEqual(self.v.search("vehicle")[0].node.id, n.id)

    def test_keywords_update_merge_undo(self):
        a = self.v.remember("Car", "Honda Civic", space="habits", keywords=["vehicle"])
        self.v.update(a.id, keywords=["automobile"])
        self.assertEqual(self.v.search("automobile")[0].node.id, a.id)
        self.assertEqual(self.v.search("vehicle"), [])
        self.v.undo()
        self.assertEqual(self.v.get(a.id).keywords, ["vehicle"])
        b = self.v.remember("My ride", "silver", space="habits", keywords=["wheels"])
        self.assertEqual(sorted(self.v.merge(a.id, b.id).keywords), ["vehicle", "wheels"])


@unittest.skipUnless(HAVE_MODEL, "meaning model not installed (python -m moonstem semantic enable)")
class MeaningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = Vault(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def vec(self, nid):
        return self.v.db.execute("SELECT text_hash FROM embeddings WHERE node_id = ?", (nid,)).fetchone()

    def test_encoder_basics(self):
        e = semantic.get_embedder()
        v = e.encode("hello world")
        self.assertAlmostEqual(float((v * v).sum()), 1.0, places=4)       # scaled to length 1
        self.assertFalse(e.encode("").any())                              # nothing to encode → zeros
        car, vehicle, guitar = (e.encode(t) for t in ("what car do I drive", "My vehicle is a Honda Civic",
                                                      "practicing guitar chords"))
        self.assertGreater(float(car @ vehicle), float(car @ guitar) + 0.2)  # meaning, not shared words

    def test_vectors_follow_every_change(self):
        n = self.v.remember("Car", "Honda Civic", space="habits")
        first = self.vec(n.id)
        self.assertIsNotNone(first)
        self.v.update(n.id, body="Toyota Corolla")
        self.assertNotEqual(self.vec(n.id), first)
        self.v.undo()
        self.assertEqual(self.vec(n.id), first)                           # undo restores the old vector too
        self.v.forget(n.id)
        self.assertIsNone(self.vec(n.id))
        self.v.undo()
        self.assertEqual(self.vec(n.id), first)

    def test_finds_by_meaning_without_shared_words(self):
        # "car" appears nowhere in the note (not even the title): only meaning can connect them
        self.v.remember("My ride", "My vehicle is a 2012 Honda Civic.", space="habits")
        self.v.remember("Guitar", "Practicing G, C and D chords.", space="hobbies")
        self.assertEqual(self.v.search("what car do I have"), [])          # word search alone finds nothing
        hits = self.v.recall("what car do I have")
        self.assertEqual(hits[0].node.title, "My ride")
        self.assertIn("meaning", hits[0].why)

    def test_lite_hook_uses_keywords_and_meaning_without_numpy(self):
        import json, subprocess, sys
        self.v.remember("My ride", "My vehicle is a 2012 Honda Civic.", space="habits", keywords=["car", "drive"])
        self.v.remember("Reading list", "Books to read next: Project Hail Mary, The Name of the Wind.", space="hobbies")
        self.v.db.commit()
        script = "; ".join([
            "import json, sys",
            "from pathlib import Path",
            "from moonstem.hook import candidate",
            f"p = Path({str(self.v.path)!r})",
            "car = candidate('what car do I have', p)[0] or ''",
            "dog = candidate('what is my dog name', p)[0]",
            "print(json.dumps({'car': '## My ride [' in car, 'dog': dog, 'numpy': 'numpy' in sys.modules}))",
        ])
        out = json.loads(subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60).stdout)
        self.assertTrue(out["car"])            # keywords let the hook find synonyms
        self.assertIsNone(out["dog"])          # meaning rejects the "name" word coincidence
        self.assertFalse(out["numpy"])         # the hook never pays numpy's startup cost
