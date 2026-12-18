"""Self-update: fast-forward the code checkout from "GitHub" (a local bare repo stands in for it)."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from moonstem import update as U

GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull}


def git(*args, cwd):
    r = subprocess.run(["git", *args], cwd=str(cwd), env=GIT_ENV, capture_output=True, text=True)
    assert r.returncode == 0, (args, r.stderr)
    return r.stdout.strip()


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.remote, self.root, self.other, self.h = t / "remote.git", t / "install", t / "other", t / "home"
        git("init", "--bare", "-b", "main", str(self.remote), cwd=t)
        git("clone", str(self.remote), str(self.other), cwd=t)
        git("checkout", "-b", "main", cwd=self.other)
        (self.other / "a.txt").write_text("one")
        git("add", ".", cwd=self.other)
        git("commit", "-m", "first", cwd=self.other)
        git("push", "origin", "main", cwd=self.other)
        git("clone", str(self.remote), str(self.root), cwd=t)           # the computer being updated
        self.pips = []
        self._pip, U._pip = U._pip, lambda root: self.pips.append(root)
        self._trusted, U.trusted_origin = U.trusted_origin, lambda url: True   # a local stand-in for GitHub
        self._env = {k: os.environ.get(k) for k in ("MOONSTEM_NO_AUTO_UPDATE",)}
        os.environ.pop("MOONSTEM_NO_AUTO_UPDATE", None)
        os.environ.update({k: v for k, v in GIT_ENV.items() if k.startswith("GIT_")})

    def tearDown(self):
        U._pip, U.trusted_origin = self._pip, self._trusted
        for k, v in self._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        for k in GIT_ENV:
            if k.startswith("GIT_") and k not in ("GIT_CONFIG_GLOBAL",):
                os.environ.pop(k, None)
        os.environ.pop("GIT_CONFIG_GLOBAL", None)
        self.tmp.cleanup()

    def push_upstream(self, name="b.txt", text="two"):
        (self.other / name).write_text(text)
        git("add", ".", cwd=self.other)
        git("commit", "-m", f"add {name}", cwd=self.other)
        git("push", "origin", "main", cwd=self.other)

    def test_up_to_date_changes_nothing(self):
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "up-to-date")

    def test_new_commit_is_fast_forwarded(self):
        self.push_upstream()
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "updated")
        self.assertTrue((self.root / "b.txt").exists())
        self.assertEqual(self.pips, [])                                   # pyproject unchanged: no reinstall
        self.assertEqual(U.state(self.h)["last_status"], "updated")

    def test_status_is_a_dry_run(self):
        self.push_upstream()
        r = U.run(root=self.root, h=self.h, dry_run=True)
        self.assertEqual(r["status"], "available")
        self.assertFalse((self.root / "b.txt").exists())
        self.assertEqual(U.state(self.h), {})                             # a look doesn't change the state file

    def test_pyproject_change_reinstalls(self):
        self.push_upstream("pyproject.toml", "[project]")
        U.run(root=self.root, h=self.h)
        self.assertEqual(self.pips, [self.root])

    def test_other_branch_is_left_alone(self):
        git("checkout", "-b", "my-work", cwd=self.root)
        self.push_upstream()
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "skipped")
        self.assertIn("my-work", r["why"])
        self.assertFalse((self.root / "b.txt").exists())

    def test_uncommitted_changes_block_it_but_untracked_files_do_not(self):
        (self.root / "notes.md").write_text("mine")                       # untracked (like HANDOFF.md)
        self.push_upstream()
        self.assertEqual(U.run(root=self.root, h=self.h)["status"], "updated")
        (self.root / "a.txt").write_text("edited")                        # tracked + modified
        self.push_upstream("c.txt", "three")
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "skipped")
        self.assertIn("uncommitted", r["why"])
        self.assertEqual((self.root / "a.txt").read_text(), "edited")

    def test_diverged_history_is_never_merged(self):
        (self.root / "local.txt").write_text("x")
        git("add", ".", cwd=self.root)
        git("commit", "-m", "local only", cwd=self.root)
        self.push_upstream()
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "skipped")
        self.assertIn("human", r["why"])
        self.assertFalse((self.root / "b.txt").exists())

    def test_not_a_checkout(self):
        plain = Path(self.tmp.name) / "plain"
        plain.mkdir()
        self.assertEqual(U.run(root=plain, h=self.h)["status"], "skipped")

    def test_unreachable_remote_is_recorded_not_raised_by_auto(self):
        git("remote", "set-url", "origin", str(Path(self.tmp.name) / "gone.git"), cwd=self.root)
        with self.assertRaises(U.UpdateError):
            U.run(root=self.root, h=self.h)
        self.assertIn("reach", U.state(self.h)["last_error"])
        self.assertEqual(U.auto(h=self.h, root=self.root), "off or recent")   # just failed: not retried this minute
        U._save_state(self.h, last_attempt=time.time() - U.RETRY_AFTER_ERROR - 5)
        self.assertTrue(U.due(self.h))                                          # an hour later it tries again
        self.assertTrue(U.auto(h=self.h, root=self.root).startswith("error"))   # background never raises

    def test_auto_is_daily_and_can_be_switched_off(self):
        self.push_upstream()
        self.assertTrue(U.due(self.h))
        head = git("rev-parse", "HEAD", cwd=self.root)
        self.assertEqual(U.auto(h=self.h, root=self.root), "available")   # notify-only: it never installs by itself
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.root), head)
        self.assertEqual(U.state(self.h)["available"]["behind"], 1)       # Studio shows the Update button from this
        self.assertFalse(U.due(self.h))                                    # just checked
        self.assertEqual(U.auto(h=self.h, root=self.root), "off or recent")
        U._save_state(self.h, last_check=time.time() - U.AUTO_EVERY - 5, last_attempt=0)
        self.assertTrue(U.due(self.h))
        U._save_state(self.h, disabled=True)
        self.assertFalse(U.due(self.h))
        U._save_state(self.h, disabled=False)
        os.environ["MOONSTEM_NO_AUTO_UPDATE"] = "1"
        self.assertFalse(U.due(self.h))

    def test_clicking_update_installs_what_was_waiting(self):
        self.push_upstream()
        U.auto(h=self.h, root=self.root)
        self.assertEqual(U.run(root=self.root, h=self.h)["status"], "updated")
        self.assertIsNone(U.state(self.h).get("available"))

    def test_bad_key_file_backs_off_to_daily(self):
        from moonstem import signing
        p = signing.signers_path(self.h)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")                                       # signed mode, but no usable key
        self.assertTrue(U.auto(h=self.h, root=self.root).startswith("error"))
        self.assertTrue(U.state(self.h)["last_error_setup"])
        U._save_state(self.h, last_attempt=time.time() - U.RETRY_AFTER_ERROR - 5)
        self.assertFalse(U.due(self.h))                        # an hour later: still waiting (it won't fix itself)
        U._save_state(self.h, last_attempt=time.time() - U.AUTO_EVERY - 5)
        self.assertTrue(U.due(self.h))                         # a day later: tries again, and tells status why
        with self.assertRaises(U.SetupError):
            U.run(root=self.root, h=self.h)
        p.write_text("not a key")                              # still unusable: still daily
        U._save_state(self.h, last_attempt=time.time() - U.RETRY_AFTER_ERROR - 5)
        self.assertFalse(U.due(self.h))
        p.unlink()                                             # fixed: the hourly retry is back straight away
        self.assertTrue(U.due(self.h))
        self.assertIn("no usable release key", U.state(self.h)["last_error"])
        self.push_upstream()                                   # (back to check-only): the flag clears
        U.run(root=self.root, h=self.h)
        self.assertFalse(U.state(self.h)["last_error_setup"])

    def test_offline_still_retries_hourly(self):
        U._save_state(self.h, last_attempt=time.time() - U.RETRY_AFTER_ERROR - 5, last_error="can't reach",
                      last_error_setup=False)
        self.assertTrue(U.due(self.h))

    def test_lock_blocks_a_second_update(self):
        self.push_upstream()
        with U._Lock(self.h):
            with self.assertRaises(U.UpdateError):
                U.run(root=self.root, h=self.h)


class PipCommandTest(unittest.TestCase):
    """The reinstall keeps every optional part installed here ([remote] too) and works without pip (uv)."""
    def spec(self, present):
        return lambda name, *a: object() if name in present else None

    def test_keeps_remote_extra(self):
        with mock.patch("importlib.util.find_spec", self.spec({"pip", "mcp", "uvicorn"})):
            cmd = U._pip_cmd(Path("/m"))
        self.assertEqual(cmd[1:4], ["-m", "pip", "install"])
        self.assertTrue(cmd[-2].endswith("[mcp,remote]"), cmd)

    def test_no_extras(self):
        with mock.patch("importlib.util.find_spec", self.spec({"pip"})):
            self.assertEqual(U._pip_cmd(Path("/m"))[-2], str(Path("/m")))

    def test_uv_when_pip_missing(self):
        with mock.patch("importlib.util.find_spec", self.spec({"mcp", "uvicorn"})), \
                mock.patch.object(U, "_uv", lambda: "/home/u/.local/bin/uv"):
            cmd = U._pip_cmd(Path("/m"))
        self.assertEqual(cmd[:5], ["/home/u/.local/bin/uv", "pip", "install", "--python", U.sys.executable])
        self.assertTrue(cmd[-2].endswith("[mcp,remote]"))

    def test_neither_pip_nor_uv_is_a_clear_error(self):
        with mock.patch("importlib.util.find_spec", self.spec(set())), mock.patch.object(U, "_uv", lambda: None):
            with self.assertRaisesRegex(U.UpdateError, "no pip"):
                U._pip_cmd(Path("/m"))


class RemoteMissingExtrasTest(unittest.TestCase):
    def test_plain_message_not_traceback(self):
        import io
        import sys
        from contextlib import redirect_stderr
        from moonstem import cli
        err = io.StringIO()
        saved = sys.modules.pop("moonstem.remote", None)
        try:
            gone = {k: None for k in list(sys.modules) if k == "mcp" or k.startswith("mcp.")} | {"mcp": None}
            with mock.patch.dict(sys.modules, gone), redirect_stderr(err):           # as if mcp isn't installed
                code = cli.main(["remote", "status"])
        finally:
            sys.modules.pop("moonstem.remote", None)
            if saved is not None:
                sys.modules["moonstem.remote"] = saved
        self.assertEqual(code, 1)
        self.assertIn('pip install -e ".[remote]"', err.getvalue())

    def test_own_broken_module_still_raises(self):
        import sys
        from moonstem import cli
        saved = sys.modules.pop("moonstem.remote", None)
        try:
            with mock.patch.dict(sys.modules, {"moonstem.remote_auth": None}):    # a bug in Moonstem, not a missing extra
                with self.assertRaises(ImportError):
                    cli.main(["remote", "status"])
        finally:
            sys.modules.pop("moonstem.remote", None)
            if saved is not None:
                sys.modules["moonstem.remote"] = saved


if __name__ == "__main__":
    unittest.main()
