"""Phase 3 tests: clusters. Run with:  python -m unittest -v"""
import os
import random
import sqlite3
import tempfile
import unittest

from moonstem import Vault
from moonstem import clusters as C
from moonstem import db as _db
from moonstem.clusters import jaccard, louvain, modularity

TOPICS = {
    ("school", "energy"): "mitochondria atp respiration glucose cell energy krebs cycle oxygen enzyme".split(),
    ("school", "genetics"): "dna gene chromosome allele inherit mutation protein cell nucleus heredity".split(),
    ("habits", "gym"): "lift weights gym squat bench workout reps protein muscle cardio".split(),
    ("hobbies", "dune"): "paul arrakis spice fremen desert harkonnen sandworm atreides dune emperor".split(),
}


def fill(v, per_topic=15, seed=7, universe="real"):
    rnd = random.Random(seed)
    ids = {}
    for (space, topic), words in TOPICS.items():
        ids[topic] = [v.remember(f"{topic} note {i}", " ".join(rnd.sample(words, 6)), universe=universe,
                                 space=space if universe == "real" else None).id for i in range(per_topic)]
    return ids


def topic_of(v, cluster_id):
    titles = {m["title"].split()[0] for m in v.cluster(cluster_id, limit=100)["members"] if m["is_primary"]}
    return titles


class LouvainTest(unittest.TestCase):
    def test_two_obvious_groups(self):
        adj = {}
        for group in ("abcde", "vwxyz"):
            for a in group:
                adj[a] = {b: 1.0 for b in group if b != a}
        adj["a"]["v"] = adj["v"]["a"] = 0.1          # one weak bridge between the groups
        parts = louvain(adj)
        self.assertEqual(len({parts[x] for x in "abcde"}), 1)
        self.assertEqual(len({parts[x] for x in "vwxyz"}), 1)
        self.assertNotEqual(parts["a"], parts["v"])
        self.assertGreater(modularity(adj, parts), 0.4)

    def test_deterministic(self):
        adj = {str(i): {str((i + 1) % 12): 1.0, str((i - 1) % 12): 1.0} for i in range(12)}
        self.assertEqual(louvain(adj), louvain(adj))

    def test_jaccard(self):
        self.assertEqual(jaccard({1, 2, 3}, {2, 3, 4}), 0.5)


class ClusterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "test.db")
        self.v = Vault(self.path)

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def test_too_few_notes_means_no_clusters(self):
        for i in range(10):
            self.v.remember(f"note {i}", "some text", space="school")
        result = self.v.consolidate("real")[0]
        self.assertEqual(result["clusters"], 0)
        self.assertEqual(self.v.clusters(), [])

    def test_topics_become_clean_clusters(self):
        fill(self.v)
        self.v.consolidate()
        tree = self.v.clusters()
        self.assertEqual(len(tree), 4)
        for c in tree:
            self.assertEqual(len(topic_of(self.v, c["id"])), 1, c["name"])   # each cluster = one topic
            self.assertEqual(c["size"], 15)
        names = " ".join(c["name"] for c in tree)
        for word in ("dune", "gym", "genetics", "energy"):
            self.assertIn(word, names)        # automatic names come from the signature

    def test_subclusters_form_inside_a_connected_section(self):
        ids = fill(self.v)
        rnd = random.Random(7)
        for _ in range(25):
            self.v.link(rnd.choice(ids["energy"]), rnd.choice(ids["genetics"]), "related", 0.6)
        self.v.consolidate()
        bio = [c for c in self.v.clusters() if c["size"] == 30]
        self.assertEqual(len(bio), 1)
        self.assertEqual(sorted(ch["size"] for ch in bio[0]["children"]), [15, 15])
        for ch in bio[0]["children"]:
            self.assertEqual(ch["level"], 2)
            self.assertEqual(len(topic_of(self.v, ch["id"])), 1)

    def test_uniform_topic_is_not_split_into_fake_subsections(self):
        rnd = random.Random(3)
        words = TOPICS[("habits", "gym")]
        for i in range(40):
            self.v.remember(f"gym {i}", " ".join(rnd.sample(words, 6)), space="habits")
        self.v.consolidate()
        for c in self.v.clusters():
            self.assertEqual(c["children"], [])

    def test_bridge_note_between_two_sections(self):
        ids = fill(self.v)
        essay = self.v.remember("English essay", "essay for english class", space="school")
        for t in ids["dune"][:3] + ids["energy"][:3]:
            self.v.link(essay.id, t, "about", 0.8)
        self.v.consolidate()
        bridges = self.v.bridges()
        self.assertEqual([b["id"] for b in bridges], [essay.id])
        self.assertEqual(bridges[0]["clusters"], 2)
        strengths = sorted(round(c["strength"], 2) for c in self.v.node_clusters(essay.id))
        self.assertEqual(strengths, [0.5, 0.5])

    def test_weak_ties_are_recorded_too(self):
        ids = fill(self.v)
        n = self.v.remember("Gym snack", "protein shake after lifting", space="habits")
        for t in ids["gym"][:9]:
            self.v.link(n.id, t, "about", 0.9)
        self.v.link(n.id, ids["genetics"][0], "about", 0.9)   # 1 of 10 links: a slight connection
        self.v.consolidate()
        ties = {c["name"]: (c["strength"], c["primary"]) for c in self.v.node_clusters(n.id)}
        self.assertEqual(len(ties), 2)
        weak = [s for s, primary in ties.values() if not primary]
        self.assertTrue(0.05 <= weak[0] < 0.15, weak)        # ~1/10 (auto-links to gym notes dilute it a bit)
        self.assertEqual(self.v.bridges(), [])               # weak ties don't make a bridge

    def test_unlinked_notes_get_placed_by_signature(self):
        fill(self.v)
        n = self.v.remember("Loose thought", "arrakis spice fremen sandworm", space="hobbies")
        for e in self.v.neighbors(n.id):
            self.v.unlink(*((n.id, e["id"]) if e["dir"] == "out" else (e["id"], n.id)), e["rel"])
        self.assertEqual(self.v.neighbors(n.id), [])
        self.v.consolidate()
        home = [c for c in self.v.node_clusters(n.id) if c["primary"]]
        self.assertEqual(len(home), 1)
        self.assertIn("dune", home[0]["name"])

    def test_names_survive_reclustering(self):
        ids = fill(self.v)
        self.v.consolidate()
        dune = [c for c in self.v.clusters() if "dune" in c["name"]][0]
        self.v.rename_cluster(dune["id"], "Book: Dune")
        for i in range(5):                                    # the network grows a bit
            self.v.remember(f"dune extra {i}", "paul atreides fremen spice desert", space="hobbies")
        self.v.consolidate()
        again = [c for c in self.v.clusters() if c["id"] == dune["id"]]
        self.assertEqual(len(again), 1)
        self.assertEqual(again[0]["name"], "Book: Dune")
        self.assertEqual(again[0]["size"], 20)

    def test_universes_never_share_clusters(self):
        self.v.create_universe("Varn")
        fill(self.v)
        fill(self.v, universe="varn", seed=9)
        self.v.consolidate()
        for universe in ("real", "varn"):
            for c in self.v.clusters(universe):
                members = self.v.cluster(c["id"], limit=100)["members"]
                got = {self.v.get(m["id"], touch=False).universe for m in members}
                self.assertEqual(got, {universe})

    def test_auto_consolidates_as_the_network_grows(self):
        fill(self.v, per_topic=8)                              # 32 notes: crosses MIN_NOTES
        self.assertGreater(len(self.v.clusters()), 0)
        first = self.v.db.execute("SELECT value FROM meta WHERE key = 'consolidated:real'").fetchone()[0]
        for i in range(C.AUTO_EVERY):
            self.v.remember(f"extra {i}", "lift weights gym squat bench", space="habits")
        second = self.v.db.execute("SELECT value FROM meta WHERE key = 'consolidated:real'").fetchone()[0]
        self.assertNotEqual(first, second)

    def test_deleting_a_note_removes_its_memberships(self):
        ids = fill(self.v)
        self.v.consolidate()
        self.v.forget(ids["gym"][0])
        left = self.v.db.execute("SELECT COUNT(*) FROM memberships WHERE node_id = ?", (ids["gym"][0],)).fetchone()[0]
        self.assertEqual(left, 0)


class MigrationV3Test(unittest.TestCase):
    def test_v2_database_upgrades(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.db")
            raw = sqlite3.connect(path)
            raw.executescript(f"BEGIN; {_db.SCHEMA_V1} PRAGMA user_version = 1; COMMIT;")
            raw.executescript(f"BEGIN; {_db.MIGRATIONS[2]} PRAGMA user_version = 2; COMMIT;")
            raw.close()
            with Vault(path) as v:
                self.assertEqual(v.db.execute("PRAGMA user_version").fetchone()[0], _db.SCHEMA_VERSION)
                self.assertEqual(v.clusters(), [])


if __name__ == "__main__":
    unittest.main()
