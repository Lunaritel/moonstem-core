"""Phase 1 tests. Run with:  python -m unittest -v"""
import os
import tempfile
import unittest

from moonstem import NotFound, Vault, WallError
from moonstem.text import fts_query, normalize_tags


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "test.db")
        self.v = Vault(self.path)

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    # --- setup / structure -------------------------------------------------
    def test_seeds_real_universe_and_spaces(self):
        self.assertEqual([u["name"] for u in self.v.universes()], ["real"])
        self.assertEqual({s["name"] for s in self.v.spaces("real")},
                         {"school", "hobbies", "habits", "projects", "writing"})

    def test_unknown_space_gives_helpful_error(self):
        with self.assertRaises(NotFound) as ctx:
            self.v.remember("x", space="math")
        self.assertIn("school", str(ctx.exception))  # lists the valid spaces

    def test_data_survives_reopen(self):
        nid = self.v.remember("Persistent", "still here").id
        self.v.close()
        self.v = Vault(self.path)
        self.assertEqual(self.v.get(nid).body, "still here")
        self.assertEqual(len(self.v.universes()), 1)  # not seeded twice

    # --- nodes ---------------------------------------------------------------
    def test_remember_and_get(self):
        n = self.v.remember("Mitochondria", "The mitochondria makes ATP, the energy of the cell.",
                            space="School", tags=["#Biology", "cells"])
        self.assertEqual(n.space, "school")
        self.assertEqual(n.tags, ["biology", "cells"])
        self.assertTrue(n.summary.startswith("The mitochondria"))
        got = self.v.get(n.id)
        self.assertEqual(got.title, "Mitochondria")
        self.assertEqual(self.v.get(n.id).hits, 1)  # first get() counted

    def test_update_bumps_version_and_reindexes(self):
        n = self.v.remember("Gym", "I lift on mondays", space="habits")
        n2 = self.v.update(n.id, body="I lift on tuesdays")
        self.assertEqual(n2.version, 2)
        self.assertEqual(n2.summary, "I lift on tuesdays")  # auto-summary refreshed
        self.assertEqual(self.v.search("tuesdays")[0].node.id, n.id)
        self.assertEqual(self.v.search("mondays"), [])

    # --- search --------------------------------------------------------------
    def test_search_ranks_title_matches_first(self):
        a = self.v.remember("Photosynthesis", "Plants turn light into sugar.", space="school")
        self.v.remember("Lunch", "Ate a salad, light meal.", space="habits")
        hits = self.v.search("photosynthesis light")
        self.assertEqual(hits[0].node.id, a.id)
        self.assertEqual(hits[0].score, 1.0)
        self.assertEqual(len(hits), 2)

    def test_search_prefix_and_stemming(self):
        n = self.v.remember("Running", "I go running every morning", space="habits")
        self.assertEqual(self.v.search("run")[0].node.id, n.id)

    def test_search_space_filter(self):
        self.v.remember("Essay", "English essay on the novel", space="school")
        self.v.remember("Novel", "Reading the novel for fun", space="hobbies")
        hits = self.v.search("novel", space="hobbies")
        self.assertEqual([h.node.space for h in hits], ["hobbies"])

    def test_query_text_is_sanitised(self):
        # FTS keywords become harmless quoted words; "and"/"or" are stopwords so they're dropped
        self.assertEqual(fts_query('what is "AND" OR NEAR( cells'), '"near"* OR "cells"*')
        self.v.search('weird ") OR * ( query')  # must not raise

    # --- the universe wall ----------------------------------------------------
    def test_fiction_does_not_leak_into_real_search(self):
        self.v.create_universe("Varn", description="My fantasy world")
        self.v.remember("The King", "The king of Varn is 40 and lives in the capital.", universe="varn")
        self.v.remember("My dad", "My dad is 40.", space="habits")
        real = self.v.search("40 king")
        self.assertTrue(all(h.node.universe == "real" for h in real))
        self.assertEqual([h.node.universe for h in self.v.search("king", universe="varn")], ["varn"])
        self.assertEqual(len(self.v.search("40", universe=None)), 2)  # explicit crossing

    def test_cross_universe_link_requires_permission(self):
        self.v.create_universe("Varn")
        book = self.v.remember("Real book I read", space="hobbies")
        lore = self.v.remember("Varn magic system", universe="varn")
        with self.assertRaises(WallError):
            self.v.link(lore.id, book.id, "inspired_by")
        e = self.v.link(lore.id, book.id, "inspired_by", 0.8, cross_universe=True)
        self.assertEqual(e.rel, "inspired_by")

    # --- links ----------------------------------------------------------------
    def test_link_and_neighbors(self):
        a = self.v.remember("Biology", space="school")
        b = self.v.remember("Cells", space="school")
        self.v.link(b.id, a.id, "part_of", 0.9)
        self.v.link(b.id, a.id, "part_of", 0.6)  # same link again = update weight
        out = self.v.neighbors(b.id)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["dir"], out[0]["rel"], out[0]["weight"]), ("out", "part_of", 0.6))
        self.assertEqual(self.v.neighbors(a.id)[0]["dir"], "in")

    # --- history & undo ---------------------------------------------------------
    def test_undo_update(self):
        n = self.v.remember("Fav color", "blue", space="habits")
        self.v.update(n.id, body="green", importance=0.9)
        self.v.undo()
        back = self.v.get(n.id)
        self.assertEqual((back.body, back.version, back.importance), ("blue", 1, 0.5))
        self.assertEqual(self.v.search("blue")[0].node.id, n.id)

    def test_undo_forget_restores_node_links_and_search(self):
        a = self.v.remember("Chemistry", "acids and bases", space="school")
        b = self.v.remember("pH", space="school")
        self.v.link(b.id, a.id, "part_of")
        self.v.forget(a.id)
        self.assertEqual(self.v.neighbors(b.id), [])
        self.assertEqual(self.v.search("acids"), [])
        self.v.undo()
        self.assertEqual(self.v.get(a.id).title, "Chemistry")
        self.assertEqual(self.v.neighbors(b.id)[0]["id"], a.id)
        self.assertEqual(self.v.search("acids")[0].node.id, a.id)

    def test_undo_link_restores_previous_weight(self):
        a = self.v.remember("A", space="school")
        b = self.v.remember("B", space="school")
        self.v.link(a.id, b.id, weight=0.3)
        self.v.link(a.id, b.id, weight=0.9)
        self.v.undo()
        self.assertEqual(self.v.neighbors(a.id)[0]["weight"], 0.3)
        self.v.undo()
        self.assertEqual(self.v.neighbors(a.id), [])

    def test_undo_create_and_multi_step(self):
        n = self.v.remember("Temp")
        self.v.update(n.id, body="x")
        self.assertEqual(len(self.v.undo(2)), 2)
        with self.assertRaises(NotFound):
            self.v.get(n.id)

    def test_sync_changes_are_not_undoable_by_the_session(self):
        from moonstem import MoonstemError
        from moonstem import backup as B
        from moonstem import sync as S
        n = self.v.remember("Plan", "v1", space="projects")
        local = B.export(self.v)
        merged = {**local, "nodes": [{**r, "body": "v2 from another computer", "updated": r["updated"] + 10}
                                     for r in local["nodes"]]}
        S.apply(self.v, merged, local)
        self.assertEqual(self.v.get(n.id).body, "v2 from another computer")
        with self.assertRaises(MoonstemError):
            self.v.undo(session_only=True)
        self.assertEqual(self.v.get(n.id).body, "v2 from another computer")
        self.assertEqual(self.v.history(n.id)[0]["op"], "sync")
        self.v.undo()                                        # plain undo skips the sync marker: reverses the save
        with self.assertRaises(NotFound):
            self.v.get(n.id)
        self.assertEqual(self.v.history(), [])

    def test_sync_history_stays_bounded(self):
        from moonstem import backup as B
        from moonstem import sync as S
        from moonstem.vault import MAX_VERSIONS
        n = self.v.remember("Plan", "v0", space="projects")
        for i in range(MAX_VERSIONS + 10):
            local = B.export(self.v)
            merged = {**local, "nodes": [{**r, "body": f"v{i + 1}", "updated": r["updated"] + 1} for r in local["nodes"]]}
            S.apply(self.v, merged, local)
        self.assertLessEqual(len(self.v.history(n.id, limit=1000)), MAX_VERSIONS)

    def test_history_per_node(self):
        n = self.v.remember("Tracked", space="projects")
        self.v.update(n.id, summary="v2")
        ops = [h["op"] for h in self.v.history(n.id)]
        self.assertEqual(ops, ["update", "create"])


class TextTest(unittest.TestCase):
    def test_normalize_tags(self):
        self.assertEqual(normalize_tags(["#Bio", "cell bio", "bio", "", "#"]), "bio cell-bio")


if __name__ == "__main__":
    unittest.main()
