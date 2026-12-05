"""v0.1.9: the recall hook starts only curl on its fast path. On Windows, Git Bash takes ~100 ms to start each
program or extra process, so `$(cat)` and a `printf | curl` pipe each cost about that on every message.
Temp files and a fake service only; never the real ~/.moonstem or ~/.claude/settings.json.
"""
import json
import re
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import tests.test_daemon as TD


class EchoService(BaseHTTPRequestHandler):
    """Stands in for the background service: signs its reply with the real proof and echoes the message back."""
    def do_POST(self):
        from moonstem import daemon
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        prompt = json.loads(body)["prompt"]                      # must still be valid JSON (<<< adds a newline)
        out = json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "ECHO:" + prompt}})
        data = (daemon.proof() + out).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class HookSpeedTest(unittest.TestCase):
    setUp, tearDown = TD.DaemonTest.setUp, TD.DaemonTest.tearDown

    def test_fast_path_starts_no_extra_programs(self):
        from moonstem.install import hook_command
        cmd = hook_command()
        self.assertNotIn("$(cat)", cmd)                          # ~100 ms on Windows before
        self.assertIsNone(re.search(r"(?<!\|)\|(?!\|)", cmd))   # no pipe (a lone |) into curl or Python (~100 ms each)
        self.assertIn("IFS= read -r -d '' p", cmd)

    def test_the_message_arrives_exactly(self):
        from moonstem import daemon
        from moonstem.install import hook_command
        bash = TD.git_bash()
        if not bash:
            self.skipTest("Git Bash not found")
        daemon.token(create=True)
        cmd = hook_command()
        prompt = 'two\nlines, "quotes", $HOME, `ticks`, back\\slash, 100% ünïcödé 🌙\n\n'
        srv = HTTPServer(("127.0.0.1", int(TD.PORT)), EchoService)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            out = subprocess.run([bash, "-c", cmd], input=json.dumps({"prompt": prompt}).encode("utf-8"),
                                 env=self.env, capture_output=True, timeout=60).stdout.decode("utf-8")
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["additionalContext"], "ECHO:" + prompt)


if __name__ == "__main__":
    unittest.main()
