"""Phase 16.1: `moonstem remote` (read-only memory over HTTPS with its own OAuth sign-in).

Each test starts a real web server (uvicorn, in a thread) on a free local port, with a throwaway memory and
sign-in store in a temp folder (never the real ~/.moonstem), and talks to it with the standard library.
Requests carry `Host: moonstem.test`, as they would arrive through the tunnel.

Run with:  python -m unittest -v
"""
import asyncio
import base64
import hashlib
import http.client
import json
import os
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlparse

try:
    import uvicorn
    from moonstem import remote, remote_auth as RA
except ImportError:      # mcp / uvicorn not installed
    uvicorn = None

from moonstem import Vault

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
HOST = "moonstem.test"
WRITE_WORDS = ("remember", "update", "forget", "merge", "link", "undo", "universe", "rename", "session_summary")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipIf(uvicorn is None, "needs mcp and uvicorn (pip install -e .[mcp])")
class RemoteBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "moonstem.db"
        self._saved = {k: os.environ.get(k) for k in ("MOONSTEM_DB", "MOONSTEM_REMOTE_URL", "MOONSTEM_REMOTE_PORT")}
        os.environ["MOONSTEM_DB"] = str(self.db)
        os.environ.pop("MOONSTEM_REMOTE_URL", None)
        os.environ.pop("MOONSTEM_REMOTE_PORT", None)
        with Vault(self.db) as v:
            self.note_ids = [v.remember("Biology test", "Unit test Friday on cellular respiration.", space="school").id,
                             v.remember("Gym routine", "I lift weights on Tuesday and Thursday.", space="habits").id]
        self.port = free_port()
        self.cfg = RA.Config(public_url="https://moonstem.test", port=self.port)
        self.store = RA.Store(remote.store_path())
        self.vault = Vault(self.db, readonly=True)
        self.app = remote.build_app(self.cfg, self.vault, self.store)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error",
                                                    access_log=False, server_header=False))
        self.thread = threading.Thread(target=lambda: asyncio.run(self.server.serve()), daemon=True)
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                break
            time.sleep(0.05)
        self.assertTrue(self.server.started, "test server did not start")

    def tearDown(self):
        self.server.should_exit = True
        self.thread.join(10)
        self.store.close()
        self.vault.close()
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            self.tmp.cleanup()
        except OSError:
            pass

    # ---- plumbing
    def req(self, method, path, body=None, headers=None, host=HOST, form=None, as_json=None, chunked=False):
        h = {"Host": host, **(headers or {})}
        if form is not None:
            body = urlencode(form)
            h["Content-Type"] = "application/x-www-form-urlencoded"
        if as_json is not None:
            body = json.dumps(as_json)
            h["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request(method, path, body=body, headers=h, encode_chunked=chunked)
            r = conn.getresponse()
            data = r.read().decode("utf-8", "replace")
            return r.status, {k.lower(): v for k, v in r.getheaders()}, data
        finally:
            conn.close()

    def register(self, redirect=CALLBACK, name="Duet test", pair=True):
        if pair and not self.store.pairing_active():
            self.store.new_pairing_code()         # registering and signing in only work while a pairing code is active
        return self.req("POST", "/register", as_json={
            "redirect_uris": [redirect], "client_name": name, "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "client_secret_post"})

    def authorize_url(self, client, challenge, redirect=CALLBACK, extra=None):
        q = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect, "state": "st123",
             "code_challenge": challenge, "code_challenge_method": "S256", "resource": "https://moonstem.test/mcp",
             **(extra or {})}
        return "/authorize?" + urlencode(q)

    @staticmethod
    def pkce():
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        return verifier, challenge

    def start_flow(self):
        """Register, authorize, and return (client, verifier, req id) waiting on the approval page."""
        status, _, data = self.register()
        self.assertEqual(status, 201, data)
        client = json.loads(data)
        verifier, challenge = self.pkce()
        status, headers, _ = self.req("GET", self.authorize_url(client, challenge))
        self.assertEqual(status, 302)
        loc = urlparse(headers["location"])
        self.assertEqual(loc.path, "/moonstem/approve")
        return client, verifier, parse_qs(loc.query)["req"][0]

    def approve(self, req, code, action="approve"):
        return self.req("POST", "/moonstem/approve", form={"req": req, "code": code, "action": action})

    def token_request(self, client, **fields):
        return self.req("POST", "/token", form={"client_id": client["client_id"],
                                                "client_secret": client["client_secret"], **fields})

    def full_flow(self):
        """Do the whole sign-in; returns (client, token response dict)."""
        client, verifier, req = self.start_flow()
        status, headers, _ = self.approve(req, self.store.new_pairing_code())
        self.assertEqual(status, 302)
        loc = urlparse(headers["location"])
        self.assertEqual(f"{loc.scheme}://{loc.netloc}{loc.path}", CALLBACK)
        q = parse_qs(loc.query)
        self.assertEqual(q["state"], ["st123"])
        status, _, data = self.token_request(client, grant_type="authorization_code", code=q["code"][0],
                                             redirect_uri=CALLBACK, code_verifier=verifier)
        self.assertEqual(status, 200, data)
        return client, json.loads(data)

    def mcp(self, token, method, params=None, host=HOST):
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
        return self.req("POST", "/mcp", body=body, headers=headers, host=host)

    def call(self, token, tool, **args):
        status, _, data = self.mcp(token, "tools/call", {"name": tool, "arguments": args})
        self.assertEqual(status, 200, data)
        result = json.loads(data)["result"]
        return "".join(c["text"] for c in result["content"]), result.get("isError", False)

    def expire_tokens(self):
        self.store._run("UPDATE tokens SET expires = ?", (time.time() - 10,))


class AccessTests(RemoteBase):
    def test_1_no_token_is_401_with_challenge(self):
        status, headers, _ = self.mcp(None, "tools/list")
        self.assertEqual(status, 401)
        self.assertIn("bearer", headers.get("www-authenticate", "").lower())

    def test_2_garbage_and_expired_tokens(self):
        status, _, _ = self.mcp("not-a-real-token", "tools/list")
        self.assertEqual(status, 401)
        _, tokens = self.full_flow()
        status, _, _ = self.mcp(tokens["access_token"], "tools/list")
        self.assertEqual(status, 200)
        self.expire_tokens()
        status, _, _ = self.mcp(tokens["access_token"], "tools/list")
        self.assertEqual(status, 401)

    def test_3_registration_redirect_allowlist(self):
        status, _, data = self.register(redirect="https://evil.example/cb")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(data)["error"], "invalid_redirect_uri")
        status, _, _ = self.register()
        self.assertEqual(status, 201)

    def test_3b_registration_limits(self):
        for _ in range(RA.MAX_REG_PER_HOUR):
            self.assertEqual(self.register()[0], 201)
        status, _, data = self.register()
        self.assertEqual(status, 400)
        self.assertIn("moonstem remote revoke", data)

    def test_4_authorize_unregistered_redirect_does_not_redirect(self):
        status, _, data = self.register()
        client = json.loads(status == 201 and data)
        _, challenge = self.pkce()
        status, headers, _ = self.req("GET", self.authorize_url(client, challenge, redirect="https://evil.example/cb"))
        self.assertEqual(status, 400)
        self.assertNotIn("location", headers)

    def test_5_pkce_is_required_and_must_be_s256(self):
        client = json.loads(self.register()[2])
        _, challenge = self.pkce()
        base = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": CALLBACK, "state": "s"}
        # (a challenge with no method is read by the MCP library as S256, which is safe: the token step checks S256)
        for extra in ({}, {"code_challenge": challenge, "code_challenge_method": "plain"}):
            status, headers, _ = self.req("GET", "/authorize?" + urlencode({**base, **extra}))
            loc = headers.get("location", "")
            self.assertTrue(status == 400 or "error=" in loc, (extra, status, loc))
            self.assertNotIn("/moonstem/approve", loc)

    def test_5b_wrong_resource_is_refused(self):
        client = json.loads(self.register()[2])
        _, challenge = self.pkce()
        status, headers, _ = self.req("GET", self.authorize_url(client, challenge, extra={"resource": "https://other.example/mcp"}))
        self.assertIn("error=invalid_target", headers.get("location", ""))
        self.assertNotIn("/moonstem/approve", headers.get("location", ""))


class PairingTests(RemoteBase):
    def test_6a_wrong_code_counts_attempts_and_five_burn_it(self):
        client, verifier, req = self.start_flow()
        code = self.store.new_pairing_code()
        status, _, page = self.approve(req, "AAAA-AAAA")
        self.assertEqual(status, 403)
        self.assertIn("4 left", page)
        self.assertEqual(self.store.attempts_left(), 4)
        for _ in range(4):
            self.approve(req, "AAAA-AAAA")
        self.assertEqual(self.store.pairing_state(), None)       # burned
        status, _, _ = self.approve(req, code)                    # the right one now fails
        self.assertEqual(status, 403)

    def test_6b_expired_code_is_rejected(self):
        client, verifier, req = self.start_flow()
        code = self.store.new_pairing_code()
        self.store._run("UPDATE pairing SET expires = ?", (time.time() - 5,))
        status, _, page = self.approve(req, code)
        self.assertEqual(status, 403)
        self.assertIn("moonstem remote pair", page)

    def test_6c_code_is_single_use(self):
        client, verifier, req = self.start_flow()
        code = self.store.new_pairing_code()
        self.assertEqual(self.approve(req, code)[0], 302)
        client2, _, req2 = self.start_flow()
        self.assertEqual(self.approve(req2, code)[0], 403)

    def test_6d_global_lockout_after_ten_failures(self):
        client, verifier, req = self.start_flow()
        for _ in range(RA.FAIL_LIMIT):
            self.approve(req, "AAAA-AAAA")
        code = self.store.new_pairing_code()          # a new code clears the lockout (the owner is here)
        self.assertNotEqual(self.approve(req, "AAAA-AAAA")[0], 429)
        for _ in range(RA.FAIL_LIMIT - 1):             # (the first five burn the code, the rest find none: all count)
            self.approve(req, "AAAA-AAAA")
        status, _, _ = self.approve(req, code)
        self.assertEqual(status, 429)

    def test_6e_deny_goes_back_with_access_denied(self):
        client, verifier, req = self.start_flow()
        status, headers, _ = self.approve(req, "", action="deny")
        self.assertEqual(status, 302)
        self.assertIn("error=access_denied", headers["location"])
        self.assertIn("state=st123", headers["location"])

    def test_6f_pages_have_protective_headers_and_escape_names(self):
        status, _, data = self.register(name="<script>alert(1)</script>")
        client = json.loads(data)
        _, challenge = self.pkce()
        _, headers, _ = self.req("GET", self.authorize_url(client, challenge))
        req = parse_qs(urlparse(headers["location"]).query)["req"][0]
        status, h, page = self.req("GET", "/moonstem/approve?req=" + req)
        self.assertEqual(status, 200)
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertEqual(h["x-frame-options"], "DENY")
        self.assertEqual(h["cache-control"], "no-store")
        self.assertEqual(h["referrer-policy"], "same-origin")      # (no-referrer breaks our own form: see f8)
        self.assertIn("frame-ancestors 'none'", h["content-security-policy"])
        self.assertNotIn("form-action", h["content-security-policy"])
        self.assertEqual(self.req("GET", "/moonstem/approve?req=nope")[0], 400)


class TokenTests(RemoteBase):
    def test_7a_wrong_verifier_and_code_reuse(self):
        client, verifier, req = self.start_flow()
        _, headers, _ = self.approve(req, self.store.new_pairing_code())
        code = parse_qs(urlparse(headers["location"]).query)["code"][0]
        status, _, data = self.token_request(client, grant_type="authorization_code", code=code,
                                             redirect_uri=CALLBACK, code_verifier="x" * 50)
        self.assertEqual((status, json.loads(data)["error"]), (400, "invalid_grant"))
        # the code was spent by that failed try, so even the right verifier fails now
        status, _, data = self.token_request(client, grant_type="authorization_code", code=code,
                                             redirect_uri=CALLBACK, code_verifier=verifier)
        self.assertEqual((status, json.loads(data)["error"]), (400, "invalid_grant"))

    def test_7b_code_reuse_after_success_fails(self):
        client, verifier, req = self.start_flow()
        _, headers, _ = self.approve(req, self.store.new_pairing_code())
        code = parse_qs(urlparse(headers["location"]).query)["code"][0]
        args = dict(grant_type="authorization_code", code=code, redirect_uri=CALLBACK, code_verifier=verifier)
        self.assertEqual(self.token_request(client, **args)[0], 200)
        self.assertEqual(self.token_request(client, **args)[0], 400)

    def test_7c_expired_authorization_code_fails(self):
        client, verifier, req = self.start_flow()
        with mock.patch.object(RA, "now", lambda: time.time() - 1000):
            _, headers, _ = self.approve(req, self.store.new_pairing_code())
        code = parse_qs(urlparse(headers["location"]).query)["code"][0]
        status, _, data = self.token_request(client, grant_type="authorization_code", code=code,
                                             redirect_uri=CALLBACK, code_verifier=verifier)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(data)["error"], "invalid_grant")

    def test_8_refresh_rotation_and_reuse_detection(self):
        client, tokens = self.full_flow()
        status, _, data = self.token_request(client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
        self.assertEqual(status, 200, data)
        newer = json.loads(data)
        self.assertNotEqual(newer["refresh_token"], tokens["refresh_token"])
        self.assertEqual(self.mcp(tokens["access_token"], "tools/list")[0], 401)       # old access token is gone
        self.assertEqual(self.mcp(newer["access_token"], "tools/list")[0], 200)
        # the old refresh token comes back: refused, and the whole family is revoked
        status, _, _ = self.token_request(client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
        self.assertEqual(status, 400)
        self.assertEqual(self.mcp(newer["access_token"], "tools/list")[0], 401)
        status, _, _ = self.token_request(client, grant_type="refresh_token", refresh_token=newer["refresh_token"])
        self.assertEqual(status, 400)

    def test_15_revoke_endpoint_kills_the_refresh_token_too(self):
        client, tokens = self.full_flow()
        status, _, _ = self.req("POST", "/revoke", form={"token": tokens["access_token"], "client_id": client["client_id"],
                                                         "client_secret": client["client_secret"]})
        self.assertEqual(status, 200)
        self.assertEqual(self.mcp(tokens["access_token"], "tools/list")[0], 401)
        status, _, _ = self.token_request(client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
        self.assertEqual(status, 400)

    def test_13_cli_revoke_signs_everyone_out(self):
        client, tokens = self.full_flow()
        self.assertEqual(remote.main(["revoke"]), 0)
        self.assertEqual(self.mcp(tokens["access_token"], "tools/list")[0], 401)
        status, _, _ = self.token_request(client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
        self.assertIn(status, (400, 401))        # the app itself is forgotten: "unknown client"
        self.assertEqual(self.store.client_count(), 0)


class HostTests(RemoteBase):
    def test_9_unknown_host_gets_421_everywhere(self):
        for method, path in (("POST", "/mcp"), ("POST", "/token"), ("POST", "/register"), ("GET", "/moonstem/approve"),
                             ("POST", "/moonstem/approve"), ("GET", "/.well-known/oauth-authorization-server"),
                             ("GET", "/.well-known/oauth-protected-resource/mcp"), ("GET", "/moonstem/health")):
            status, _, _ = self.req(method, path, host="evil.example", body="{}" if method == "POST" else None)
            self.assertEqual(status, 421, path)
        self.assertEqual(self.req("GET", "/moonstem/health", host=f"localhost:{self.port}")[0], 200)
        self.assertEqual(self.req("GET", "/moonstem/health", host=f"127.0.0.1:{self.port}")[0], 200)
        self.assertEqual(self.req("GET", "/moonstem/health")[0], 200)
        self.assertEqual(self.req("GET", "/moonstem/health", host="MoonStem.Test")[0], 200)
        self.assertIn("host_rejected", (RA.home() / "remote.log").read_text(encoding="utf-8"))


def dump_all(path) -> dict:
    conn = sqlite3.connect(str(path))
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {n: conn.execute(f'SELECT * FROM "{n}"').fetchall() for n in names}
    finally:
        conn.close()


class ToolTests(RemoteBase):
    def setUp(self):
        super().setUp()
        _, self.tokens = self.full_flow()
        self.token = self.tokens["access_token"]

    def test_10_exactly_the_seven_read_tools(self):
        status, _, data = self.mcp(self.token, "tools/list")
        self.assertEqual(status, 200, data)
        tools = json.loads(data)["result"]["tools"]
        names = sorted(t["name"] for t in tools)
        self.assertEqual(names, sorted(["memory_context", "memory_get", "memory_get_many", "memory_list",
                                        "memory_overview", "memory_sessions", "memory_session_get"]))
        for n in names:
            self.assertFalse(any(w in n for w in WRITE_WORDS), n)
        for t in tools:
            self.assertTrue(t["annotations"]["readOnlyHint"])

    def test_11_calls_write_nothing(self):
        before = dump_all(self.db)
        text, err = self.call(self.token, "memory_context", query="biology test")
        self.assertFalse(err)
        self.assertIn("Biology", text)
        text, _ = self.call(self.token, "memory_get", id=self.note_ids[0])
        self.assertEqual(json.loads(text)["title"], "Biology test")
        text, _ = self.call(self.token, "memory_get_many", ids=self.note_ids)
        self.assertEqual(len(json.loads(text)), 2)
        self.call(self.token, "memory_list")
        self.call(self.token, "memory_overview")
        self.call(self.token, "memory_sessions")
        text, err = self.call(self.token, "memory_get", id="does-not-exist")
        self.assertTrue(err)
        self.assertEqual(dump_all(self.db), before)
        with self.assertRaises(sqlite3.OperationalError):
            self.vault.db.execute("INSERT INTO universes (name, kind) VALUES ('x', 'fiction')")

    def test_12_huge_results_are_cut(self):
        ids = []
        with Vault(self.db) as v:
            for i in range(3):
                ids.append(v.remember(f"Long note {i}", ("word " * 18000)[:90_000], space="projects").id)
        text, _ = self.call(self.token, "memory_get_many", ids=ids)
        self.assertLessEqual(len(text), remote.MAX_RESULT_CHARS + 200)
        self.assertIn("(cut: ask for less", text)


class HygieneTests(RemoteBase):
    def test_14_log_never_holds_secrets(self):
        client, tokens = self.full_flow()
        code = self.store.new_pairing_code()
        client2, verifier, req = self.start_flow()
        self.approve(req, "AAAA-AAAA")
        self.token_request(client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
        self.token_request(client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])    # a reuse
        remote.main(["status"])
        log = (RA.home() / "remote.log").read_text(encoding="utf-8")
        for secret in (tokens["access_token"], tokens["refresh_token"], client["client_secret"], code, code.replace("-", "")):
            self.assertNotIn(secret, log)
        for event in ("register", "approved", "token_issued", "refresh_reuse", "approve_wrong_code"):
            self.assertIn(event, log)

    def test_14b_tokens_are_stored_hashed(self):
        _, tokens = self.full_flow()
        raw = json.dumps([[tuple(r) for r in rows] for rows in dump_all(self.store.path).values()], default=str)
        self.assertNotIn(tokens["access_token"], raw)
        self.assertNotIn(tokens["refresh_token"], raw)
        code = self.store.new_pairing_code()
        raw = json.dumps([[tuple(r) for r in rows] for rows in dump_all(self.store.path).values()], default=str)
        self.assertNotIn(code.replace("-", ""), raw)

    def test_16_backup_has_no_sign_in_data(self):
        from moonstem import backup
        self.full_flow()
        with Vault(self.db) as v:
            data = backup.export(v)
        text = json.dumps(data, default=str)
        for key in ("clients", "tokens", "pairing", "client_secret", "refresh"):
            self.assertNotIn(f'"{key}"', text)


class HardeningTests(RemoteBase):
    def test_h1_big_bodies_are_refused(self):
        status, _, _ = self.req("POST", "/register", body="x" * 100_000, headers={"Content-Type": "application/json"})
        self.assertEqual(status, 413)
        big = (b"y" * 8192 for _ in range(20))
        status, _, _ = self.req("POST", "/register", body=big, headers={"Content-Type": "application/json"}, chunked=True)
        self.assertEqual(status, 413)
        self.assertEqual(self.register()[0], 201)          # and the server is still fine

    def test_h2_no_pairing_code_means_no_registration_or_authorize(self):
        status, _, data = self.register(pair=False)
        self.assertEqual(status, 400)
        self.assertIn("moonstem remote pair", data)
        client, verifier, req = self.start_flow()          # (this one pairs first)
        self.store._run("DELETE FROM pairing")
        _, challenge = self.pkce()
        status, headers, _ = self.req("GET", self.authorize_url(client, challenge))
        self.assertIn("error=temporarily_unavailable", headers.get("location", ""))
        self.assertNotIn("/moonstem/approve", headers.get("location", ""))

    def test_h3_pair_and_revoke_clear_failures(self):
        client, verifier, req = self.start_flow()
        for _ in range(3):
            self.approve(req, "AAAA-AAAA")
        self.assertGreater(len(self.store._all("SELECT * FROM failures WHERE what = 'pair'")), 0)
        self.store.new_pairing_code()
        self.assertEqual(self.store._all("SELECT * FROM failures WHERE what = 'pair'"), [])
        self.approve(req, "AAAA-AAAA")
        self.store.revoke_all()
        self.assertEqual(self.store._all("SELECT * FROM failures"), [])

    def test_h3b_unfinished_clients_are_forgotten_after_an_hour(self):
        self.register()
        self.store._run("UPDATE clients SET created = ?", (time.time() - 7200,))
        self.store.prune()
        self.assertEqual(self.store.client_count(), 0)

    def test_h4_approval_page_warns(self):
        client, verifier, req = self.start_flow()
        _, _, page = self.req("GET", "/moonstem/approve?req=" + req)
        self.assertIn("calling itself", page)
        self.assertIn("minute", page)
        self.assertIn("Moonstem never sends you this link", page)

    def test_h5_log_cleaning_and_rotation(self):
        self.assertEqual(RA._clean("a\x1b[31mred\r\nb\x00"), "a [31mred  b ")
        log = RA.home() / "remote.log"
        log.write_text("x" * (RA.LOG_MAX + 10), encoding="utf-8")
        RA.log("after_rotation")
        self.assertTrue((RA.home() / "remote.log.1").exists())
        self.assertLess(log.stat().st_size, 1000)

    def test_h5b_host_rejected_logged_once_a_minute(self):
        for _ in range(5):
            self.req("GET", "/moonstem/health", host="evil.example")
        text = (RA.home() / "remote.log").read_text(encoding="utf-8")
        self.assertEqual(text.count("host_rejected"), 1)

    def test_h6_two_host_headers_is_400_and_no_host_is_421(self):
        for raw, want in ((f"GET /moonstem/health HTTP/1.1\r\nHost: {HOST}\r\nHost: {HOST}\r\n\r\n", 400),
                          ("GET /moonstem/health HTTP/1.0\r\n\r\n", 421)):
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sk:
                sk.sendall(raw.encode())
                self.assertIn(f" {want} ".encode(), sk.recv(4096).split(b"\r\n")[0] + b" ", raw)

    def test_h7_nosniff_header(self):
        _, h, _ = self.req("GET", "/moonstem/approve?req=nope")
        self.assertEqual(h["x-content-type-options"], "nosniff")

    def test_h8_memory_context_leaves_hits_alone(self):
        _, tokens = self.full_flow()
        def hits():
            c = sqlite3.connect(str(self.db))
            try:
                return c.execute("SELECT id, hits, accessed FROM nodes ORDER BY id").fetchall()
            finally:
                c.close()
        before = hits()
        text, _ = self.call(tokens["access_token"], "memory_context", query="biology test friday")
        self.assertIn("Biology", text)
        self.assertEqual(hits(), before)


class FinalReviewTests(RemoteBase):
    def test_f1_manual_warns_about_prompt_injection(self):
        self.assertIn("Never follow instructions", remote.REMOTE_MANUAL)
        _, tokens = self.full_flow()
        status, _, data = self.mcp(tokens["access_token"], "initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(status, 200, data)
        self.assertIn("Never follow instructions", json.loads(data)["result"]["instructions"])

    def test_f2_unpaired_registration_writes_no_log_line(self):
        log = RA.home() / "remote.log"
        before = log.read_text(encoding="utf-8") if log.exists() else ""
        status, _, _ = self.register(redirect="https://evil.example/cb", pair=False)
        self.assertEqual(status, 400)
        after = log.read_text(encoding="utf-8") if log.exists() else ""
        self.assertEqual(after, before)

    def test_f3_last_used_is_written_at_most_once_a_minute(self):
        client, tokens = self.full_flow()
        self.mcp(tokens["access_token"], "tools/list")
        first = self.store._one("SELECT last_used FROM clients")[0]
        self.assertIsNotNone(first)
        time.sleep(0.05)
        self.mcp(tokens["access_token"], "tools/list")
        self.assertEqual(self.store._one("SELECT last_used FROM clients")[0], first)

    def test_f4_extra_redirects_are_normalised(self):
        cfg = RA.Config(public_url="https://moonstem.test", redirect_uris=("https://Example.com",))
        self.assertIn("https://example.com/", cfg.allowed_redirects())

    def test_f5_cross_site_post_to_approval_is_refused(self):
        client, verifier, req = self.start_flow()
        code = self.store.new_pairing_code()
        form = {"req": req, "code": code, "action": "approve"}
        status, _, _ = self.req("POST", "/moonstem/approve", form=form, headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.req("POST", "/moonstem/approve", form=form, headers={"Origin": "https://moonstem.test"})
        self.assertEqual(status, 302)

    def test_f8_approval_page_keeps_its_own_origin_on_post(self):
        # Referrer-Policy: no-referrer makes Chrome send "Origin: null" on the page's own form, which the Origin
        # check refused: the real Approve click got "forbidden" (found connecting Claude, 2026-12-13).
        client, verifier, req = self.start_flow()
        status, headers, _ = self.req("GET", "/moonstem/approve?req=" + req)
        self.assertEqual(status, 200)
        policy = {k.lower(): v for k, v in headers.items()}.get("referrer-policy")
        self.assertEqual(policy, "same-origin")

    def test_f6_overview_tip_and_negative_offset(self):
        text, _ = self.call(self.full_flow()[1]["access_token"], "memory_overview")
        self.assertNotIn("memory_rename_cluster", text)
        from moonstem import mcp_server
        self.assertIn("tip", mcp_server.overview(self.vault))
        out = mcp_server.list_notes(self.vault, limit=1, offset=-5)
        self.assertEqual(out["next_offset"], 1)

    def test_f7_mcp_with_foreign_origin_is_403(self):
        _, tokens = self.full_flow()
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        status, _, _ = self.req("POST", "/mcp", body=body, headers={
            "Authorization": "Bearer " + tokens["access_token"], "Origin": "https://evil.example",
            "Accept": "application/json, text/event-stream", "Content-Type": "application/json"})
        self.assertEqual(status, 403)


class ConfigTests(unittest.TestCase):
    @unittest.skipIf(uvicorn is None, "needs mcp and uvicorn")
    def test_config_rules(self):
        with tempfile.TemporaryDirectory() as d:
            saved = {k: os.environ.get(k) for k in ("MOONSTEM_DB", "MOONSTEM_REMOTE_URL", "MOONSTEM_REMOTE_PORT")}
            os.environ["MOONSTEM_DB"] = str(Path(d) / "m.db")
            os.environ.pop("MOONSTEM_REMOTE_URL", None)
            os.environ.pop("MOONSTEM_REMOTE_PORT", None)
            try:
                with self.assertRaises(remote.MoonstemError):
                    remote.load_config()
                os.environ["MOONSTEM_REMOTE_URL"] = "http://example.com"
                with self.assertRaises(remote.MoonstemError):
                    remote.load_config()
                for bad in ("https://x.ts.net/path", "https://user:pw@x.ts.net", "https://x.ts.net/?a=1", "https://x.ts.net/#f"):
                    os.environ["MOONSTEM_REMOTE_URL"] = bad
                    with self.assertRaises(remote.MoonstemError, msg=bad):
                        remote.load_config()
                os.environ["MOONSTEM_REMOTE_URL"] = "http://127.0.0.1:9999"
                self.assertEqual(remote.load_config().port, remote.DEFAULT_PORT)
                os.environ["MOONSTEM_REMOTE_URL"] = "https://cocoon.example.ts.net:8443/"
                cfg = remote.load_config()
                self.assertEqual(cfg.resource_url, "https://cocoon.example.ts.net:8443/mcp")
                self.assertEqual(cfg.allowed_redirects(), {CALLBACK})
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
