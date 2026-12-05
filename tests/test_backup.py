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
        self._saved = os.environ.get("MOONSTEM_BACKUP_DIR")
        os.environ["MOONSTEM_BACKUP_DIR"] = str(self.dir / "backups")
        with Vault(self.src) as v:
            v.create_universe("Varn", description="fantasy world")
            a = v.remember("Car", "Honda Civic, silver. See [[Garage]].", space="habits", keywords=["vehicle", "drive"])
            b = v.remember("King Aldric", "Rules Varn.", universe="varn", kind="character")
            c = v.remember("Gym", "Lift on Tuesdays.", space="habits")
            v.link(a.id, c.id, "related", 0.8)
            v.reinforce([a.id, c.id])

    def tearDown(self):
        if self._saved is None:
            os.environ.pop("MOONSTEM_BACKUP_DIR", None)
        else:
            os.environ["MOONSTEM_BACKUP_DIR"] = self._saved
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

    def test_prune_rotates_per_type_and_never_deletes_manual_backups(self):
        folder = B.backup_dir()
        folder.mkdir(parents=True)
        names = ([f"moonstem-2026-01-{i + 1:02d}_auto.json" for i in range(20)]
                 + [f"moonstem-2026-02-{i + 1:02d}_090000_presync.json" for i in range(25)]
                 + ["moonstem-2026-03-01_090000_prerestore.json"]
                 + ["moonstem-2025-01-01_120000.json", "moonstem-before-the-move.json"])
        for n in names:
            (folder / n).write_text("{}", encoding="utf-8")
        B.prune(folder)
        left = sorted(p.name for p in folder.glob("moonstem-*.json"))
        self.assertEqual(sum(n.endswith("_auto.json") for n in left), B.KEEP)
        self.assertEqual(sum(n.endswith(B.SAFETY_SUFFIXES) for n in left), B.KEEP_SAFETY)
        self.assertIn("moonstem-2026-03-01_090000_prerestore.json", left)   # newest safety backups win
        self.assertIn("moonstem-2025-01-01_120000.json", left)
        self.assertIn("moonstem-before-the-move.json", left)

    def test_a_manual_backup_from_today_is_not_the_daily_backup(self):
        folder = B.backup_dir()
        folder.mkdir(parents=True)
        (folder / f"moonstem-{time.strftime('%Y-%m-%d')}_101500.json").write_text("{}", encoding="utf-8")
        with Vault(self.src) as v:
            self.assertIsNotNone(B.daily(v))

    def test_a_failed_restore_leaves_the_memory_exactly_as_it_was(self):
        with Vault(self.src) as v:
            path = B.write(v, self.dir / "b.json")
        before = snapshot(self.src)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["nodes"][-1]["title"] = None                            # passes the checks, fails while inserting (NOT NULL)
        bad = self.dir / "bad.json"
        bad.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(MoonstemError):
            B.restore(bad, self.src, force=True)
        self.assertEqual(snapshot(self.src), before)
        self.assertEqual([p.name for p in self.dir.iterdir() if "restoring" in p.name], [])
        self.assertTrue(list(B.backup_dir().glob("*_prerestore.json")))   # the safety copy was written first

    def test_restore_refuses_an_unusable_backup_before_touching_anything(self):
        with Vault(self.src) as v:
            good = json.loads(B.write(v, self.dir / "b.json").read_text(encoding="utf-8"))
        before = snapshot(self.src)
        for change in ({"schema_version": _db.SCHEMA_VERSION + 1}, {"format_version": 99}, {"edges": None}, {"nodes": {}}):
            bad = self.dir / "bad.json"
            bad.write_text(json.dumps({**good, **change}), encoding="utf-8")
            with self.assertRaises(MoonstemError, msg=str(change)):
                B.restore(bad, self.src, force=True)
            self.assertEqual(snapshot(self.src), before)
        self.assertFalse(list(B.backup_dir().glob("*_prerestore.json")))

    def test_force_restore_saves_the_old_memory_and_sets_the_sync_base_aside(self):
        with Vault(self.src) as v:
            path = B.write(v, self.dir / "b.json")
        (self.dir / "sync-base.json").write_text("{}", encoding="utf-8")
        (self.dir / "sync-base.json.old").write_text("older", encoding="utf-8")
        B.restore(path, self.src, force=True)
        self.assertFalse((self.dir / "sync-base.json").exists())
        self.assertEqual((self.dir / "sync-base.json.old").read_text(encoding="utf-8"), "{}")
        saved = list(B.backup_dir().glob("*_prerestore.json"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(len(json.loads(saved[0].read_text(encoding="utf-8"))["nodes"]), 4)

    def test_empty_memory_is_not_backed_up(self):
        with Vault(self.dir / "empty.db") as v:
            self.assertIsNone(B.daily(v))
