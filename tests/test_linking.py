"""Phase 2 tests: smart linking. Run with:  python -m unittest -v"""
import os
import sqlite3
import tempfile
import unittest

from moonstem import Vault, WallError
from moonstem import db as _db
from moonstem import vault as _vault
from moonstem.text import hashtags, stem, wikilinks

BIO = [
    ("Mitochondria", "The mitochondria is the powerhouse of the cell. It makes ATP through cellular respiration."),
    ("Cellular respiration", "Cells break down glucose to make ATP energy. Happens in the mitochondria."),
]


class LinkingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "test.db")
        self.v = Vault(self.path)

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def links(self, nid, origin=None):
        return {(n["title"], n["rel"]) for n in self.v.neighbors(nid) if origin in (None, n["origin"])}

    # --- auto-linking --------------------------------------------------------
    def test_similar_notes_auto_link(self):
        a = self.v.remember(*BIO[0], space="school")
        b = self.v.remember(*BIO[1], space="school")
        self.v.remember("Gym", "I lift weights on monday mornings.", space="habits")
        self.assertEqual(self.links(b.id, "auto"), {("Mitochondria", "related")})
        self.assertEqual(self.links(a.id, "auto"), {("Cellular respiration", "related")})

    def test_unrelated_notes_do_not_link(self):
        self.v.remember("Guitar", "Practicing chords G C and D.", space="hobbies")
        n = self.v.remember("World War 1", "Started in 1914, trench warfare.", space="school")
        self.assertEqual(self.v.neighbors(n.id), [])

    def test_auto_links_never_cross_universes(self):
        self.v.create_universe("Varn")
        self.v.remember(*BIO[0], space="school")
        lore = self.v.remember("Mitochondria", BIO[0][1] + " In Varn it is magic.", universe="varn")
        self.assertEqual(self.v.neighbors(lore.id), [])
        self.assertEqual(lore.warnings, [])  # same title, but another universe: not a duplicate

    def test_auto_links_refresh_when_text_changes(self):
        self.v.remember(*BIO[0], space="school")
        b = self.v.remember(*BIO[1], space="school")
        self.v.update(b.id, title="Guitar practice", body="Practicing guitar chords every evening.")
        self.assertEqual(self.links(b.id, "auto"), set())

    def test_manual_links_survive_relinking(self):
        a = self.v.remember("Guitar", "chords", space="hobbies")
        b = self.v.remember("Essay", "english essay", space="school")
        self.v.link(a.id, b.id, "inspired")
        self.v.update(a.id, body="new chord shapes")
        self.assertIn(("Essay", "inspired"), self.links(a.id, "manual"))

    def test_auto_link_cap(self):
        for i in range(8):
            self.v.remember(f"Volcano fact {i}", "volcano lava magma eruption crater", space="school")
        n = self.v.remember("Volcanoes", "volcano lava magma eruption crater", space="school")
        self.assertLessEqual(len([x for x in self.v.neighbors(n.id) if x["dir"] == "out"]), _vault.AUTO_LINK_MAX)

    # --- wikilinks and stubs -------------------------------------------------
    def test_wikilink_to_existing_note(self):
        bio = self.v.remember("Biology", "the study of life", space="school")
        n = self.v.remember("Cells", "Cells are the unit of life, see [[biology]].", space="school")
        self.assertIn(("Biology", "mentions"), self.links(n.id, "wikilink"))
        self.assertEqual(self.v.neighbors(bio.id)[0]["dir"], "in")

    def test_wikilink_creates_stub_then_fills_it(self):
        n = self.v.remember("Cells", "Part of [[Biology]].", space="school")
        stub = [x for x in self.v.neighbors(n.id) if x["rel"] == "mentions"][0]
        self.assertEqual(stub["kind"], "stub")
        filled = self.v.remember("Biology", "The study of life.", space="school", kind="subject")
        self.assertEqual(filled.id, stub["id"])            # same node, not a duplicate
        self.assertEqual(filled.kind, "subject")
        self.assertEqual(filled.warnings, [])
        self.assertEqual(self.v.stats()["stubs"], 0)
        self.assertIn(("Cells", "mentions"), self.links(filled.id))

    def test_removing_wikilink_removes_link(self):
        n = self.v.remember("Cells", "Part of [[Biology]] and [[Chemistry]].", space="school")
        self.v.update(n.id, body="Part of [[Biology]].")
        self.assertEqual({t for t, _ in self.links(n.id, "wikilink")}, {"Biology"})

    def test_hashtags_become_tags(self):
        n = self.v.remember("Note", "Studying #Biology tonight #exam-prep", space="school", tags=["school"])
        self.assertEqual(n.tags, ["biology", "exam-prep", "school"])
        n2 = self.v.update(n.id, body="now with #chemistry")
        self.assertIn("chemistry", n2.tags)
        self.assertIn("biology", n2.tags)  # existing tags are kept

    # --- duplicates & merge ----------------------------------------------------
    def test_same_title_flags_the_ai(self):
        a = self.v.remember("Mercury", "The closest planet to the sun.", space="school")
        b = self.v.remember("Mercury", "A liquid metal element, Hg.", space="school")
        self.assertNotEqual(a.id, b.id)                    # never merged automatically
        self.assertEqual([(w["type"], w["id"]) for w in b.warnings], [("same_title", a.id)])

    def test_near_duplicate_flags_the_ai(self):
        self.v.remember("Cells", "Cells are part of [[Biology]].", space="school")   # unrelated notes around
        a = self.v.remember("Gym routine", "I lift weights monday wednesday friday mornings.", space="habits")
        b = self.v.remember("Workout plan", "I lift weights monday wednesday friday mornings.", space="habits")
        self.assertEqual([(w["type"], w["id"]) for w in b.warnings], [("near_duplicate", a.id)])

    def test_merge_moves_links_and_undo_restores(self):
        a = self.v.remember("Mercury", "The closest planet.", space="school", tags=["space"])
        b = self.v.remember("Mercury planet", "Mercury has no moons.", space="school", tags=["planets"])
        sun = self.v.remember("Sun", "A star.", space="school")
        self.v.link(b.id, sun.id, "orbits", 0.9)
        before = self.v.stats()

        m = self.v.merge(a.id, b.id)
        self.assertEqual(m.tags, ["planets", "space"])
        self.assertIn("no moons", m.body)
        self.assertIn(("Sun", "orbits"), self.links(a.id, "manual"))
        self.assertEqual(self.v.search("moons")[0].node.id, a.id)

        self.v.undo()
        self.assertEqual(self.v.get(b.id).title, "Mercury planet")
        self.assertIn(("Sun", "orbits"), self.links(b.id, "manual"))
        self.assertEqual(self.v.get(a.id).body, "The closest planet.")
        self.assertEqual(self.v.stats()["nodes"], before["nodes"])

    def test_merge_refuses_across_universes(self):
        self.v.create_universe("Varn")
        a = self.v.remember("King", space="hobbies")
        b = self.v.remember("King", universe="varn")
        with self.assertRaises(WallError):
            self.v.merge(a.id, b.id)

    # --- batched undo & history limit ------------------------------------------
    def test_undo_remember_removes_note_stubs_and_links_together(self):
        self.v.remember(*BIO[0], space="school")
        before = self.v.stats()
        self.v.remember(*BIO[1], space="school")   # auto-link
        self.v.remember("Cells", "See [[Organelles]] and [[DNA]].", space="school")  # 2 stubs
        self.v.undo()
        self.v.undo()
        after = self.v.stats()
        self.assertEqual((after["nodes"], after["edges"]), (before["nodes"], before["edges"]))

    def test_history_is_capped_per_note(self):
        n = self.v.remember("Counter", "0", space="projects")
        for i in range(1, 30):
            self.v.update(n.id, body=str(i))
        batches = {h["batch"] for h in self.v.history(n.id, limit=1000)}
        self.assertEqual(len(batches), _vault.MAX_VERSIONS)
        self.v.undo(3)
        self.assertEqual(self.v.get(n.id).body, "26")


class MigrationTest(unittest.TestCase):
    def test_v1_database_upgrades_cleanly(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.db")
            raw = sqlite3.connect(path)          # build a Phase 1 (v1) file by hand
            raw.executescript(f"BEGIN; {_db.SCHEMA_V1} PRAGMA user_version = 1; COMMIT;")
            raw.execute("INSERT INTO universes VALUES ('real', 'real', '', 0)")
            raw.execute("INSERT INTO nodes(id, universe, title, created, updated, accessed) VALUES ('a','real','A',0,0,0)")
            raw.execute("INSERT INTO nodes(id, universe, title, created, updated, accessed) VALUES ('b','real','B',0,0,0)")
            raw.execute("INSERT INTO edges(src, dst, created) VALUES ('a', 'b', 0)")
            raw.execute("INSERT INTO history(at, op, node_id, data) VALUES (0, 'create', 'a', '{}')")
            raw.commit()
            raw.close()

            with Vault(path) as v:
                self.assertEqual(v.db.execute("PRAGMA user_version").fetchone()[0], _db.SCHEMA_VERSION)
                self.assertEqual(v.neighbors("a")[0]["origin"], "manual")  # old links count as deliberate
                self.assertEqual(v.history()[0]["batch"], 1)
                self.assertEqual(v.get("a").title, "A")


class TextTest(unittest.TestCase):
    def test_wikilinks_and_hashtags(self):
        self.assertEqual(wikilinks("see [[Cells]], [[DNA|genes]] and [[Cells]]"), ["Cells", "DNA"])
        self.assertEqual(hashtags("#Bio C# site.com/a#b #cell-bio"), ["bio", "cell-bio"])

    def test_stem(self):
        self.assertEqual([stem(w) for w in "cells running studies classes makes boss".split()],
                         ["cell", "run", "study", "class", "make", "boss"])


if __name__ == "__main__":
    unittest.main()
