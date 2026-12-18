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


    def _remote_head(self):
        return subprocess.run(["git", "--git-dir", str(self.remote), "rev-parse", "--verify", "-q", S.BRANCH],
                              capture_output=True, text=True).stdout.strip()

    def test_pull_only_downloads_but_never_uploads(self):
        with self.a.vault() as v:
            v.remember("Car", "Honda Civic.", space="habits")
        self.a.sync()
        c = Machine.__new__(Machine)
        c.home = self.root / "c"
        c.home.mkdir()
        c.db = c.home / "m.db"
        os.environ["MOONSTEM_SYNC_DIR"] = str(c.home / "sync")
        self.assertTrue(S.setup(self.url, pull_only=True, h=c.home)["pull_only"])
        head = self._remote_head()
        r = c.sync()
        self.assertTrue(r["pull_only"])
        self.assertEqual(c.titles(), ["Car"])
        with c.vault() as v:                                 # even a note made on the copy stays there
            v.remember("Local only", "Never uploaded.", space="habits")
        r = c.sync()
        self.assertNotIn("pushed_now", r)
        self.assertEqual(r["pushed"], {"added": 0, "changed": 0, "removed": 0})
        self.assertEqual(self._remote_head(), head)          # GitHub's copy is untouched
        with self.a.vault() as v:                            # and changes from the real computers still arrive
            v.remember("Gym", "Tuesdays.", space="habits")
        self.a.sync()
        c.sync()
        self.assertIn("Gym", c.titles())
        self.assertNotIn("Local only", self.a.titles())

    def test_pull_only_still_stops_a_mass_deletion_here(self):
        self._notes(self.a, 30)
        self.a.sync()
        c = Machine.__new__(Machine)
        c.home = self.root / "c"
        c.home.mkdir()
        c.db = c.home / "m.db"
        os.environ["MOONSTEM_SYNC_DIR"] = str(c.home / "sync")
        S.setup(self.url, pull_only=True, h=c.home)
        c.sync()
        with self.a.vault() as v:
            for nid in [r[0] for r in v.db.execute("SELECT id FROM nodes LIMIT 20")]:
                v.forget(nid)
        self.a.sync(allow_deletions=True)
        with self.assertRaises(S.SyncError) as ctx:
            c.sync()                                         # the copy would lose 20 of 30: stop and ask
        self.assertIn("--allow-deletions", str(ctx.exception))
        self.assertEqual(len(c.titles()), 30)
        c.sync(allow_deletions=True)
        self.assertEqual(len(c.titles()), 10)

    def test_pull_only_with_nothing_on_github_yet(self):
        c = Machine.__new__(Machine)
        c.home = self.root / "c"
        c.home.mkdir()
        c.db = c.home / "m.db"
        os.environ["MOONSTEM_SYNC_DIR"] = str(c.home / "sync")
        S.setup(self.url, pull_only=True, h=c.home)
        with c.vault() as v:
            v.remember("Local only", "Never uploaded.", space="habits")
        r = c.sync()
        self.assertNotIn("pushed_now", r)
        self.assertEqual(self._remote_head(), "")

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


class SoonTest(unittest.TestCase):
    """Sync soon after a save: marker, debounce, minimum gap, retry. spawn_background is mocked."""
    def setUp(self):
        from unittest import mock
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._saved = {k: os.environ.get(k) for k in ("MOONSTEM_BACKUP_DIR", "MOONSTEM_SYNC_DIR", "MOONSTEM_DB")}
        os.environ["MOONSTEM_BACKUP_DIR"] = str(self.root / "backups")
        self.remote = self.root / "remote.git"
        git("init", "--bare", "-b", S.BRANCH, str(self.remote))
        self.m = Machine(self.root, "a", str(self.remote))
        os.environ["MOONSTEM_DB"] = str(self.m.db)
        patch = mock.patch.object(S, "spawn_background")
        self.spawn = patch.start()
        self.addCleanup(patch.stop)
        self.w = S.SoonWatcher(self.m.db, self.m.home)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def save(self, title="N"):
        with self.m.vault() as v:
            return v.remember(title, "Body text.", space="habits")

    def mark(self):
        with Vault(self.m.db, seed=False) as v:
            return S.change_mark(v.db)

    def test_every_kind_of_change_moves_the_marker(self):
        a = self.save("A")
        seen = [self.mark()]
        def step(fn):
            with self.m.vault() as v:
                fn(v)
            seen.append(self.mark())
        b = self.save("B")
        seen.append(self.mark())
        step(lambda v: v.update(a.id, body="changed"))
        step(lambda v: v.link(a.id, b.id))
        step(lambda v: v.undo())                                   # undo of the link
        step(lambda v: v.undo())                                   # undo of the edit
        step(lambda v: v.forget(b.id))
        self.assertEqual(len(set(seen)), len(seen))

    def test_merge_universe_space_and_section_changes_move_the_marker(self):
        a, b = self.save("Apple pie recipe"), self.save("Apple pie baking")
        before = self.mark()
        with self.m.vault() as v:
            v.merge(a.id, b.id)
        after_merge = self.mark()
        with self.m.vault() as v:
            v.create_universe("Dreamland", "fiction", "a world")
        after_universe = self.mark()
        with self.m.vault() as v:
            for i in range(16):
                for topic, other in (("guitar chords strings", "music"), ("python code functions", "programming")):
                    v.remember(f"{topic} {i}", f"{topic} practice {other} lesson {i}", space="hobbies")
            v.consolidate()
            top = v.db.execute("SELECT id FROM clusters ORDER BY level, id LIMIT 1").fetchone()
            self.assertIsNotNone(top)
        before_rename = self.mark()
        with self.m.vault() as v:
            v.rename_cluster(top[0], "My section")
        self.assertNotEqual(self.mark(), before_rename)
        self.assertEqual(len({before, after_merge, after_universe}), 3)

    def test_derived_data_alone_does_not_move_the_marker(self):
        self.save("A")
        self.save("B")
        before = self.mark()
        with self.m.vault() as v:
            v.consolidate()
            v.refresh_embeddings()
        self.assertEqual(self.mark(), before)

    def test_a_missing_database_is_never_created_and_never_spawns(self):
        w = S.SoonWatcher(self.root / "gone" / "m.db", self.m.home)
        self.assertFalse(w.check(1000))
        self.assertFalse(w.check(9000))
        self.assertFalse((self.root / "gone").exists())
        self.spawn.assert_not_called()

    def test_a_crash_is_recorded_and_the_retry_gate_engages(self):
        from unittest import mock
        self.save()
        with mock.patch.object(S, "_fetch", side_effect=OSError("disk exploded")):
            with self.assertRaises(OSError):
                self.m.sync()
        st = S.state(self.m.home)
        self.assertIn("disk exploded", st["last_error"])
        self.assertEqual(st["fail_count"], 1)
        self.assertEqual(S.auto(self.m.home), "recent")             # just failed: not retried yet
        self.w.check(1000)
        self.assertFalse(self.w.check(9000))                        # the watcher waits too
        self.spawn.assert_not_called()

    def test_cli_run_prints_a_short_error_for_a_crash(self):
        from unittest import mock
        import io
        err = io.StringIO()
        with mock.patch.object(S, "_fetch", side_effect=OSError("disk exploded")), \
                mock.patch("sys.stderr", err), mock.patch("moonstem.vault.Vault", lambda *a, **k: Vault(self.m.db, seed=False)):
            self.assertEqual(S.main(["run"]), 1)
        self.assertIn("disk exploded", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_a_stale_lock_is_recorded_but_a_fresh_one_stays_quiet(self):
        lock = self.m.home / "sync.lock"
        lock.write_text(f"{os.getpid()} {time.time()}")
        with self.assertRaises(S.LockBusy):
            self.m.sync()
        self.assertFalse(S.state(self.m.home).get("last_error"))    # fresh: quiet
        old = time.time() - S.LOCK_STALE - 60                       # old, owner (this test) alive
        os.utime(lock, (old, old))
        with self.assertRaises(S.LockBusy):
            self.m.sync()
        st = S.state(self.m.home)
        self.assertIn("may be stuck", st["last_error"])
        self.assertEqual(st["fail_count"], 1)

    def test_backoff_doubles_up_to_the_hourly_interval(self):
        base = {"last_run": 1, "last_attempt": 2, "last_error": "x"}
        got = [S.retry_interval({**base, "fail_count": n}) for n in (1, 2, 3, 4, 5, 6, 50)]
        self.assertEqual(got, [300, 600, 1200, 2400, S.AUTO_EVERY, S.AUTO_EVERY, S.AUTO_EVERY])
        self.assertEqual(S.retry_interval({"last_run": 5, "last_attempt": 2, "fail_count": 3}), S.AUTO_EVERY)

    def test_auto_and_watcher_use_the_backoff_and_success_resets_it(self):
        from unittest import mock
        now = time.time()
        S._save_state(self.m.home, last_run=now - 9999, last_attempt=now - 400, last_error="dns", fail_count=2)
        with mock.patch.object(S, "_run_with_new_vault", return_value="ran"):
            self.assertEqual(S.auto(self.m.home), "recent")          # 2nd failure: wait 600 s
            S._save_state(self.m.home, last_attempt=now - 700)
            self.assertEqual(S.auto(self.m.home), "ran")
        self.save()
        S._save_state(self.m.home, last_attempt=time.time() - 400)
        self.w.check(1000)
        self.assertFalse(self.w.check(9000))                         # same rule in the watcher
        S._save_state(self.m.home, last_attempt=time.time() - 700)
        self.assertTrue(self.w.check(20000))
        self.m.sync()
        self.assertEqual(S.state(self.m.home)["fail_count"], 0)

    def test_read_only_uri_handles_unc_spaces_and_odd_characters(self):
        import sqlite3
        if os.name == "nt":
            self.assertEqual(S._ro_uri("\\\\srv\\share\\My Notes\\a&b#c?.db"),
                             "file:////srv/share/My%20Notes/a%26b%23c%3F.db?mode=ro")
            self.assertEqual(S._ro_uri("C:\\Users\\Me Too\\m.db"), "file:///C:/Users/Me%20Too/m.db?mode=ro")
        self.assertEqual(S._ro_uri("//srv/share/x y.db"), "file:////srv/share/x%20y.db?mode=ro")
        odd = self.root / "a b&c#d"
        odd.mkdir()
        with Vault(odd / "m.db", seed=False):
            pass
        conn = sqlite3.connect(S._ro_uri(odd / "m.db"), uri=True)
        conn.close()

    def test_a_damaged_fail_count_never_raises(self):
        base = {"last_run": 1, "last_attempt": 2, "last_error": "x"}
        for bad in ("many", float("inf"), -4, None, [1], 1e300):
            self.assertGreaterEqual(S.retry_interval({**base, "fail_count": bad}), S.RETRY_EVERY)
        S._save_state(self.m.home, fail_count="many")
        S._note_failure(self.m.home, "boom")
        self.assertEqual(S.state(self.m.home)["fail_count"], 1)

    def test_recording_a_failure_never_raises(self):
        from unittest import mock
        with mock.patch.object(S, "_save_state", side_effect=OSError("read-only disk")):
            S._note_failure(self.m.home, "boom")

    def test_cli_run_records_a_failure_to_open_the_memory(self):
        from unittest import mock
        with mock.patch("moonstem.vault.Vault", side_effect=RuntimeError("cannot open")), \
                mock.patch("sys.stderr"):
            self.assertEqual(S.main(["run"]), 1)
        st = S.state(self.m.home)
        self.assertIn("cannot open", st["last_error"])
        self.assertEqual(st["fail_count"], 1)

    def test_a_section_name_pulled_in_by_the_rebuild_counts_as_synced(self):
        from unittest import mock
        other = Machine(self.root, "b", str(self.remote))
        with other.vault() as v:
            v.remember("From b", "x", space="habits")
        other.sync()
        os.environ["MOONSTEM_SYNC_DIR"] = str(self.m.home / "sync")
        def rebuild_changes_a_section_name(vault, merged):
            vault.db.execute("INSERT INTO universes(name, kind, description, created) VALUES ('Pulled', 'fiction', '', 1)")
            vault.db.commit()
        with mock.patch.object(S, "rebuild", rebuild_changes_a_section_name):
            self.m.sync()
        self.assertEqual(S.state(self.m.home)["synced_mark"], self.mark())
        self.assertFalse(self.w.check(1000) or self.w.check(9000))

    def test_a_save_during_the_rebuild_is_not_counted_as_synced(self):
        from unittest import mock
        other = Machine(self.root, "b", str(self.remote))
        with other.vault() as v:
            v.remember("From b", "x", space="habits")
        other.sync()
        os.environ["MOONSTEM_SYNC_DIR"] = str(self.m.home / "sync")
        def rebuild_while_user_saves(vault, merged):
            vault.db.execute("INSERT INTO history(at, op, node_id, data, batch, session) VALUES (1, 'create', 'zz', '{}', 99999, 's')")
            vault.db.commit()
        with mock.patch.object(S, "rebuild", rebuild_while_user_saves):
            self.m.sync()
        self.assertNotEqual(S.state(self.m.home)["synced_mark"], self.mark())

    def test_daemon_watch_calls_the_watcher_each_tick(self):
        import threading
        from types import SimpleNamespace
        from unittest import mock
        from moonstem import daemon
        service = SimpleNamespace(last=0, stamp=daemon.code_stamp(), vault=SimpleNamespace(path=self.m.db),
                                  lock=threading.Lock(), shutdown=mock.Mock())
        watcher = mock.Mock()
        with mock.patch.object(S, "SoonWatcher", return_value=watcher) as cls, \
                mock.patch.object(daemon, "CHECK_EVERY", 0), mock.patch("moonstem.backup.daily"), \
                mock.patch.object(daemon, "_daily_sessions"), mock.patch("moonstem.update.spawn_background"):
            daemon._watch(service)                                   # idle: one tick, then it quits
        cls.assert_called_once_with(self.m.db)
        watcher.check.assert_called_once_with()
        service.shutdown.assert_called_once()

    def test_debounce_min_gap_and_no_loop(self):
        self.save()
        self.assertFalse(self.w.check(1000))                       # first look: the quiet period starts
        self.assertFalse(self.w.check(1000 + S.SOON_QUIET - 1))
        self.assertTrue(self.w.check(1000 + S.SOON_QUIET))
        self.spawn.assert_called_once_with("run")
        self.assertFalse(self.w.check(1000 + S.SOON_QUIET + 10))   # min gap
        self.assertFalse(self.w.check(1000 + S.SOON_QUIET + S.SOON_MIN_GAP - 1))
        self.assertTrue(self.w.check(1000 + S.SOON_QUIET + S.SOON_MIN_GAP))
        self.m.sync()                                              # a real sync records its mark, after its own writes
        self.spawn.reset_mock()
        for t in (5000, 6000, 9000):
            self.assertFalse(self.w.check(t))
        self.spawn.assert_not_called()

    def test_new_save_restarts_the_quiet_period(self):
        self.save("A")
        self.w.check(1000)
        self.save("B")
        self.assertFalse(self.w.check(1000 + S.SOON_QUIET))        # changed again: wait again
        self.assertTrue(self.w.check(1000 + 2 * S.SOON_QUIET))

    def test_sync_importing_notes_does_not_retrigger(self):
        other = Machine(self.root, "b", str(self.remote))
        with other.vault() as v:
            v.remember("From b", "x", space="habits")
        other.sync()
        os.environ["MOONSTEM_SYNC_DIR"] = str(self.m.home / "sync")
        self.m.sync()                                              # imports the note
        self.assertFalse(self.w.check(1000))
        self.assertFalse(self.w.check(9000))
        self.spawn.assert_not_called()

    def test_pull_only_and_not_configured_never_trigger(self):
        self.save()
        S._save_state(self.m.home, pull_only=True)
        self.assertFalse(self.w.check(1000))
        self.assertFalse(self.w.check(9000))
        other = S.SoonWatcher(self.m.db, self.root / "nowhere")
        os.environ["MOONSTEM_SYNC_DIR"] = str(self.root / "nowhere" / "sync")
        self.assertFalse(other.check(1000))
        self.assertFalse(other.check(9000))
        self.spawn.assert_not_called()

    def test_failed_attempt_waits_for_the_retry_interval(self):
        self.save()
        S._save_state(self.m.home, last_run=time.time() - 9999, last_attempt=time.time() - 10, last_error="no network")
        self.w.check(time.time())
        self.assertFalse(self.w.check(time.time() + SOON_Q))
        self.spawn.assert_not_called()
        S._save_state(self.m.home, last_attempt=time.time() - S.RETRY_EVERY - 1)
        self.assertTrue(self.w.check(time.time() + SOON_Q))

    def test_a_running_sync_blocks_spawning(self):
        self.save()
        (self.m.home / "sync.lock").write_text(f"{os.getpid()} {time.time()}")
        self.w.check(1000)
        self.assertFalse(self.w.check(9000))
        self.spawn.assert_not_called()

    def test_a_busy_lock_is_not_recorded_as_a_failure(self):
        self.save()
        (self.m.home / "sync.lock").write_text(f"{os.getpid()} {time.time()}")
        with self.assertRaises(S.LockBusy):
            self.m.sync()
        self.assertFalse(S.state(self.m.home).get("last_error"))
        self.assertEqual(S._run_with_new_vault(self.m.home), "another sync is already running")
        self.assertFalse(S.state(self.m.home).get("last_error"))

    def test_auto_retries_sooner_after_a_failure(self):
        from unittest import mock
        now = time.time()
        with mock.patch.object(S, "_run_with_new_vault", return_value="ran") as run:
            S._save_state(self.m.home, last_run=now - 4000, last_attempt=now - 400, last_error="dns", fail_count=1)
            self.assertEqual(S.auto(self.m.home), "ran")           # failed 400 s ago: retry (> 300)
            S._save_state(self.m.home, last_attempt=now - 100)
            self.assertEqual(S.auto(self.m.home), "recent")
            S._save_state(self.m.home, last_run=now - 400, last_attempt=now - 400, last_error=None)
            self.assertEqual(S.auto(self.m.home), "recent")        # a success 400 s ago: normal interval
            self.assertEqual(run.call_count, 1)

    def test_not_configured_does_nothing(self):
        os.environ["MOONSTEM_SYNC_DIR"] = str(self.root / "nowhere" / "sync")
        self.assertEqual(S.auto(self.root / "nowhere"), "not set up")


SOON_Q = S.SOON_QUIET + S.SOON_MIN_GAP + 1


if __name__ == "__main__":
    unittest.main()
