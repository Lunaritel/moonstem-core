"""Backup / restore tests. Run with:  python -m unittest -v"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from moonstem import MoonstemError, Vault
from moonstem import backup as B
from moonstem import db as _db


def snapshot(path):
    with Vault(path, seed=False) as v:
        q = lambda sql: sorted(tuple(r) for r in v.db.execute(sql))
        return {"universes": q("SELECT name, kind, description FROM universes"),
                "spaces": q("SELECT universe, name, description FROM spaces"),
                "nodes": q(f"SELECT {', '.join(_db.NODE_COLS)} FROM nodes"),
                "edges": q(f"SELECT {', '.join(_db.EDGE_COLS)} FROM edges"),
                "assoc": q("SELECT a, b, strength, uses FROM associations")}


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.src = self.dir / "src.db"
        os.environ["MOONSTEM_BACKUP_DIR"] = str(self.dir / "backups")
        with Vault(self.src) as v:
            v.create_universe("Varn", description="fantasy world")
            a = v.remember("Car", "Honda Civic, silver. See [[Garage]].", space="habits", keywords=["vehicle", "drive"])
            b = v.remember("King Aldric", "Rules Varn.", universe="varn", kind="character")
            c = v.remember("Gym", "Lift on Tuesdays.", space="habits")
            v.link(a.id, c.id, "related", 0.8)
            v.reinforce([a.id, c.id])

    def tearDown(self):
        os.environ.pop("MOONSTEM_BACKUP_DIR", None)
        self.tmp.cleanup()

    def test_round_trip_is_identical(self):
        with Vault(self.src) as v:
            path = B.write(v, self.dir / "b.json")
        restored = self.dir / "restored.db"
        r = B.restore(path, restored)
        self.assertEqual(r["notes"], 4)                      # 3 notes + the [[Garage]] placeholder
        self.assertEqual(snapshot(restored), snapshot(self.src))
        with Vault(restored) as v:                           # derived data is rebuilt and works
            self.assertEqual(v.search("vehicle")[0].node.title, "Car")
            self.assertEqual(v.recall("king", universe="varn")[0].node.title, "King Aldric")

    def test_backup_is_readable_json(self):
        with Vault(self.src) as v:
            data = json.loads(B.write(v, self.dir / "b.json").read_text(encoding="utf-8"))
        self.assertEqual(data["format"], "moonstem-backup")
        self.assertIn("Car", [n["title"] for n in data["nodes"]])
        self.assertNotIn("embeddings", data)                 # derived data stays out

    def test_restore_refuses_to_overwrite_notes(self):
        with Vault(self.src) as v:
            path = B.write(v, self.dir / "b.json")
        with self.assertRaises(MoonstemError):
            B.restore(path, self.src)
        B.restore(path, self.src, force=True)                # explicit force works
        self.assertEqual(len(snapshot(self.src)["nodes"]), 4)

    def test_cluster_names_survive(self):
        import random
        rnd = random.Random(1)
        words = "lift weights gym squat bench workout reps protein muscle cardio".split()
        with Vault(self.src) as v:
            for i in range(35):
                v.remember(f"gym {i}", " ".join(rnd.sample(words, 6)), space="habits")
            v.consolidate()
            cid = v.clusters()[0]["id"]
            v.rename_cluster(cid, "Fitness")
            path = B.write(v, self.dir / "b.json")
        restored = self.dir / "r.db"
        self.assertGreaterEqual(B.restore(path, restored)["clusters_renamed"], 1)
        with Vault(restored) as v:
            self.assertIn("Fitness", [c["name"] for c in v.clusters()])

    def test_daily_backup_once_per_day_and_pruning(self):
        with Vault(self.src) as v:
            self.assertIsNotNone(B.daily(v))
            self.assertIsNone(B.daily(v))                    # already done today
        folder = B.backup_dir()
        for i in range(20):                                  # pretend older days exist
            (folder / f"moonstem-2026-01-{i + 1:02d}_auto.json").write_text("{}", encoding="utf-8")
        B.prune(folder)
        files = sorted(p.name for p in folder.glob("moonstem-*.json"))
        self.assertEqual(len(files), B.KEEP)
        self.assertTrue(any(time.strftime("%Y-%m-%d") in f for f in files))   # newest kept

    def test_empty_memory_is_not_backed_up(self):
        with Vault(self.dir / "empty.db") as v:
            self.assertIsNone(B.daily(v))
