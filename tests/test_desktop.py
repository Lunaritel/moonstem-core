"""Claude desktop app connection tests. They use a temporary config file, never the real one.

Run with:  python -m unittest -v
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from moonstem import desktop


class DesktopConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "claude_desktop_config.json"
        self.old = os.environ.get("MOONSTEM_CLAUDE_DESKTOP_CONFIG")
        os.environ["MOONSTEM_CLAUDE_DESKTOP_CONFIG"] = str(self.cfg)
        self.said = []

    def tearDown(self):
        if self.old is None:
            os.environ.pop("MOONSTEM_CLAUDE_DESKTOP_CONFIG", None)
        else:
            os.environ["MOONSTEM_CLAUDE_DESKTOP_CONFIG"] = self.old
        self.tmp.cleanup()

    def test_adds_moonstem_and_keeps_everything_else(self):
        self.cfg.write_text(json.dumps({"preferences": {"sidebarMode": "chat"},
                                        "mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
        self.assertEqual(desktop.install("C:/py/python.exe", self.said.append), 1)
        data = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(data["preferences"], {"sidebarMode": "chat"})          # untouched
        self.assertEqual(data["mcpServers"]["other"], {"command": "x"})          # other tools kept
        self.assertEqual(data["mcpServers"]["moonstem"], {"command": "C:/py/python.exe", "args": ["-m", "moonstem", "mcp"]})
        self.assertTrue(list(Path(self.tmp.name).glob("*.moonstem-backup-*")))   # a backup was made first
        self.assertEqual(desktop.install("C:/py/python.exe", self.said.append), 0)   # running again changes nothing

    def test_works_with_no_config_yet_and_uninstall_removes_only_moonstem(self):
        desktop.install("python", self.said.append)
        data = json.loads(self.cfg.read_text(encoding="utf-8"))
        data["mcpServers"]["other"] = {"command": "y"}
        self.cfg.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(desktop.uninstall(self.said.append), 1)
        self.assertEqual(json.loads(self.cfg.read_text(encoding="utf-8"))["mcpServers"], {"other": {"command": "y"}})

    def test_a_broken_config_is_left_alone(self):
        self.cfg.write_text("{ not json", encoding="utf-8")
        self.assertEqual(desktop.install("python", self.said.append), 0)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), "{ not json")
        self.assertTrue(any("isn't valid JSON" in s for s in self.said))

    def test_claude_is_told_to_recall_when_nothing_arrives_automatically(self):
        from moonstem.mcp_server import MANUAL
        self.assertIn("desktop app", MANUAL)
        self.assertIn("memory_context", MANUAL)


if __name__ == "__main__":
    unittest.main()
