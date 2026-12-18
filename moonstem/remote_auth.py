"""Sign-in for `moonstem remote`: Moonstem is its own small OAuth server.

Claude Duet (in Anthropic's cloud) connects to the remote memory like this:

  1. it registers itself (DCR)                         -> /register
  2. it sends you to the approval page                 -> /authorize -> /moonstem/approve
  3. you type the one-time code from `moonstem remote pair` -> the page sends Duet back with an authorization code
  4. Duet swaps the code (plus its PKCE secret) for tokens -> /token
  5. every memory request carries the access token; when it expires Duet swaps the refresh token for a new pair.

Secrets here are only ever stored as hashes (tokens, the pairing code), and nothing secret is ever written to
the log. The one exception, forced by the MCP library: a client's own secret is stored as given, because the
library compares it directly.
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import html
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
                                      RefreshToken, RegistrationError, TokenError, construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from .db import default_path

ACCESS_TTL = 3600                 # seconds an access token lives
REFRESH_TTL = 30 * 86400
CODE_TTL = 300                    # an authorization code must be swapped within 5 minutes
PENDING_TTL = 600                 # time to type the pairing code on the approval page
PAIR_TTL = 600                    # a pairing code works for 10 minutes
PAIR_MAX_ATTEMPTS = 5
FAIL_LIMIT = 10                   # wrong codes in FAIL_WINDOW before the page locks (global: Funnel makes every caller 127.0.0.1)
FAIL_WINDOW = 15 * 60
MAX_CLIENTS = 20
MAX_REG_PER_HOUR = 10
MAX_PENDING = 20
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"    # no I, L, O, 0, 1: easy to read out and type
DEFAULT_REDIRECTS = ("https://claude.ai/api/mcp/auth_callback",)    # only Claude's own callback, unless remote.json adds more
MAX_FORM = 8192

_xff: contextvars.ContextVar[str] = contextvars.ContextVar("moonstem_xff", default="")


def now() -> float:
    return time.time()


def home() -> Path:
    return default_path().parent


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _clean(value) -> str:
    """One printable line, whatever a client sends: control characters (new lines, terminal escape codes) become spaces."""
    return "".join(c if c.isprintable() else " " for c in str(value))[:200]


LOG_MAX = 1_000_000               # bytes: remote.log is rotated at this size, keeping one older copy (remote.log.1)


def log(event: str, **fields) -> None:
    """One line per event in ~/.moonstem/remote.log. Callers must never pass a token, code or secret."""
    parts = [time.strftime("%Y-%m-%d %H:%M:%S"), event]
    parts += [f"{k}={_clean(v)}" for k, v in fields.items() if v not in (None, "")]
    xff = _xff.get()
    if xff:
        parts.append(f"xff={_clean(xff)}")
    try:
        f = home() / "remote.log"
        f.parent.mkdir(parents=True, exist_ok=True)
        try:
            if f.stat().st_size > LOG_MAX:
                os.replace(f, f.with_name("remote.log.1"))
        except OSError:
            pass
        with open(f, "a", encoding="utf-8") as fh:
            fh.write("  ".join(parts) + "\n")
    except OSError:
        pass


@dataclass
class Config:
    public_url: str
    port: int = 47816
    redirect_uris: tuple = ()
    resource_url: str = field(init=False)

    def __post_init__(self):
        self.public_url = self.public_url.rstrip("/")
        self.resource_url = self.public_url + "/mcp"

    def allowed_redirects(self) -> set[str]:
        from pydantic import AnyUrl
        return {str(AnyUrl(u)) for u in (*DEFAULT_REDIRECTS, *self.redirect_uris)}      # spelled the way the library spells them


# ------------------------------------------------------------------------------------ the store
class Store:
    """Clients, token hashes and the pairing code, in their own SQLite file (never in the memory database,
    so a memory backup or a sync can't carry sign-ins along)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
            os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600))
            os.chmod(self.path, 0o600)
        self.lock = threading.Lock()
        self._touched: dict[str, float] = {}
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=5.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS clients (client_id TEXT PRIMARY KEY, info_json TEXT NOT NULL, name TEXT,
                                                created REAL NOT NULL, last_used REAL);
            CREATE TABLE IF NOT EXISTS tokens (hash TEXT PRIMARY KEY, kind TEXT NOT NULL, client_id TEXT NOT NULL,
                                               family TEXT NOT NULL, scopes TEXT NOT NULL DEFAULT '', resource TEXT,
                                               expires REAL NOT NULL, created REAL NOT NULL, used REAL);
            CREATE INDEX IF NOT EXISTS tokens_family ON tokens(family);
            CREATE TABLE IF NOT EXISTS pairing (id INTEGER PRIMARY KEY CHECK (id = 1), hash TEXT NOT NULL,
                                                expires REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS failures (at REAL NOT NULL, what TEXT NOT NULL);
        """)
        self.db.commit()
        self.prune()

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def _run(self, sql: str, args=()) -> sqlite3.Cursor:
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _all(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def _one(self, sql: str, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchone()

    def prune(self) -> None:
        t, day = now(), 86400
        with self.lock:
            self.db.execute("DELETE FROM tokens WHERE expires < ?", (t - day,))
            self.db.execute("DELETE FROM clients WHERE created < ? AND client_id NOT IN (SELECT client_id FROM tokens)",
                            (t - 3600,))      # an app that never finished signing in is forgotten after an hour
            self.db.execute("DELETE FROM failures WHERE at < ?", (t - day,))
            self.db.execute("DELETE FROM pairing WHERE expires < ?", (t - day,))
            self.db.commit()

    # clients
    def add_client(self, client_id: str, info_json: str, name: str | None) -> None:
        self._run("INSERT INTO clients (client_id, info_json, name, created) VALUES (?,?,?,?)",
                  (client_id, info_json, name, now()))
        self.prune()

    def client_json(self, client_id: str) -> str | None:
        r = self._one("SELECT info_json FROM clients WHERE client_id = ?", (client_id,))
        return r["info_json"] if r else None

    def client_name(self, client_id: str) -> str | None:
        r = self._one("SELECT name FROM clients WHERE client_id = ?", (client_id,))
        return r["name"] if r else None

    def client_count(self) -> int:
        return self._one("SELECT COUNT(*) FROM clients")[0]

    def clients(self) -> list[sqlite3.Row]:
        return self._all("SELECT client_id, name, created, last_used FROM clients ORDER BY created")

    def registrations_last_hour(self) -> int:
        return self._one("SELECT COUNT(*) FROM failures WHERE what = 'register' AND at > ?", (now() - 3600,))[0]

    def note_registration(self) -> None:
        self._run("INSERT INTO failures (at, what) VALUES (?, 'register')", (now(),))

    def touch_client(self, client_id: str) -> None:
        """Note that an app was used: at most once a minute per app (not a database write per request)."""
        t = now()
        if t - self._touched.get(client_id, 0) < 60:
            return
        self._touched[client_id] = t
        self._run("UPDATE clients SET last_used = ? WHERE client_id = ?", (now(), client_id))

    # tokens
    def put_token(self, token: str, kind: str, client_id: str, family: str, scopes: list[str],
                  resource: str | None, ttl: int) -> None:
        t = now()
        self._run("INSERT INTO tokens (hash, kind, client_id, family, scopes, resource, expires, created) "
                  "VALUES (?,?,?,?,?,?,?,?)",
                  (hash_secret(token), kind, client_id, family, " ".join(scopes), resource, t + ttl, t))

    def token(self, token: str, kind: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM tokens WHERE hash = ? AND kind = ?", (hash_secret(token), kind))

    def mark_used(self, token: str) -> bool:
        """Atomically claim a refresh token: True for exactly one caller."""
        return self._run("UPDATE tokens SET used = ? WHERE hash = ? AND kind = 'refresh' AND used IS NULL",
                         (now(), hash_secret(token))).rowcount == 1

    def family_of(self, token: str) -> str | None:
        r = self._one("SELECT family FROM tokens WHERE hash = ?", (hash_secret(token),))
        return r["family"] if r else None

    def delete_family(self, family: str, kind: str | None = None) -> None:
        if kind:
            self._run("DELETE FROM tokens WHERE family = ? AND kind = ?", (family, kind))
        else:
            self._run("DELETE FROM tokens WHERE family = ?", (family,))

    def active_tokens(self) -> int:
        return self._one("SELECT COUNT(*) FROM tokens WHERE kind = 'access' AND expires > ?", (now(),))[0]

    def revoke_all(self) -> None:
        with self.lock:
            for t in ("clients", "tokens", "pairing", "failures"):
                self.db.execute(f"DELETE FROM {t}")
            self.db.commit()

    # pairing code
    def new_pairing_code(self) -> str:
        """A fresh one-time code (shown XXXX-XXXX); it replaces any earlier one."""
        raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        self._run("DELETE FROM failures WHERE what = 'pair'")      # the owner is here: wrong guesses so far no longer lock the page
        self._run("INSERT OR REPLACE INTO pairing (id, hash, expires, attempts) VALUES (1, ?, ?, 0)",
                  (hash_secret(raw), now() + PAIR_TTL))
        return raw[:4] + "-" + raw[4:]

    def pairing_state(self) -> tuple[float, int] | None:
        r = self._one("SELECT expires, attempts FROM pairing WHERE id = 1")
        return (r["expires"], r["attempts"]) if r else None

    def pairing_active(self) -> bool:
        st = self.pairing_state()
        return st is not None and st[0] > now()

    def attempts_left(self) -> int:
        st = self.pairing_state()
        return max(0, PAIR_MAX_ATTEMPTS - st[1]) if st else 0

    def check_pairing(self, code: str) -> str:
        """'ok' (and the code is used up), 'wrong', 'expired', 'none' or 'locked'."""
        norm = (code or "").upper().replace("-", "").replace(" ", "")
        t = now()
        with self.lock:
            fails = self.db.execute("SELECT COUNT(*) FROM failures WHERE what = 'pair' AND at > ?",
                                    (t - FAIL_WINDOW,)).fetchone()[0]
            if fails >= FAIL_LIMIT:
                return "locked"
            row = self.db.execute("SELECT hash, expires, attempts FROM pairing WHERE id = 1").fetchone()
            result = "none"
            if row is None:
                pass
            elif row["expires"] < t:
                self.db.execute("DELETE FROM pairing WHERE id = 1")
                result = "expired"
            elif hmac.compare_digest(hash_secret(norm), row["hash"]):
                self.db.execute("DELETE FROM pairing WHERE id = 1")
                result = "ok"
            else:
                result = "wrong"
                if row["attempts"] + 1 >= PAIR_MAX_ATTEMPTS:
                    self.db.execute("DELETE FROM pairing WHERE id = 1")
                else:
                    self.db.execute("UPDATE pairing SET attempts = attempts + 1 WHERE id = 1")
            if result != "ok":
                self.db.execute("INSERT INTO failures (at, what) VALUES (?, 'pair')", (t,))
            self.db.commit()
            return result


# ------------------------------------------------------------------------------------ the provider
class MoonstemOAuthProvider:
    """What the MCP library asks of an OAuth server (its OAuthAuthorizationServerProvider protocol)."""

    def __init__(self, store: Store, cfg: Config):
        self.store, self.cfg = store, cfg
        self.pending: dict[str, tuple[str, AuthorizationParams, float]] = {}    # approval page requests, in memory
        self.codes: dict[str, AuthorizationCode] = {}                           # authorization codes by hash, in memory

    # -- helpers
    def _redirect_ok(self, uri) -> bool:
        return str(uri) in self.cfg.allowed_redirects()

    def _drop_expired(self) -> None:
        t = now()
        for k in [k for k, v in self.pending.items() if t - v[2] > PENDING_TTL]:
            del self.pending[k]
        for k in [k for k, v in self.codes.items() if v.expires_at < t]:
            del self.codes[k]

    def _issue(self, client_id: str, family: str, scopes: list[str], resource: str | None) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.store.put_token(access, "access", client_id, family, scopes, resource, ACCESS_TTL)
        self.store.put_token(refresh, "refresh", client_id, family, scopes, resource, REFRESH_TTL)
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL, refresh_token=refresh,
                          scope=" ".join(scopes) or None)

    # -- clients
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        raw = self.store.client_json(client_id)
        return OAuthClientInformationFull.model_validate_json(raw) if raw else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not self.store.pairing_active():       # nobody is pairing right now: don't let strangers register or burn the lock
            raise RegistrationError("invalid_client_metadata", "run moonstem remote pair first")   # (no log line: unpaired spam writes nothing)
        uris = client_info.redirect_uris or []
        if not uris or not all(self._redirect_ok(u) for u in uris):
            log("register_refused", why="redirect_uri", client_name=client_info.client_name)
            raise RegistrationError("invalid_redirect_uri", "redirect_uri is not allowed for this server")
        if self.store.client_count() >= MAX_CLIENTS or self.store.registrations_last_hour() >= MAX_REG_PER_HOUR:
            log("register_refused", why="too_many", client_name=client_info.client_name)
            raise RegistrationError("invalid_client_metadata",
                                    "too many registrations; the owner can run `moonstem remote revoke` to clear them")
        self.store.note_registration()
        self.store.add_client(client_info.client_id, client_info.model_dump_json(), client_info.client_name)
        log("register", client_id=client_info.client_id, client_name=client_info.client_name)

    # -- authorization
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not self._redirect_ok(params.redirect_uri):
            raise AuthorizeError("invalid_request", "redirect_uri is not allowed")
        if params.resource and params.resource.rstrip("/") not in (self.cfg.resource_url, self.cfg.public_url):
            raise AuthorizeError("invalid_target", "unknown resource")
        if not self.store.pairing_active():
            raise AuthorizeError("temporarily_unavailable", "run moonstem remote pair first")
        self._drop_expired()
        if len(self.pending) >= MAX_PENDING:
            raise AuthorizeError("temporarily_unavailable", "too many sign-ins waiting; try again in a few minutes")
        req = secrets.token_urlsafe(32)
        self.pending[req] = (client.client_id, params, now())
        log("authorize", client_id=client.client_id, client_name=client.client_name)
        return f"{self.cfg.public_url}/moonstem/approve?req={req}"

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        code = self.codes.pop(hash_secret(authorization_code), None)    # single use, even if the PKCE check fails next
        if code is None or code.client_id != client.client_id:
            return None
        return code

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        tokens = self._issue(client.client_id, secrets.token_urlsafe(16), authorization_code.scopes,
                             authorization_code.resource)
        log("token_issued", client_id=client.client_id, client_name=client.client_name)
        return tokens

    # -- refresh
    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        row = self.store.token(refresh_token, "refresh")
        if row is None or row["client_id"] != client.client_id:
            return None
        if row["used"] is not None:       # an already-swapped refresh token came back: someone copied it
            self.store.delete_family(row["family"])
            log("refresh_reuse", client_id=client.client_id, client_name=client.client_name)
            return None
        if row["expires"] < now():
            return None
        return RefreshToken(token=refresh_token, client_id=row["client_id"], scopes=row["scopes"].split(),
                            expires_at=int(row["expires"]), resource=row["resource"])

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        row = self.store.token(refresh_token.token, "refresh")
        if row is None or not self.store.mark_used(refresh_token.token):     # lost a race = a reuse
            if row is not None:
                self.store.delete_family(row["family"])
                log("refresh_reuse", client_id=client.client_id, client_name=client.client_name)
            raise TokenError("invalid_grant", "refresh token is not valid")
        self.store.delete_family(row["family"], "access")
        tokens = self._issue(client.client_id, row["family"], scopes, row["resource"])
        log("token_refreshed", client_id=client.client_id, client_name=client.client_name)
        return tokens

    # -- using and revoking tokens
    async def load_access_token(self, token: str) -> AccessToken | None:
        row = self.store.token(token, "access")
        if row is None or row["expires"] < now():
            return None
        if self.store.client_json(row["client_id"]) is None:
            return None
        self.store.touch_client(row["client_id"])
        return AccessToken(token=token, client_id=row["client_id"], scopes=row["scopes"].split(),
                           expires_at=int(row["expires"]), resource=row["resource"])

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        family = self.store.family_of(token.token)
        if family:
            self.store.delete_family(family)
            log("revoked", client_id=token.client_id)

    # -- the approval page
    async def approve_get(self, request: Request):
        _xff.set(request.headers.get("x-forwarded-for", ""))
        req = request.query_params.get("req", "")
        self._drop_expired()
        entry = self.pending.get(req)
        if entry is None:
            return _page("This sign-in link has expired. Start again from Claude.", status=400)
        return self._form(req, entry)

    def _form(self, req: str, entry, message: str = "", status: int = 200):
        client_id, params, _ = entry
        name = self.store.client_name(client_id) or "(unnamed app)"
        host = urlparse(str(params.redirect_uri)).netloc
        mins = max(0, int((now() - entry[2]) // 60))
        ago = "less than a minute ago" if mins < 1 else f"{mins} minute(s) ago"
        body = (f"<h1>Let this app read your Moonstem memory?</h1>"
                f"<p>An app calling itself &ldquo;<b>{html.escape(name)}</b>&rdquo; wants read-only access. "
                f"This request started {ago}. It will send you back to <b>{html.escape(host)}</b>.</p>"
                f"<p class=err><b>Only approve if you pressed Connect in your own Claude in the last few minutes. "
                f"Moonstem never sends you this link.</b></p>"
                f"{'<p class=err>' + html.escape(message) + '</p>' if message else ''}"
                f"<p>Run <code>moonstem remote pair</code> on the computer that hosts Moonstem and type the code it shows.</p>"
                f"<form method=post action=/moonstem/approve>"
                f"<input type=hidden name=req value=\"{html.escape(req, quote=True)}\">"
                f"<input name=code autocomplete=off autofocus placeholder=XXXX-XXXX size=12>"
                f"<p><button name=action value=approve>Approve</button> "
                f"<button name=action value=deny>Deny</button></p></form>")
        return _page(body, status=status)

    async def approve_post(self, request: Request):
        _xff.set(request.headers.get("x-forwarded-for", ""))
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_FORM:
                return _page("Request too large.", status=413)
        form = {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}
        req = form.get("req", "")
        self._drop_expired()
        entry = self.pending.get(req)
        if entry is None:
            return _page("This sign-in link has expired. Start again from Claude.", status=400)
        client_id, params, _ = entry
        client_name = self.store.client_name(client_id)
        if client_name is None and self.store.client_json(client_id) is None:
            self.pending.pop(req, None)
            return _page("This app is no longer registered. Start again from Claude.", status=400)
        redirect = str(params.redirect_uri)
        if form.get("action") == "deny":
            self.pending.pop(req, None)
            log("approve_denied", client_id=client_id, client_name=client_name)
            return _redirect(construct_redirect_uri(redirect, error="access_denied", state=params.state))
        result = self.store.check_pairing(form.get("code", ""))
        if result == "locked":
            log("approve_locked", client_id=client_id, client_name=client_name)
            return _page("Too many wrong codes. Wait 15 minutes, then run <code>moonstem remote pair</code> again.",
                         status=429)
        if result == "wrong":
            left = self.store.attempts_left()
            log("approve_wrong_code", client_id=client_id, client_name=client_name)
            if left == 0:
                return _page("Wrong code. That code is used up: run <code>moonstem remote pair</code> for a new one.",
                             status=403)
            return self._form(req, entry, f"Wrong code ({left} left).", status=403)
        if result in ("expired", "none"):
            log("approve_no_code", client_id=client_id, client_name=client_name, why=result)
            return _page("No valid code. Run <code>moonstem remote pair</code> for a new one, then start again.",
                         status=403)
        self.pending.pop(req, None)
        code = secrets.token_urlsafe(32)
        self.codes[hash_secret(code)] = AuthorizationCode(
            code=hash_secret(code), scopes=params.scopes or [], expires_at=now() + CODE_TTL, client_id=client_id,
            code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=params.resource)
        log("approved", client_id=client_id, client_name=client_name)
        return _redirect(construct_redirect_uri(redirect, code=code, state=params.state))


SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # same-origin, not no-referrer: with no-referrer Chrome sends "Origin: null" on our own form post, which the
    # Origin check below then refuses. same-origin still sends nothing to other sites (claude.ai never sees the URL).
    "Referrer-Policy": "same-origin",
    # no form-action: Chrome applies it to the redirect that follows the form post
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
}


def _page(body: str, status: int = 200) -> HTMLResponse:
    doc = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
           "<title>Moonstem</title><style>body{font:16px system-ui;max-width:32em;margin:3em auto;padding:0 1em;"
           "background:#111;color:#eee}input,button{font:inherit;padding:.4em .7em}.err{color:#f88}</style>"
           f"{body}")
    return HTMLResponse(doc, status_code=status, headers=SECURITY_HEADERS)


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=302, headers=SECURITY_HEADERS)


# ------------------------------------------------------------------------------------ Host check
MAX_BODY_OTHER = 64 * 1024        # bytes: sign-in requests are tiny; only /mcp may be bigger (the MCP library caps that one)


class _TooBig(Exception):
    pass


class HostGuard:
    """Answer only requests addressed to our own names (421 otherwise), on every path, and refuse big bodies
    anywhere except /mcp.

    Why the Host check: a web page can trick a browser into sending requests to a service by an unexpected name
    (DNS rebinding). The library's own check covers only /mcp; this wraps the whole app.
    Why the size limit: without one, a stranger could send a gigabyte to /register and use up memory."""

    def __init__(self, app, allowed: set[str], origin: str | None = None):
        self.app, self.allowed, self.origin = app, {a.lower() for a in allowed}, origin
        self._last_logged = 0.0

    async def _reply(self, send, status: int, text: str) -> None:
        body = text.encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        raw = [(k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in scope.get("headers", [])]
        headers = dict(raw)
        _xff.set(headers.get("x-forwarded-for", ""))
        if scope["type"] != "http":
            return
        hosts = [v for k, v in raw if k == "host"]
        if len(hosts) > 1:
            return await self._reply(send, 400, "bad request")
        host = hosts[0].lower() if hosts else ""
        if host not in self.allowed:
            if time.monotonic() - self._last_logged > 60 or not self._last_logged:    # one line a minute: no log flooding
                self._last_logged = time.monotonic()
                log("host_rejected", host=host)
            return await self._reply(send, 421, "misdirected request")
        sent_origin = headers.get("origin")
        if (scope.get("method") == "POST" and scope.get("path") == "/moonstem/approve" and sent_origin is not None
                and self.origin and sent_origin.lower() != self.origin.lower()):
            log("approve_bad_origin", origin=sent_origin)     # a page on another site posting our form
            return await self._reply(send, 403, "forbidden")
        if scope.get("path") == "/mcp":
            return await self.app(scope, receive, send)
        try:
            if int(headers.get("content-length", "0") or 0) > MAX_BODY_OTHER:
                return await self._reply(send, 413, "request too large")
        except ValueError:
            return await self._reply(send, 400, "bad request")
        seen = 0
        done = False

        async def counting_receive():
            nonlocal seen, done
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > MAX_BODY_OTHER:
                    if not done:
                        done = True
                        await self._reply(send, 413, "request too large")
                    raise _TooBig()
            return msg

        async def guarded_send(msg):
            if not done:                      # after our 413, drop anything the app tries to say
                await send(msg)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except _TooBig:
            pass
