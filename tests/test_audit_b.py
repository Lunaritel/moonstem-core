"""v0.1.2 (audit PR B, 2026-12-03): correctness bugs found by the full audit. Each test failed before its fix.

Always temp files, never ~/.moonstem.  Run with:  python -m unittest tests.test_audit_b -v
"""
import json
import os
import struct
import tempfile
import time
import unittest
from pathlib import Path

from moonstem import Vault
from moonstem import recall as R
from moonstem import sessions as S

from tests.test_clusters import fill
import tests.test_update as TU
from tests.test_update import git


class TempDB(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "m.db"
        self.v = Vault(self.db)

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()


class LearnFromUseTest(TempDB):
    def test_each_pair_is_strengthened_once(self):
        ids = [self.v.remember(f"Note {c}", f"about topic {c}", space="habits").id for c in "abcd"]
        self.v.recaller.last = {"at": time.time(), "ids": set(ids), "used": set()}
        for i in ids + [ids[0], ids[1]]:                 # open all four, then two of them again
            self.v.recaller.note_used(i)
        rows = self.v.db.execute("SELECT uses, strength FROM associations").fetchall()
        self.assertEqual(len(rows), 6)                   # every pair of 4 notes, once
        self.assertEqual({r[0] for r in rows}, {1})      # was up to uses=5 before the fix
        self.assertEqual({round(r[1], 3) for r in rows}, {R.ASSOC_STEP})


class MeaningCacheTest(TempDB):
    def _vec(self, nid, rowid):
        # explicit row numbers: the bug is SQLite handing a deleted row's number to the next vector
        self.v.db.execute("DELETE FROM embeddings WHERE node_id = ? OR rowid = ?", (nid, rowid))
        self.v.db.execute("INSERT INTO embeddings(rowid, node_id, model, text_hash, vec) VALUES (?, ?, 'test', ?, ?)",
                          (rowid, nid, nid, struct.pack("<256e", *([0.0625] * 256))))

    def test_delete_then_add_is_noticed(self):
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest("needs numpy")
        a = self.v.remember("Alpha", "first", space="habits").id
        b = self.v.remember("Beta", "second", space="habits").id
        self.v.db.execute("DELETE FROM embeddings")
        self._vec(a, 1)
        self._vec(b, 2)
        self.v.db.commit()
        ids, _ = self.v.recaller._matrix("real")
        self.assertEqual(set(ids), {a, b})
        self.v.forget(b)                                 # the newest vector goes...
        c = self.v.remember("Gamma", "third", space="habits").id
        self._vec(c, 2)                                  # ...and a new one gets its row number
        self.v.db.commit()
        ids, _ = self.v.recaller._matrix("real")
        self.assertEqual(set(ids), {a, c})               # was still {a, b} before the fix


class StopHookBatchTest(unittest.TestCase):
    def test_remember_many_counts_as_a_save(self):
        from moonstem.stophook import decide
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "t.jsonl"
            lines = [
                {"type": "user", "message": {"content": "Here are some facts about my school schedule and my gym days"}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "mcp__moonstem__memory_remember_many",
                                                               "input": {"notes": [{"title": "Gym days"}, {"title": "School schedule"}]}}]}},
            ]
            p.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
            out = decide({"transcript_path": str(p)})
        self.assertIn("systemMessage", out)              # was a "please save" nudge before the fix
        self.assertIn("Gym days", out["systemMessage"])


class UpdatePipRetryTest(unittest.TestCase):
    # borrow the update tests' fake "GitHub" (without re-running their tests)
    setUp, tearDown = TU.UpdateTest.setUp, TU.UpdateTest.tearDown

    def test_failed_install_is_retried_next_time(self):
        from moonstem import update as U
        (self.other / "pyproject.toml").write_text("[project]\nname='x'\n")
        git("add", ".", cwd=self.other)
        git("commit", "-m", "deps", cwd=self.other)
        git("push", "origin", "main", cwd=self.other)

        def broken(root):
            raise U.UpdateError("pip install failed: offline")
        U._pip = broken
        with self.assertRaises(U.UpdateError):
            U.run(root=self.root, h=self.h)
        U._pip = lambda root: self.pips.append(root)
        r = U.run(root=self.root, h=self.h)              # was "up-to-date" with no install before the fix
        self.assertTrue(r.get("reinstalled"))
        self.assertEqual(len(self.pips), 1)
        self.assertFalse(U.state(self.h).get("pip_pending"))

    def test_install_keeps_the_optional_parts(self):
        import importlib.util
        from moonstem import update as U
        calls = []

        class Done:
            returncode, stdout, stderr = 0, "", ""
        real_run = U.subprocess.run
        U.subprocess.run = lambda args, **kw: calls.append(args) or Done()
        try:
            self._pip(self.root)                         # the real _pip (setUp swapped in a fake)
        finally:
            U.subprocess.run = real_run
        target = calls[0][calls[0].index("-e") + 1]
        if importlib.util.find_spec("mcp"):
            self.assertIn("mcp", target)                 # was a bare path (extras dropped) before the fix


class StudioStampTest(TempDB):
    def test_synced_edit_with_an_older_time_changes_the_stamp(self):
        from moonstem.studio.api import StudioApi
        a = self.v.remember("Old note", "v1", space="habits").id
        self.v.remember("Newest note", "edited later", space="habits")
        api = StudioApi(self.db)
        try:
            before = api.stamp("real")
            # what sync does: the other computer's text, version and (older) time
            self.v.db.execute("UPDATE nodes SET title = 'Old note (edited elsewhere)', version = version + 1, "
                              "updated = updated - 3600 WHERE id = ?", (a,))
            self.v.db.commit()
            self.assertNotEqual(api.stamp("real"), before)   # unchanged before the fix
        finally:
            api.close()

    def test_snapshot_cannot_be_broken_out_of(self):
        from moonstem.studio.api import snapshot_html
        self.v.remember("Web clipping", "</script><img src=x onerror=alert(1)>", space="habits")
        self.v.db.commit()
        out = snapshot_html(self.db, "real", Path(self.tmp.name) / "snap" / "index.html")
        html = out.read_text(encoding="utf-8")
        self.assertNotIn("</script><img", html)
        self.assertEqual(html.count("</script>"), Path(__file__).resolve().parents[1].joinpath(
            "moonstem/studio/web/index.html").read_text(encoding="utf-8").count("</script>") + 1)


class SimilarityAfterUndoTest(TempDB):
    def test_cache_follows_the_text_not_the_version(self):
        n = self.v.remember("Practice log", "nothing yet", space="hobbies").id
        self.v.update(n, body="spaceship rocket orbit launch")
        self.v.undo()
        self.v.update(n, body="violin cello orchestra bow")    # same version number and title as before
        words = set(self.v.sim.vector(self.v._row(n)))
        self.assertTrue(any(w.startswith("violin") for w in words))
        self.assertFalse(any(w.startswith("spaceship") for w in words))   # stale before the fix


class MergeKeepsLinksTest(TempDB):
    def test_merge_survives_the_next_edit_of_a_linking_note(self):
        keep = self.v.remember("Mercury planet", "closest to the sun", space="school").id
        drop = self.v.remember("Planet Mercury", "small and hot", space="school").id
        c = self.v.remember("Solar system notes", "Start with [[Planet Mercury|the first planet]].", space="school").id
        self.v.merge(keep, drop)
        self.assertIn("[[Mercury planet|the first planet]]", self.v._row(c)["body"])
        self.v.update(c, summary="planets in order")     # used to bring a "Planet Mercury" placeholder back
        titles = {r[0] for r in self.v.db.execute("SELECT title FROM nodes")}
        self.assertNotIn("Planet Mercury", titles)
        self.v.undo()
        self.v.undo()                                    # undoing the merge restores the linking note's text
        self.assertIn("[[Planet Mercury|the first planet]]", self.v._row(c)["body"])


class ForgetUndoTest(TempDB):
    def test_undo_brings_back_ties_and_trail(self):
        a = self.v.remember("Guitar", "practice", space="hobbies").id
        b = self.v.remember("Music theory", "fifths", space="hobbies").id
        self.v.reinforce([a, b])
        sess = S.ensure(self.v.db, "abc", project="P", started=1, ended=2)
        S.add_events(self.v.db, sess, [(a, S.OPENED)], 1)
        self.v.db.commit()
        self.v.forget(a)
        self.v.undo()
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM associations").fetchone()[0], 1)
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM session_events WHERE node_id = ? AND kind = ?",
                                           (a, S.OPENED)).fetchone()[0], 1)   # both 0 before the fix


class SemanticOffTest(unittest.TestCase):
    def test_running_program_notices_meaning_search_was_turned_off(self):
        from moonstem import semantic
        saved = (semantic._cached, semantic.installed)
        try:
            semantic._cached, semantic.installed = object(), lambda folder=None: False
            self.assertIsNone(semantic.get_embedder())  # kept the old embedder before the fix
        finally:
            semantic._cached, semantic.installed = saved

    def test_disable_with_a_model_file_in_use_does_not_crash(self):
        from moonstem import semantic, semantic_cli
        with tempfile.TemporaryDirectory() as tmp:
            saved = {k: os.environ.get(k) for k in ("MOONSTEM_MODELS", "MOONSTEM_DB")}
            os.environ.update(MOONSTEM_MODELS=str(Path(tmp) / "models"), MOONSTEM_DB=str(Path(tmp) / "m.db"))
            try:
                folder = semantic.model_dir()
                folder.mkdir(parents=True)
                for f in semantic.FILES:
                    (folder / f).write_bytes(b"x")
                held = open(folder / list(semantic.FILES)[-1], "rb")       # Windows: an open file can't be deleted
                try:
                    self.assertEqual(semantic_cli.main(["disable"]), 0)
                finally:
                    held.close()
                self.assertFalse(semantic.installed())   # whatever is left, meaning search counts as off
            finally:
                for k, v in saved.items():
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


class KeptSectionNamesTest(TempDB):
    def test_given_name_comes_back_after_the_universe_shrinks_and_grows(self):
        from moonstem import clusters as C
        fill(self.v, per_topic=10)                       # 40 notes in 4 topics
        self.v.consolidate("real")
        cid, size = self.v.db.execute("SELECT id, size FROM clusters WHERE level = 1 ORDER BY size DESC").fetchone()
        self.v.rename_cluster(cid, "My favourite section")
        members = [r[0] for r in self.v.db.execute("SELECT node_id FROM memberships WHERE cluster_id = ?", (cid,))]
        others = [r[0] for r in self.v.db.execute("SELECT id FROM nodes WHERE id NOT IN (%s)" % ",".join("?" * len(members)), members)]
        gone = []
        for nid in others[: len(others) + len(members) - C.MIN_NOTES + 1]:   # drop just under MIN_NOTES
            gone.append(self.v._row(nid))
            self.v.forget(nid)
        self.v.consolidate("real")
        self.v.consolidate("real")                       # sorting again while small must not lose it
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM clusters").fetchone()[0], 0)
        for row in gone:                                 # the universe grows back
            self.v.remember(row["title"], row["body"], space=row["space"])
        self.v.consolidate("real")
        names = {r[0] for r in self.v.db.execute("SELECT name FROM clusters")}
        self.assertIn("My favourite section", names)     # wiped before the fix


class AnyScriptTest(TempDB):
    def test_non_english_words_are_searchable(self):
        self.v.remember("東京 旅行", "春に東京へ行く", space="hobbies")
        self.v.remember("Café résumé", "Rédiger un résumé", space="projects")
        self.assertIn("東京", self.v.context("東京"))      # empty query before the fix
        self.assertIn("Café résumé", self.v.context("résumé"))


if __name__ == "__main__":
    unittest.main()
