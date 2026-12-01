"""Background Moonstem: a small local service that keeps everything loaded between messages.

Starting Python + Moonstem + numpy for every message costs seconds on some machines. Instead,
one long-running process keeps the memory open with full meaning search loaded, and the
per-message hook just asks it over HTTP, using curl (~20 ms) instead of starting Python.

  hook (curl) ──POST /hook──► this service (127.0.0.1 only, secret key required) ──► memory block

Safety and lifecycle
  * listens on 127.0.0.1 (this computer only) and requires a secret key header, kept in
    ~/.moonstem/daemon.header. Browsers can't add that header to a cross-site request, so
    websites can't read your memory either.
  * read-only: it never changes the memory. Saving still goes through Claude's memory tools.
  * one instance: the port can only be taken once; a second copy simply exits.
  * cleans up after itself: quits after IDLE_SECONDS without requests, and as soon as
    Moonstem's code changes (the next message starts a fresh one), so it never runs stale code.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .db import PATH_SETTINGS, default_path, leave_caller_folder

DEFAULT_PORT = 47815


def port() -> int:
    """Where the service listens on 127.0.0.1 (override with MOONSTEM_DAEMON_PORT)."""
    return int(os.environ.get("MOONSTEM_DAEMON_PORT", DEFAULT_PORT))

IDLE_SECONDS = int(os.environ.get("MOONSTEM_DAEMON_IDLE", "1800"))   # 30 minutes
CHECK_EVERY = float(os.environ.get("MOONSTEM_DAEMON_CHECK", "10"))
HEADER = "X-Moonstem-Token"


def home() -> Path:
    return default_path().parent


def header_file() -> Path:
    return home() / "daemon.header"


def state_file() -> Path:
    return home() / "daemon.json"


def token(create: bool = False) -> str | None:
    """The secret key, stored as a ready-made curl header line: 'X-Moonstem-Token: <key>'."""
    f = header_file()
    if f.exists():
        return f.read_text(encoding="utf-8").split(":", 1)[1].strip()
    if not create:
        return None
    key = secrets.token_urlsafe(24)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f"{HEADER}: {key}\n", encoding="utf-8")
    return key


def code_stamp() -> float:
    """Newest modification time of Moonstem's own code: changes when the code is edited/updated."""
    return max(p.stat().st_mtime for p in Path(__file__).parent.glob("*.py"))


# ------------------------------------------------------------------------------------ the service
class Service(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False      # on Windows, reuse would let two copies share the port

    def __init__(self, vault, key: str, port: int):
        super().__init__(("127.0.0.1", port), Handler)
        self.vault, self.key = vault, key
        self.lock = threading.Lock()  # one search at a time on the shared connection
        self.last = time.time()
        self.stamp = code_stamp()


class Handler(BaseHTTPRequestHandler):
    server: Service

    def log_message(self, *args):     # no console spam
        pass

    def _reply(self, code: int, body: str = "", ctype: str = "application/json") -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self) -> bool:
        return secrets.compare_digest(self.headers.get(HEADER, ""), self.server.key)   # constant-time compare

    def do_GET(self):
        if not self._authorized():
            return self._reply(401)
        if self.path == "/health":
            return self._reply(200, json.dumps({"ok": True, "pid": os.getpid(), "stamp": self.server.stamp,
                                                "db": str(self.server.vault.path)}))
        self._reply(404)

    def do_POST(self):
        if not self._authorized():
            return self._reply(401)
        self.server.last = time.time()
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8-sig", errors="replace") if length else ""
        if self.path == "/hook":
            from .hook import build_context, hook_output, hook_project, note_recall
            try:
                data = json.loads(raw or "{}")
                prompt = data.get("prompt", "")
                with self.server.lock:
                    self.server.vault.sim.invalidate()        # notice notes saved by other processes
                    context = build_context(prompt, vault=self.server.vault, project=hook_project(data))
                    out = hook_output(context, prompt)
                note_recall(data, context)                    # a spool file, not the (read-only) database
            except Exception:
                _log_error()
                out = ""                                       # never block the user's message
            return self._reply(200, out)
        if self.path == "/shutdown":
            self._reply(200, '{"ok": true}')
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._reply(404)


def _log_error() -> None:
    import traceback
    try:
        with open(home() / "daemon.log", "a", encoding="utf-8") as f:
            f.write(f"--- {time.ctime()}\n{traceback.format_exc()}\n")
    except OSError:
        pass


def _daily_sessions(service) -> bool:
    """Drop old recall events and empty old sessions (sessions.prune). A failure is logged, never raised.

    The service's own connection is read-only, so this opens a short-lived writable one. It never
    migrates: a file of another schema version is left alone. Returns True if it pruned."""
    conn = None
    try:
        import sqlite3
        from . import sessions
        from .db import SCHEMA_VERSION
        conn = sqlite3.connect(str(service.vault.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            return False
        with conn:
            sessions.prune(conn)
        return True
    except Exception:
        _log_error()
        return False
    finally:
        if conn is not None:
            conn.close()


def _watch(service: Service) -> None:
    """Quit when idle too long, when Moonstem's code changed, or when the memory file is gone.
    Also writes the daily automatic backup (checked at most once an hour)."""
    last_backup_check = 0.0
    last_prune = 0.0
    while True:
        time.sleep(CHECK_EVERY)
        if time.time() - last_backup_check > 3600:
            last_backup_check = time.time()
            try:
                from .backup import daily
                with service.lock:
                    daily(service.vault)
            except Exception:
                _log_error()
            if time.time() - last_prune > 86400:
                last_prune = time.time()
                _daily_sessions(service)
            try:
                from .sync import spawn_background
                spawn_background("auto")          # keeps other computers in step (does nothing unless set up)
            except Exception:
                _log_error()
            try:
                from .update import spawn_background as spawn_update
                spawn_update()                    # fetches newer code at most daily (only on a clean main checkout)
            except Exception:
                _log_error()
        idle = time.time() - service.last > IDLE_SECONDS
        stale = code_stamp() != service.stamp
        gone = not Path(service.vault.path).exists()
        if idle or stale or gone:
            if not gone:
                try:
                    from .sync import spawn_background
                    spawn_background("run")       # upload this session's notes before going quiet
                except Exception:
                    _log_error()
            service.shutdown()
            return


def serve(listen_port: int | None = None) -> int:
    """Run the service in this process until it decides to quit (see _watch)."""
    from .db import SchemaError
    from .vault import Vault
    key = token(create=True)
    path = default_path()
    if not path.exists():
        Vault(path).close()                   # first run: create the memory file
    try:
        vault = Vault(path, readonly=True)
    except SchemaError:                       # older schema: upgrade once, then read
        Vault(path).close()
        vault = Vault(path, readonly=True)
    try:
        service = Service(vault, key, listen_port or port())
    except OSError:                           # port taken: another copy is already running
        vault.close()
        return 0
    vault.recaller.run("warm up the caches", "real")   # load numpy, the model and the vectors now
    state_file().write_text(json.dumps({"pid": os.getpid(), "port": listen_port or port(), "started": time.time()}),
                            encoding="utf-8")
    try:
        (home() / "daemon.starting").unlink()   # fully ready: no longer "starting"
    except OSError:
        pass
    threading.Thread(target=_watch, args=(service,), daemon=True).start()
    try:
        service.serve_forever(poll_interval=0.5)
    finally:
        service.server_close()
        vault.close()
        try:
            if json.loads(state_file().read_text(encoding="utf-8")).get("pid") == os.getpid():
                state_file().unlink()
        except (OSError, ValueError):
            pass
    return 0


# ------------------------------------------------------------------------------------ client side
def _request(method: str, path: str, timeout: float = 0.5) -> dict | None:
    import http.client
    key = token()
    if not key:
        return None
    conn = http.client.HTTPConnection("127.0.0.1", port(), timeout=timeout)
    try:
        conn.request(method, path, body=b"" if method == "POST" else None, headers={HEADER: key})
        resp = conn.getresponse()
        data = resp.read()
        return json.loads(data or b"{}") if resp.status == 200 else None
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        conn.close()                  # always, or a timed-out request leaks its socket


def status() -> dict | None:
    """Health info if the service is running and answering, else None."""
    return _request("GET", "/health")


def stop(wait: float = 30) -> bool:
    """Ask the service to quit. If one is still starting up (it can't take requests yet), wait for
    it to be ready first, so a stop right after a start isn't silently missed."""
    marker = home() / "daemon.starting"
    deadline = time.time() + wait
    while marker.exists() and time.time() < deadline:
        try:
            if time.time() - marker.stat().st_mtime > 60:
                break                                   # stale marker from a start that failed
        except OSError:
            break
        time.sleep(0.2)
    return _request("POST", "/shutdown") is not None


def start_in_background() -> None:
    """Start the service as a hidden, detached process, unless it's off, running, or just started."""
    if not header_file().exists():
        return                                # not installed: don't spawn anything
    marker = home() / "daemon.starting"
    try:
        if marker.exists() and time.time() - marker.stat().st_mtime < 30:
            return                            # a start is already under way: avoid a stampede
    except OSError:
        pass
    if status() is not None:
        return
    marker.write_text(str(time.time()), encoding="utf-8")
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe") if os.name == "nt" and exe.with_name("pythonw.exe").exists() else exe
    # Start it in Moonstem's own folder, never the caller's: on Windows a running process keeps its
    # working folder "in use", so a daemon launched from a project folder locked that project.
    # PYTHONPATH points at this copy of the code so `-m moonstem` finds it from any folder.
    env = dict(os.environ)
    for key in PATH_SETTINGS:                            # relative settings would move with the folder
        if env.get(key) and not os.path.isabs(env[key]):
            env[key] = os.path.abspath(env[key])
    code_root = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join([code_root] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p])
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                  cwd=str(home()), env=env)
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000   # detached, own group, no window
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([str(quiet), "-m", "moonstem", "daemon"], **kwargs)


def main(argv: list[str]) -> int:
    action = argv[0] if argv else "run"
    if action == "run":
        leave_caller_folder()                         # safety net, however it was launched
        try:
            return serve()
        finally:
            try:
                (home() / "daemon.starting").unlink()
            except OSError:
                pass
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if action == "status":
        info = status()
        print(f"running (pid {info['pid']}) on 127.0.0.1:{port()}" if info else "not running")
        return 0
    if action == "stop":
        print("stopped" if stop() else "not running")
        return 0
    if action == "start":
        token(create=True)
        start_in_background()
        for _ in range(60):
            time.sleep(0.25)
            if status():
                print(f"running on 127.0.0.1:{port()}")
                return 0
        print("didn't start in time; see ~/.moonstem/daemon.log")
        return 1
    print("usage: python -m moonstem daemon [run|start|status|stop]")
    return 2
