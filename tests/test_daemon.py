"""Background service tests. Each test runs its own service on a throwaway memory and a test port.

Run with:  python -m unittest -v
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from moonstem import Vault

PORT = "47998"


def git_bash():
    """The bash Claude Code runs hooks with on Windows (Git Bash), not WSL's bash.exe."""
    import shutil
    if os.name != "nt":
        return shutil.which("bash")
    for c in (os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"), "C:/Program Files/Git/bin/bash.exe",
              "C:/Program Files (x86)/Git/bin/bash.exe"):
        if c and os.path.exists(c):
            return c
    return None


class DaemonTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "moonstem.db"
        with Vault(self.db) as v:
            v.remember("Biology test", "Unit test Friday on cellular respiration.", space="school")
            v.remember("Gym routine", "I lift weights on Tuesday and Thursday.", space="habits")
        self.env = {**os.environ, "MOONSTEM_DB": str(self.db), "MOONSTEM_DAEMON_PORT": PORT,
                    "MOONSTEM_DAEMON_CHECK": "0.3"}
        self._saved = {k: os.environ.get(k) for k in ("MOONSTEM_DB", "MOONSTEM_DAEMON_PORT")}
        os.environ.update(MOONSTEM_DB=str(self.db), MOONSTEM_DAEMON_PORT=PORT)   # for the in-process client
        self.procs = []

    def tearDown(self):
        from moonstem import daemon
        daemon.stop()
        for p in self.procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
            if p.stderr:
                p.stderr.close()         # a pipe left open is a ResourceWarning
        for _ in range(60):          # a copy started in the background by the fallback: wait until it's gone
            if daemon.status() is None and not daemon.state_file().exists():
                break
            time.sleep(0.25)
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for _ in range(20):          # Windows can hold the file a moment after the process exits
            try:
                self.tmp.cleanup()
                break
            except PermissionError:
                time.sleep(0.25)

    def start(self, **env):
        p = subprocess.Popen([sys.executable, "-m", "moonstem", "daemon", "run"], env={**self.env, **env},
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.procs.append(p)
        from moonstem import daemon
        for _ in range(80):
            if daemon.status():
                return p
            time.sleep(0.25)
        self.fail(f"service didn't start: {p.stderr.read().decode() if p.poll() is not None else 'still starting'}")

    def ask(self, prompt, key=None):
        import http.client
        from moonstem import daemon
        conn = http.client.HTTPConnection("127.0.0.1", int(PORT), timeout=10)
        conn.request("POST", "/hook", body=json.dumps({"prompt": prompt}).encode(),
                     headers={daemon.HEADER: key if key is not None else daemon.token()})
        r = conn.getresponse()
        body = r.read().decode("utf-8")
        conn.close()
        return r.status, body

    # ---------------------------------------------------------------- never lock the caller's folder
    def assert_folder_is_free(self, project):
        """While the service runs, the folder it was started from can be renamed and deleted."""
        moved = project.with_name(project.name + "-renamed")
        project.rename(moved)                           # Windows: "Folder In Use" before the fix
        moved.rename(project)
        (project / "notes.txt").unlink(missing_ok=True)
        project.rmdir()
        self.assertFalse(project.exists())

    def test_background_start_does_not_lock_the_callers_folder(self):
        from moonstem import daemon
        project = Path(self.tmp.name) / "Project folder"
        project.mkdir()
        (project / "notes.txt").write_text("x", encoding="utf-8")
        daemon.token(create=True)                       # "installed", so it's allowed to start
        here = os.getcwd()
        os.chdir(project)                               # the hook / MCP server running in a project
        try:
            daemon.start_in_background()
        finally:
            os.chdir(here)                              # (this test process must not hold it either)
        for _ in range(80):
            if daemon.status():
                break
            time.sleep(0.25)
        self.assertIsNotNone(daemon.status(), "the service didn't start from another folder")
        self.assert_folder_is_free(project)
        out = subprocess.run([sys.executable, "-m", "moonstem", "daemon", "status"], env=self.env,
                             cwd=self.tmp.name, capture_output=True, text=True, timeout=60).stdout
        self.assertIn("running", out)

    def test_run_moves_into_moonstem_folder_however_it_was_started(self):
        project = Path(self.tmp.name) / "Some Project"
        project.mkdir()
        p = subprocess.Popen([sys.executable, "-m", "moonstem", "daemon", "run"], env=self.env, cwd=project,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        from moonstem import daemon
        for _ in range(80):
            if daemon.status():
                break
            time.sleep(0.25)
        self.assertIsNotNone(daemon.status())
        self.assert_folder_is_free(project)

    def test_relative_settings_survive_the_move(self):
        from moonstem import db
        here = os.getcwd()
        work = Path(self.tmp.name) / "work"
        (work / "data").mkdir(parents=True)
        os.chdir(work)
        try:
            os.environ["MOONSTEM_DB"] = os.path.join("data", "m.db")
            now = db.leave_caller_folder()
            self.assertEqual(Path(os.environ["MOONSTEM_DB"]).resolve(), (work / "data" / "m.db").resolve())
            self.assertEqual(now.resolve(), (work / "data").resolve())     # Moonstem's own folder
        finally:
            os.chdir(here)

    def test_answers_with_memory(self):
        self.start()
        status, body = self.ask("when is my biology test?")
        self.assertEqual(status, 200)
        self.assertIn("Biology test", json.loads(body)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.ask("ok"), (200, ""))                     # acknowledgements: nothing attached

    def test_rejects_wrong_or_missing_key(self):
        self.start()
        self.assertEqual(self.ask("biology test", key="wrong")[0], 401)
        self.assertEqual(self.ask("biology test", key="")[0], 401)

    def test_sees_notes_saved_after_it_started(self):
        self.start()
        with Vault(self.db) as v:                                      # another process saves a note
            v.remember("Driving permit", "Permit test on December 8.", space="school")
        self.assertIn("Driving permit", self.ask("when is my driving permit test")[1])

    def test_only_one_copy_runs(self):
        self.start()
        second = subprocess.run([sys.executable, "-m", "moonstem", "daemon", "run"], env=self.env, timeout=60,
                                capture_output=True)
        self.assertEqual(second.returncode, 0)                          # saw the port taken and left quietly

    def test_quits_when_idle(self):
        p = self.start(MOONSTEM_DAEMON_IDLE="1")
        p.wait(timeout=20)
        from moonstem import daemon
        self.assertIsNone(daemon.status())

    def test_hook_command_fast_path_and_fallback(self):
        from moonstem import daemon
        from moonstem.install import hook_command
        daemon.token(create=True)                                       # what `moonstem install` does
        cmd = hook_command()
        msg = json.dumps({"prompt": "what days do I lift weights"}).encode()
        bash = git_bash()
        if not bash:
            self.skipTest("Git Bash (the shell Claude Code uses for hooks) not found")

        down = subprocess.run([bash, "-c", cmd], input=msg, env=self.env, capture_output=True, timeout=90)
        self.assertEqual(down.returncode, 0)                            # service down: the fallback answers
        self.assertIn("Gym routine", down.stdout.decode("utf-8"))
        for _ in range(80):                                             # ...and starts the service
            if daemon.status():
                break
            time.sleep(0.25)
        self.assertIsNotNone(daemon.status())

        t = time.time()
        up = subprocess.run([bash, "-c", cmd], input=msg, env=self.env, capture_output=True, timeout=30)
        self.assertIn("Gym routine", up.stdout.decode("utf-8"))          # service up: curl answers
        self.assertLess(time.time() - t, 5)
