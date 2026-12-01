"""Moonstem Studio tests: the Python bridge the window calls, and the snapshot export.

Run with:  python -m unittest -v
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from moonstem import Vault
from moonstem.studio.api import StudioApi, snapshot_html


class StudioApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "m.db"
        with Vault(self.db) as v:
            v.create_universe("Varn", description="fantasy world")
            self.car = v.remember("Car", "Honda Civic. See [[Garage]].", space="habits", keywords=["vehicle"]).id
            self.gym = v.remember("Gym", "I lift on Tuesdays.", space="habits").id
            v.link(self.car, self.gym, "related", 0.8)
            v.remember("King Aldric", "Rules Varn.", universe="varn", kind="character")
        self.api = StudioApi(self.db)

    def tearDown(self):
        self.api.close()
        self.tmp.cleanup()

    def test_overview_lists_universes(self):
        o = self.api.overview()
        self.assertEqual({u["name"]: u["kind"] for u in o["universes"]}, {"real": "real", "varn": "fiction"})

    def test_create_world_adds_a_fictional_universe_and_refuses_bad_names(self):
        r = self.api.create_world("The Ashen Reach", "A drowned empire")
        self.assertEqual(r["name"], "the-ashen-reach")
        self.assertEqual(r["label"], "The Ashen Reach")
        worlds = {u["name"]: u for u in self.api.overview()["universes"]}
        self.assertEqual(worlds["the-ashen-reach"]["kind"], "fiction")
        self.assertEqual(worlds["the-ashen-reach"]["notes"], 0)
        self.assertIn("error", self.api.create_world("The Ashen Reach"))       # duplicate: message, not a crash
        self.assertIn("error", self.api.create_world("  "))
        self.assertIn("error", self.api.create_world("real"))

    def test_graph_has_notes_links_and_stays_in_its_universe(self):
        g = self.api.graph("real")
        titles = {n["title"]: n for n in g["notes"]}
        self.assertEqual(set(titles), {"Car", "Gym", "Garage"})
        self.assertTrue(titles["Garage"]["stub"])                     # the [[link]] placeholder
        self.assertEqual(g["stats"]["notes"], 2)
        self.assertEqual(g["stats"]["placeholders"], 1)
        rels = {(e["source"], e["target"], e["origin"]) for e in g["edges"]}
        self.assertIn((self.car, self.gym, "manual"), rels)
        self.assertNotIn("King Aldric", titles)                       # the wall holds in the viewer too
        self.assertEqual([n["title"] for n in self.api.graph("varn")["notes"]], ["King Aldric"])
        json.dumps(g)                                                 # everything crosses the bridge as JSON

    def test_note_detail(self):
        n = self.api.note(self.car)
        self.assertEqual((n["title"], n["space"], n["keywords"]), ("Car", "habits", ["vehicle"]))
        self.assertIn("Gym", [l["title"] for l in n["links"]])
        self.assertEqual(n["history"][-1]["op"], "create")

    def test_recall_preview_never_changes_the_memory(self):
        before = Path(self.db).stat().st_mtime
        r = self.api.recall("what vehicle do I have", "real")
        self.assertEqual(r["hits"][0]["title"], "Car")
        self.assertIn("## Car [", r["context"])
        self.assertGreater(r["tokens"], 0)
        with Vault(self.db) as v:
            self.assertEqual(v.get(self.car, touch=False).hits, 0)   # looking isn't "use"

    def test_stamp_changes_when_memory_changes(self):
        s1 = self.api.stamp("real")
        with Vault(self.db) as v:
            v.remember("Coffee", "One iced coffee in the morning.", space="habits")
        self.assertNotEqual(self.api.stamp("real"), s1)

    def test_rename_cluster_and_snapshot(self):
        import random
        rnd = random.Random(2)
        words = "lift weights gym squat bench workout reps protein muscle cardio".split()
        with Vault(self.db) as v:
            for i in range(32):
                v.remember(f"gym {i}", " ".join(rnd.sample(words, 6)), space="habits")
            v.consolidate()
        cid = self.api.graph("real")["clusters"][0]["id"]
        self.assertEqual(self.api.rename_cluster(cid, "Fitness")["name"], "Fitness")
        self.assertIn("Fitness", [c["name"] for c in self.api.graph("real")["clusters"]])
        saved = os.environ.get("MOONSTEM_DB")
        os.environ["MOONSTEM_DB"] = str(self.db)
        try:
            out = snapshot_html(None, "real", Path(self.tmp.name) / "snap" / "index.html", query="gym squat")
        finally:
            os.environ["MOONSTEM_DB"] = saved
        html = out.read_text(encoding="utf-8")
        self.assertIn("window.__MOONSTEM_SNAPSHOT__", html)
        self.assertTrue((out.parent / "vendor" / "cytoscape.min.js").exists())
        self.assertTrue((out.parent / "studio.js").exists())


if __name__ == "__main__":
    unittest.main()

