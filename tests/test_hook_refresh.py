"""v0.1.4: the background service refreshes Moonstem's own hook command on start, so an update never needs
a manual `python -m moonstem install`. Temp files only; never the real ~/.claude/settings.json.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import tests.test_daemon as TD

ORCA = {"type": "command", "command": "orca-hook --prompt"}


def old_command(header: str, python: str = "C:/Py/python.exe") -> str:
    """The recall hook as v0.1.2 installed it (no signed reply)."""
    return (f"p=$(cat); printf '%s' \"$p\" | \"C:/WINDOWS/System32/curl.exe\" -sf -m 3 -X POST -H @\"{header}\" "
            f"--data-binary @- http://127.0.0.1:47815/hook || printf '%s' \"$p\" | \"{python}\" -m moonstem hook")


class RefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self._saved = os.environ.get("MOONSTEM_DB")
        os.environ["MOONSTEM_DB"] = str(t / "moonstem.db")
        from moonstem import daemon
        self.header = daemon.header_file().as_posix()
        self.settings = t / ".claude" / "settings.json"
        self.settings.parent.mkdir()

    def tearDown(self):
        os.environ.pop("MOONSTEM_DB", None) if self._saved is None else os.environ.__setitem__("MOONSTEM_DB", self._saved)
        self.tmp.cleanup()

    def write(self, recall_cmd=None):
        hooks = {"UserPromptSubmit": [{"hooks": [ORCA]}], "Stop": [{"hooks": [{"type": "command", "command": "x -m moonstem stop-hook"}]}]}
        if recall_cmd:
            hooks["UserPromptSubmit"].append({"hooks": [{"type": "command", "command": recall_cmd, "timeout": 10}]})
        self.settings.write_text(json.dumps({"theme": "dark", "hooks": hooks}), encoding="utf-8")

    def read(self):
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def test_old_hook_is_upgraded_and_nothing_else_changes(self):
        from moonstem.install import refresh_hooks
        self.write(old_command(self.header))
        self.assertTrue(refresh_hooks(self.settings))
        s = self.read()
        cmd = s["hooks"]["UserPromptSubmit"][1]["hooks"][0]["command"]
        self.assertIn("X-Moonstem-Proof", cmd)
        self.assertIn('"C:/Py/python.exe" -m moonstem hook', cmd)       # its Python path is kept
        self.assertEqual(s["hooks"]["UserPromptSubmit"][0]["hooks"][0], ORCA)
        self.assertEqual(s["theme"], "dark")
        self.assertTrue(list(self.settings.parent.glob("settings.json.moonstem-backup-*")))
        self.assertFalse(refresh_hooks(self.settings))                    # already current: no rewrite

    def test_v019_form_keeps_its_python_and_is_left_as_is(self):
        from moonstem.install import hook_command, refresh_hooks
        self.write(hook_command(create=True, python="D:/Other/python.exe"))
        self.assertFalse(refresh_hooks(self.settings))           # current: recognised, not rewritten
        self.write(old_command(self.header, python="D:/Other/python.exe"))
        self.assertTrue(refresh_hooks(self.settings))            # an old one becomes the new form...
        cmd = self.read()["hooks"]["UserPromptSubmit"][1]["hooks"][0]["command"]
        self.assertIn('"D:/Other/python.exe" -m moonstem hook <<<"$p"', cmd)   # ...keeping its Python
        self.assertNotIn("$(cat)", cmd)

    def test_hook_for_another_memory_is_left_alone(self):
        from moonstem.install import refresh_hooks
        self.write(old_command("C:/Users/someone/.moonstem/daemon.header"))
        before = self.settings.read_text(encoding="utf-8")
        self.assertFalse(refresh_hooks(self.settings))
        self.assertEqual(self.settings.read_text(encoding="utf-8"), before)

    def test_hand_edited_hook_is_left_alone(self):
        from moonstem.install import refresh_hooks
        self.write(old_command(self.header) + " --my-extra-flag")          # no recognisable Python path
        before = self.settings.read_text(encoding="utf-8")
        self.assertFalse(refresh_hooks(self.settings))
        self.assertEqual(self.settings.read_text(encoding="utf-8"), before)

    def test_letter_case_of_the_path_does_not_matter_on_windows(self):
        from moonstem.install import refresh_hooks
        if os.name != "nt":
            self.skipTest("Windows paths only")
        self.write(old_command(self.header.upper()))
        self.assertTrue(refresh_hooks(self.settings))

    def test_strange_settings_file_is_ignored(self):
        from moonstem.install import refresh_hooks
        self.settings.write_text("[1, 2]", encoding="utf-8")
        self.assertFalse(refresh_hooks(self.settings))

    def test_a_removed_hook_is_not_added_back(self):
        from moonstem.install import refresh_hooks
        self.write(None)
        self.assertFalse(refresh_hooks(self.settings))
        self.assertEqual(len(self.read()["hooks"]["UserPromptSubmit"]), 1)


class ServiceRefreshesOnStartTest(unittest.TestCase):
    setUp, tearDown = TD.DaemonTest.setUp, TD.DaemonTest.tearDown

    def test_service_start_upgrades_the_hook(self):
        from moonstem import daemon
        daemon.token(create=True)
        home = Path(self.tmp.name) / "home"
        settings = home / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        cmd = old_command(daemon.header_file().as_posix())
        settings.write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": cmd}]}]}}),
                            encoding="utf-8")
        env = {**self.env, "USERPROFILE": str(home), "HOME": str(home)}     # Path.home() for the service
        p = subprocess.Popen([sys.executable, "-m", "moonstem", "daemon", "run"], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        for _ in range(120):
            if daemon.status():
                break
            time.sleep(0.25)
        self.assertIsNotNone(daemon.status())
        new = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertIn("X-Moonstem-Proof", new)                            # no manual install needed


if __name__ == "__main__":
    unittest.main()
