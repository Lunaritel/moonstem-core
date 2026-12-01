"""Sync tests (a local bare git repo stands in for GitHub). Run with:  python -m unittest -v"""
import os
import subprocess
import tempfile
import time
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
        self._saved = {k: os.environ.get(k) for k in ("MOONSTEM_BACKUP_DIR", "MOONSTEM_SYNC_DIR", "MOONSTEM_DB")}
        os.environ["MOONSTEM_BACKUP_DIR"] = str(self.root / "backups")
        self.remote = self.root / "remote.git"
        git("init", "--bare", "-b", S.BRANCH, str(self.remote))
        self.url = str(self.remote)
        self.a = Machine(self.root, "a", self.url)
        self.b = Machine(self.root, "b", self.url)

    def tearDown(self):
        for k, v in self._saved.items():                   # put back the safe defaults from tests/__init__
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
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

    # --- 2026-11-30: a failed download once wiped a whole memory ----------------------
    def _notes(self, machine, n, prefix="Note"):
        with machine.vault() as v:
            v.remember_many([{"title": f"{prefix} {i}", "body": f"fact {i}", "space": "habits"} for i in range(n)])

    def test_a_failed_download_changes_nothing(self):
        self._notes(self.a, 30)
        self.a.sync()
        before = self.a.titles()
        os.environ["MOONSTEM_SYNC_DIR"] = str(self.a.home / "sync")
        git("remote", "set-url", "origin", str(self.root / "unreachable.git"), cwd=self.a.home / "sync")
        with self.assertRaises(S.SyncError) as ctx:
            self.a.sync()
        self.assertIn("nothing changed", str(ctx.exception))
        self.assertEqual(self.a.titles(), before)                    # all 30 still there
        git("remote", "set-url", "origin", self.url, cwd=self.a.home / "sync")
        self.a.sync()                                                # and it recovers once online
        self.assertEqual(self.a.titles(), before)
        self.b.sync()
        self.assertEqual(self.b.titles(), before)

    def test_a_missing_branch_with_an_old_base_deletes_nothing(self):
        self._notes(self.a, 30)
        self.a.sync()
        git("branch", "-D", S.BRANCH, cwd=self.remote)               # GitHub's copy is gone, our base remains
        self.a.sync()
        self.assertEqual(len(self.a.titles()), 30)
        self.b.sync()
        self.assertEqual(len(self.b.titles()), 30)                   # re-uploaded

    def test_an_unreadable_copy_on_github_is_refused(self):
        self._notes(self.a, 12)
        self.a.sync()
        work = self.root / "vandal"
        git("clone", "-b", S.BRANCH, self.url, str(work))
        (work / S.FILE).write_text("{not json", encoding="utf-8")
        git("-c", "user.name=x", "-c", "user.email=x@x", "commit", "-am", "broken", cwd=work)
        git("push", "origin", S.BRANCH, cwd=work)
        with self.assertRaises(S.SyncError):
            self.a.sync()
        self.assertEqual(len(self.a.titles()), 12)

    def test_mass_deletion_needs_permission(self):
        self._notes(self.a, 30)
        self.a.sync()
        self.b.sync()
        with self.b.vault() as v:
            for nid in [r[0] for r in v.db.execute("SELECT id FROM nodes LIMIT 20")]:
                v.forget(nid)
        self.b.sync(allow_deletions=True)                            # b chose this: its own deletions go up
        with self.assertRaises(S.SyncError) as ctx:
            self.a.sync()                                            # a would lose 20 of 30: stop and ask
        self.assertIn("--allow-deletions", str(ctx.exception))
        self.assertEqual(len(self.a.titles()), 30)
        self.assertEqual(self.a.sync(dry_run=True)["pulled"]["removed"], 20)   # status still reports it
        self.a.sync(allow_deletions=True)
        self.assertEqual(len(self.a.titles()), 10)

    # --- the upload side, and other data-safety nets --------------------------------------
    def test_mass_removal_from_github_needs_permission(self):
        self._notes(self.a, 30)
        self.a.sync()
        self.b.sync()
        with self.b.vault() as v:
            for nid in [r[0] for r in v.db.execute("SELECT id FROM nodes LIMIT 20")]:
                v.forget(nid)
        os.environ["MOONSTEM_SYNC_DIR"] = str(self.b.home / "sync")
        with self.b.vault() as v:
            with self.assertRaises(S.SyncError) as ctx:
                S.run(v, h=self.b.home)
            self.assertFalse(v.db.in_transaction)                    # rolled back, nothing left open
        self.assertIn("--allow-deletions", str(ctx.exception))
        self.assertEqual(len(self.b.titles()), 10)                   # nothing changed here...
        self.assertEqual(self.b.sync(dry_run=True)["pushed"]["removed"], 20)
        self.a.sync()
        self.assertEqual(len(self.a.titles()), 30)                   # ...and GitHub still has all 30

    def test_an_empty_local_memory_is_not_uploaded(self):
        self._notes(self.a, 30)
        self.a.sync()
        with self.a.vault() as v:
            with v.db:
                v.db.execute("DELETE FROM nodes")
        with self.assertRaises(S.SyncError) as ctx:
            self.a.sync()
        self.assertIn("empty", str(ctx.exception))
        self.b.sync()
        self.assertEqual(len(self.b.titles()), 30)                   # GitHub is intact

    def test_a_new_computer_with_an_empty_memory_may_still_download(self):
        self._notes(self.a, 12)
        self.a.sync()
        self.b.sync()
        self.assertEqual(len(self.b.titles()), 12)

    def test_background_sync_never_creates_a_database(self):
        os.environ["MOONSTEM_DB"] = str(self.root / "nowhere" / "m.db")
        self.assertEqual(S._run_with_new_vault(self.a.home), "no memory file yet")
        self.assertFalse((self.root / "nowhere").exists())

    def test_a_damaged_copy_on_github_is_refused(self):
        import json
        self._notes(self.a, 12)
        self.a.sync()
        work = self.root / "vandal"
        git("clone", "-b", S.BRANCH, self.url, str(work))
        data = json.loads((work / S.FILE).read_text(encoding="utf-8"))
        data["edges"] = None
        (work / S.FILE).write_text(json.dumps(data), encoding="utf-8")
        git("-c", "user.name=x", "-c", "user.email=x@x", "commit", "-am", "damaged", cwd=work)
        git("push", "origin", S.BRANCH, cwd=work)
        with self.assertRaises(S.SyncError):
            self.a.sync()
        self.assertEqual(len(self.a.titles()), 12)

    def test_save_made_during_a_sync_is_not_overwritten(self):
        import sqlite3
        self._notes(self.a, 3)
        self.a.sync()
        outcome = {}
        real_merge = S.merge

        def merge_while_someone_saves(*args, **kw):
            other = sqlite3.connect(str(self.a.db), timeout=0.2)    # another program saving mid-sync
            try:
                other.execute("UPDATE nodes SET body = 'saved meanwhile'")
                other.commit()
                outcome["saved"] = True
            except sqlite3.OperationalError:
                outcome["saved"] = False                            # it has to wait: the sync holds the write lock
            finally:
                other.close()
            return real_merge(*args, **kw)
        S.merge = merge_while_someone_saves
        try:
            self.a.sync()
        finally:
            S.merge = real_merge
        self.assertFalse(outcome["saved"])

    def test_setup_sets_a_stale_base_aside(self):
        home = self.root / "c"
        home.mkdir()
        (home / "sync-base.json").write_text("{}", encoding="utf-8")
        (home / "sync-base.json.old").write_text("older", encoding="utf-8")
        os.environ["MOONSTEM_SYNC_DIR"] = str(home / "sync")
        S.setup(self.url, h=home)
        self.assertFalse((home / "sync-base.json").exists())
        self.assertEqual((home / "sync-base.json.old").read_text(encoding="utf-8"), "{}")

    def test_a_base_from_another_repo_is_ignored(self):
        import json
        with self.a.vault() as v:
            n = v.remember("Old", "x", space="habits")
            v.remember("Keep", "y", space="habits")
        self.a.sync()
        self.b.sync()
        with self.b.vault() as v:
            v.forget(n.id)
        self.b.sync()
        base = self.a.home / "sync-base.json"
        data = json.loads(base.read_text(encoding="utf-8"))
        self.assertEqual(data["url"], self.url)                      # the base remembers its repo
        data["url"] = "https://example.invalid/other.git"
        base.write_text(json.dumps(data), encoding="utf-8")
        self.a.sync()                                                # base ignored: a pure union, nothing deleted
        self.assertEqual(self.a.titles(), ["Keep", "Old"])

    def test_a_slow_sync_keeps_its_lock_and_never_deletes_anothers(self):
        home = self.root / "lockhome"
        with S._Lock(home) as lock:
            old = time.time() - S.LOCK_STALE + 60
            os.utime(lock.path, (old, old))
            lock.touch()
            self.assertGreater(lock.path.stat().st_mtime, old + 30)  # refreshed
            self.assertEqual(lock.path.read_text().split()[0], str(os.getpid()))
            lock.path.write_text("999999 0")                         # someone else took over (we looked stale)
        self.assertTrue(lock.path.exists())                          # not ours any more: left alone
        self.assertGreaterEqual(S.LOCK_STALE, 1800)

    def test_sync_does_not_make_notes_undoable_by_claude(self):
        from moonstem import MoonstemError
        with self.a.vault() as v:
            n = v.remember("Plan", "v1", space="habits")
        self.a.sync()
        self.b.sync()
        with Vault(self.a.db, seed=False) as v:
            v.update(n.id, body="v2 from this session")              # this session saved something...
            v.update(n.id, body="v2b from this session")
            time.sleep(1.1)
            with self.b.vault() as vb:
                vb.update(n.id, body="v3 from B")
            self.b.sync()
            os.environ["MOONSTEM_SYNC_DIR"] = str(self.a.home / "sync")
            S.run(v, h=self.a.home)                                  # ...then sync brings B's newer version in
            self.assertEqual(v.get(n.id).body, "v3 from B")
            with self.assertRaises(MoonstemError):
                v.undo(session_only=True)
            self.assertEqual(v.get(n.id).body, "v3 from B")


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
