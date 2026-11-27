"""Sync tests (a local bare git repo stands in for GitHub). Run with:  python -m unittest -v"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from moonstem import Vault
from moonstem import sync as S


def git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class Machine:
    """One 'computer': its own folder, memory file and sync folder."""
    def __init__(self, root: Path, name: str, url: str):
        self.home = root / name
        self.home.mkdir()
        self.db = self.home / "m.db"
        os.environ["MOONSTEM_SYNC_DIR"] = str(self.home / "sync")
        S.setup(url, h=self.home)

    def sync(self, **kw):
        os.environ["MOONSTEM_SYNC_DIR"] = str(self.home / "sync")
        with Vault(self.db, seed=False) as v:
            return S.run(v, h=self.home, **kw)

    def titles(self):
        with Vault(self.db, seed=False) as v:
            return sorted(r[0] for r in v.db.execute("SELECT title FROM nodes"))

    def vault(self):
        return Vault(self.db)


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        os.environ["MOONSTEM_BACKUP_DIR"] = str(self.root / "backups")
        self.remote = self.root / "remote.git"
        git("init", "--bare", "-b", S.BRANCH, str(self.remote))
        self.url = str(self.remote)
        self.a = Machine(self.root, "a", self.url)
        self.b = Machine(self.root, "b", self.url)

    def tearDown(self):
        os.environ.pop("MOONSTEM_BACKUP_DIR", None)
        os.environ.pop("MOONSTEM_SYNC_DIR", None)
        self.tmp.cleanup()

    def test_new_note_travels_to_the_other_computer(self):
        with self.a.vault() as v:
            v.remember("Car", "Honda Civic.", space="habits")
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.b.titles(), ["Car"])

    def test_notes_added_on_both_computers_both_survive(self):
        with self.a.vault() as v:
            v.remember("Car", "Honda.", space="habits")
        self.a.sync()
        self.b.sync()
        with self.a.vault() as v:
            v.remember("Gym", "Tuesdays.", space="habits")
        with self.b.vault() as v:
            v.remember("Biology test", "Friday.", space="school")
        self.b.sync()
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.a.titles(), ["Biology test", "Car", "Gym"])
        self.assertEqual(self.b.titles(), self.a.titles())

    def test_deletion_travels(self):
        with self.a.vault() as v:
            n = v.remember("Old", "Gone soon.", space="habits")
            v.remember("Keep", "Stays.", space="habits")
        self.a.sync()
        self.b.sync()
        with self.a.vault() as v:
            v.forget(n.id)
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.b.titles(), ["Keep"])

    def test_edit_beats_delete(self):
        with self.a.vault() as v:
            n = v.remember("Plan", "v1", space="habits")
        self.a.sync()
        self.b.sync()
        with self.a.vault() as v:
            v.forget(n.id)
        with self.b.vault() as v:
            v.update(n.id, body="v2, improved")
        self.a.sync()
        self.b.sync()
        self.a.sync()
        self.assertEqual(self.a.titles(), ["Plan"])
        self.assertEqual(self.b.titles(), ["Plan"])

    def test_edit_on_both_newest_wins_and_safety_backup_written(self):
        with self.a.vault() as v:
            n = v.remember("Plan", "v1", space="habits")
        self.a.sync()
        self.b.sync()
        with self.a.vault() as v:
            v.update(n.id, body="from A")
        import time
        time.sleep(1.1)
        with self.b.vault() as v:
            v.update(n.id, body="from B, later")
        self.b.sync()
        r = self.a.sync()
        self.assertIn("safety_backup", r)
        with self.a.vault() as v:
            self.assertEqual(v.get(n.id).body, "from B, later")

    def test_links_travel_and_nothing_to_do_means_no_new_commit(self):
        with self.a.vault() as v:
            x = v.remember("Car", "Honda.", space="habits")
            y = v.remember("Gym", "Lift.", space="habits")
            v.link(x.id, y.id, "related", 0.8)
        self.a.sync()
        self.b.sync()
        with self.b.vault() as v:
            self.assertEqual(v.db.execute("SELECT COUNT(*) FROM edges").fetchone()[0], 1)
        def commits():
            return subprocess.run(["git", "rev-list", "--count", S.BRANCH], cwd=self.remote,
                                  capture_output=True, text=True).stdout.strip()
        before = commits()
        self.a.sync()
        self.b.sync()
        self.assertEqual(commits(), before)

    def test_status_is_a_dry_run(self):
        with self.a.vault() as v:
            v.remember("Car", "Honda.", space="habits")
        r = self.a.sync(dry_run=True)
        self.assertEqual(r["pushed"]["added"], 1)
        self.b.sync()
        self.assertEqual(self.b.titles(), [])                    # nothing was uploaded by the dry run

    def test_other_computers_existing_notes_are_merged_not_replaced(self):
        with self.a.vault() as v:
            v.remember("Car", "Honda.", space="habits")
        with self.b.vault() as v:
            v.remember("Gym", "Lift.", space="habits")
        self.a.sync()
        self.b.sync()
        self.a.sync()
        self.assertEqual(self.a.titles(), ["Car", "Gym"])
        self.assertEqual(self.b.titles(), ["Car", "Gym"])

    def test_refuses_a_public_repo(self):
        orig = S._is_public
        S._is_public = lambda url: True
        try:
            with self.assertRaises(S.SyncError):
                S.setup("https://github.com/x/y.git", h=self.root / "c")
        finally:
            S._is_public = orig


class MergeRulesTest(unittest.TestCase):
    def snap(self, *nodes):
        return {"format": "moonstem-backup", "format_version": 1, "schema_version": 6, "created": 0,
                "universes": [{"name": "real", "kind": "real", "description": "", "created": 0}],
                "spaces": [], "edges": [], "associations": [], "named_clusters": [],
                "nodes": [dict(id=i, universe="real", space=None, kind="note", title=t, summary="", body=b, tags="",
                               source="", importance=0.5, hits=h, created=1, updated=u, accessed=0, version=1,
                               keywords="") for i, t, b, h, u in nodes]}

    def test_recall_counters_are_not_edits(self):
        base = self.snap(("1", "A", "x", 0, 1))
        local = self.snap(("1", "A", "x", 5, 1))                     # only used more
        remote = self.snap(("1", "A", "y", 0, 2))                    # really edited
        m = S.merge(base, local, remote)
        self.assertEqual(m["nodes"][0]["body"], "y")
        self.assertEqual(m["nodes"][0]["hits"], 5)

    def test_without_a_base_everything_is_kept(self):
        m = S.merge(None, self.snap(("1", "A", "x", 0, 1)), self.snap(("2", "B", "x", 0, 1)))
        self.assertEqual(sorted(n["title"] for n in m["nodes"]), ["A", "B"])


if __name__ == "__main__":
    unittest.main()
