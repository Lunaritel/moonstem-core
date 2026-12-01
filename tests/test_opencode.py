"""OpenCode integration tests: safe JSONC editing + the JavaScript recall plugin.

Run with:  python -m unittest -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from moonstem import Vault
from moonstem import opencode as oc

SAMPLE = """{
  // my settings
  "$schema": "https://opencode.ai/config.json",
  "model": "deepseek/deepseek-flash", // trailing comment
  "provider": { "x": { "options": { "baseURL": "http://localhost:11434/v1" } } },
  /* block comment */
  "mcp": {
    // Browser automation
    "playwright": { "type": "local", "command": ["npx", "@playwright/mcp@latest"], "enabled": true }
  }
}
"""


class JsoncTest(unittest.TestCase):
    def test_unterminated_block_comment_does_not_hang(self):
        import threading
        out = []
        t = threading.Thread(target=lambda: out.append(oc.strip_jsonc('{"a": 1 /* never closed')), daemon=True)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive(), "strip_jsonc looped forever")
        self.assertEqual(out[0].strip(), '{"a": 1')

    def test_strip_keeps_urls_inside_strings(self):
        d = oc.parse(SAMPLE)
        self.assertEqual(d["provider"]["x"]["options"]["baseURL"], "http://localhost:11434/v1")

    def test_add_keeps_everything_and_parses(self):
        new = oc.add_mcp(SAMPLE, "C:/py/python.exe")
        d = oc.parse(new)
        self.assertEqual(list(d["mcp"]), ["moonstem", "playwright"])
        self.assertEqual(d["mcp"]["moonstem"]["command"], ["C:/py/python.exe", "-m", "moonstem", "mcp"])
        for comment in ("// my settings", "// trailing comment", "/* block comment */", "// Browser automation"):
            self.assertIn(comment, new)

    def test_idempotent_update_and_exact_removal(self):
        new = oc.add_mcp(SAMPLE, "C:/py/python.exe")
        self.assertEqual(oc.add_mcp(new, "C:/py/python.exe"), new)
        moved = oc.add_mcp(new, "D:/other/python.exe")               # python moved: entry refreshed
        self.assertEqual(oc.parse(moved)["mcp"]["moonstem"]["command"][0], "D:/other/python.exe")
        self.assertEqual(oc.remove_mcp(moved), SAMPLE)               # byte-for-byte original

    def test_empty_mcp_section(self):
        text = '{\n  "mcp": {\n  }\n}\n'
        new = oc.add_mcp(text, "py")
        self.assertEqual(list(oc.parse(new)["mcp"]), ["moonstem"])
        self.assertEqual(oc.remove_mcp(new), text)

    def test_no_mcp_section_yet(self):
        text = '{\n  "model": "x" // comment\n}\n'
        new = oc.add_mcp(text, "py")
        d = oc.parse(new)
        self.assertEqual((d["model"], list(d["mcp"])), ("x", ["moonstem"]))
        self.assertEqual(oc.parse(oc.remove_mcp(new)), {"model": "x"})

    def test_install_and_uninstall_files(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ["MOONSTEM_OPENCODE_DIR"] = d
            try:
                Path(d, "opencode.jsonc").write_text(SAMPLE, encoding="utf-8")
                self.assertTrue(oc.install("C:/py/python.exe", say=lambda m: None))
                plugin = oc.plugin_path().read_text(encoding="utf-8")
                self.assertIn('const PYTHON = "C:/py/python.exe"', plugin)
                self.assertTrue(any(p.name.startswith("opencode.jsonc.moonstem-backup") for p in Path(d).iterdir()))
                oc.uninstall(say=lambda m: None)
                self.assertEqual(Path(d, "opencode.jsonc").read_text(encoding="utf-8"), SAMPLE)
                self.assertFalse(oc.plugin_path().exists())
            finally:
                os.environ.pop("MOONSTEM_OPENCODE_DIR", None)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PluginTest(unittest.TestCase):
    """Load the real plugin in Node with fake OpenCode inputs, against a test background service."""

    PORT = "47997"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "moonstem.db"
        with Vault(self.db) as v:
            v.remember("Gym routine", "I lift weights on Tuesday and Thursday.", space="habits")
        self.env = {**os.environ, "MOONSTEM_DB": str(self.db), "MOONSTEM_DAEMON_PORT": self.PORT,
                    "MOONSTEM_DAEMON_IDLE": "60"}
        template = (Path(oc.__file__).parent / "opencode_plugin.js").read_text(encoding="utf-8")
        self.plugin = Path(self.tmp.name) / "moonstem.mjs"
        self.plugin.write_text(template.replace("__MOONSTEM_PYTHON__", Path(sys.executable).as_posix()),
                               encoding="utf-8")
        self.saved = {k: os.environ.get(k) for k in ("MOONSTEM_DB", "MOONSTEM_DAEMON_PORT")}
        os.environ.update(MOONSTEM_DB=str(self.db), MOONSTEM_DAEMON_PORT=self.PORT)

    def tearDown(self):
        from moonstem import daemon
        daemon.stop()
        for _ in range(60):
            if daemon.status() is None and not daemon.state_file().exists():
                break
            time.sleep(0.25)
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for _ in range(20):
            try:
                self.tmp.cleanup()
                break
            except PermissionError:
                time.sleep(0.25)

    def run_plugin(self, message: str) -> dict:
        lines = [
            f"const {{ Moonstem }} = await import({json.dumps(self.plugin.as_uri())});",
            "const hooks = await Moonstem({});",
            f"await hooks['chat.message']({{ sessionID: 's1' }}, {{ message: {{}}, parts: [{{ type: 'text', text: {json.dumps(message)} }}] }});",
            "const out = { system: ['base prompt'] };",
            "await hooks['experimental.chat.system.transform']({ sessionID: 's1', model: {} }, out);",
            "const other = { system: [] };",
            "await hooks['experimental.chat.system.transform']({ sessionID: 's2', model: {} }, other);",
            "console.log(JSON.stringify({ system: out.system, other: other.system }));",
        ]
        r = subprocess.run(["node", "--input-type=module", "-e", "\n".join(lines)], env=self.env,
                           capture_output=True, text=True, timeout=90, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_recall_lands_in_system_prompt_even_with_service_down(self):
        from moonstem import daemon
        daemon.token(create=True)                                  # what `moonstem install` does
        out = self.run_plugin("what days do I lift weights?")      # service down: Python fallback answers
        self.assertEqual(out["system"][0], "base prompt")
        self.assertTrue(any("Moonstem is the user's long-term memory" in s for s in out["system"]))
        self.assertTrue(any("Gym routine" in s for s in out["system"]))
        self.assertFalse(any("Gym routine" in s for s in out["other"]))   # memory is per session
        for _ in range(80):                                        # ...and the fallback started the service
            if daemon.status():
                break
            time.sleep(0.25)
        self.assertIsNotNone(daemon.status())
        out2 = self.run_plugin("what days do I lift weights?")     # fast path through the service
        self.assertTrue(any("Gym routine" in s for s in out2["system"]))

    def run_plugin_v2(self, message) -> dict:
        """OpenCode 2: default export { id, setup(ctx) }, hooks registered with ctx.session.hook."""
        lines = [
            f"const mod = await import({json.dumps(self.plugin.as_uri())});",
            "const plugin = mod.default;",
            "const hooks = {};",
            "const ctx = { session: { hook: async (name, fn) => { hooks[name] = fn; return { dispose() {} }; } } };",
            "const cleanup = await plugin.setup(ctx);",
            "const tuiCleanup = await plugin.setup({ ui: {} });          // the terminal UI context: must not throw",
            f"const msg = {json.dumps(message)};",
            "const user = typeof msg === 'string' ? { role: 'user', content: [{ type: 'text', text: msg }] } : msg;",
            "const ev = (sid, messages) => ({ sessionID: sid, messages, system: [{ type: 'text', text: 'base prompt' }], options: {} });",
            "const first = ev('s1', [{ role: 'user', content: 'older question' }, { role: 'assistant', content: 'ok' }, user]);",
            "await hooks.context(first);",
            "const t0 = Date.now();",
            "const again = ev('s1', [user, { role: 'assistant', content: [] }, { role: 'tool', content: [] }]);   // tool loop, same turn",
            "await hooks.context(again);",
            "const cachedMs = Date.now() - t0;",
            "const other = ev('s2', []);",
            "await hooks.context(other);",
            "console.log(JSON.stringify({ id: plugin.id, hooks: Object.keys(hooks), first: first.system, again: again.system,",
            "  other: other.system, cachedMs, cleanup: typeof cleanup, tui: typeof tuiCleanup }));",
        ]
        r = subprocess.run(["node", "--input-type=module", "-e", "\n".join(lines)], env=self.env,
                           capture_output=True, text=True, timeout=90, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_opencode2_recall_lands_in_system(self):
        from moonstem import daemon
        daemon.token(create=True)
        out = self.run_plugin_v2("what days do I lift weights?")
        self.assertEqual((out["id"], out["hooks"], out["cleanup"], out["tui"]), ("moonstem", ["context"], "function", "function"))
        texts = [p["text"] for p in out["first"]]
        self.assertEqual(texts[0], "base prompt")
        self.assertTrue(all(p["type"] == "text" for p in out["first"]))      # v2 wants { type, text } parts
        self.assertTrue(any("Moonstem is the user's long-term memory" in t for t in texts))
        self.assertTrue(any("Gym routine" in t for t in texts))
        self.assertEqual(out["again"], out["first"])                         # every request in the turn gets it...
        self.assertLess(out["cachedMs"], 1000)                               # ...without searching again
        self.assertEqual(len(out["other"]), 2)                               # no message yet: base + guide only
        self.assertFalse(any("Gym routine" in p["text"] for p in out["other"]))

    def test_opencode2_plain_string_message(self):
        from moonstem import daemon
        daemon.token(create=True)
        out = self.run_plugin_v2({"role": "user", "content": "what days do I lift weights?"})
        self.assertTrue(any("Gym routine" in p["text"] for p in out["first"]))

    def test_nothing_relevant_means_only_the_guide(self):
        from moonstem import daemon
        daemon.token(create=True)
        out = self.run_plugin("ok")
        self.assertEqual(len(out["system"]), 2)                    # base prompt + short guide, no memory
