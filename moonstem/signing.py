"""Signed releases: the only code a computer installs by itself is a version tag signed with the release key.

Why: an automatic update runs whatever it downloads, and GitHub (or a stolen GitHub login) decides what that is.
So since Phase 17 a computer auto-installs only tags signed with a private key that never leaves the release PC,
checked against a copy of the PUBLIC key pinned on this computer (~/.moonstem/release-signers), never one read
from the repo. See docs/PLAN.md (Phase 17) and docs/LEARN.md.

  python -m moonstem update trust list|add "<public key>"|remove <SHA256:fingerprint>
  python -m moonstem update trust expire <SHA256:fingerprint> <YYYY-MM-DD|never>   trust a key until that day
  python -m moonstem release keygen      make the release key (passphrase!) and pin it on this PC
  python -m moonstem release [--no-push] sign v<version from pyproject.toml> on main and push the tag

Signatures are checked by running ssh-keygen -Y verify ourselves (not git verify-tag), so no git setting
(gpg.ssh.program, gpg.ssh.allowedSignersFile, which a repo's .git/config could hold) takes part in the decision.
"""
from __future__ import annotations

import base64
import email.utils
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

PRINCIPAL = "moonstem-release"            # the signer name in release-signers and in ssh-keygen -I
NAMESPACE = "git"                         # what git signs tags with: a signature made for another use won't do
TAG = re.compile(r"v(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")
KEY_TYPES = ("ssh-ed25519", "sk-ssh-ed25519@openssh.com", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
             "ecdsa-sha2-nistp521", "sk-ecdsa-sha2-nistp256@openssh.com", "ssh-rsa")
SSH_SIG = b"-----BEGIN SSH SIGNATURE-----"
# git treats the LAST line starting with any of these as the start of a tag's signature
SIG_STARTS = (SSH_SIG, b"-----BEGIN PGP SIGNATURE-----", b"-----BEGIN PGP MESSAGE-----",
              b"-----BEGIN SIGNED MESSAGE-----")
NO_WINDOW = 0x08000000
EXPIRES = re.compile(r'valid-before="([0-9]{8})Z"')          # the one option besides namespaces we write or read
# Trusted clocks for key expiry: the Date header of an HTTPS answer (TLS stops anyone on the network faking it).
# The computer's own clock can be set back, so an expiring key is only accepted when one of these answered.
TIME_SOURCES = ("https://github.com", "https://www.cloudflare.com", "https://www.google.com")


class SigningError(Exception):
    pass


def _flags() -> int:
    return NO_WINDOW if os.name == "nt" else 0


def home(h: Path | None = None) -> Path:
    from . import db as _db
    return Path(h) if h else _db.default_path().parent


def signers_path(h: Path | None = None) -> Path:
    return home(h) / "release-signers"


def code_root() -> Path:
    return Path(__file__).resolve().parent.parent


def version_of(name: str) -> tuple[int, int, int] | None:
    m = TAG.fullmatch(name or "")
    return tuple(int(x) for x in m.groups()) if m else None


def clean(text: str, limit: int = 160) -> str:
    """Text from outside (tag names, tool errors) made safe to print or log: no control characters
    (a terminal escape code in a log can rewrite what you see), one line, bounded."""
    text = "".join(ch if ch.isprintable() else "?" for ch in str(text).replace("\n", " ").replace("\r", " "))
    return text if len(text) <= limit else text[:limit] + "..."


# --- keys -----------------------------------------------------------------------------------------------------

def parse_key(text: str) -> tuple[str, str]:
    """(type, base64) from a public key line ("ssh-ed25519 AAAA... comment", an allowed-signers line, or a .pub
    file's text). Raises SigningError for anything that isn't a well-formed public key."""
    parts = (text or "").split()
    for i, p in enumerate(parts[:-1]):
        if p in KEY_TYPES:
            b64 = parts[i + 1]
            try:
                blob = base64.b64decode(b64, validate=True)
            except ValueError:
                break
            n = int.from_bytes(blob[:4], "big")
            if len(blob) > 4 + n and blob[4:4 + n] == p.encode():
                return p, b64
            break
    if "PRIVATE KEY" in (text or ""):
        raise SigningError("that's a PRIVATE key: paste the public one (the .pub file), and keep the private key secret")
    raise SigningError("not an SSH public key (expected something like 'ssh-ed25519 AAAA...')")


def fingerprint(b64: str) -> str:
    """The same SHA256:... fingerprint ssh-keygen -l prints, to compare keys by eye."""
    digest = hashlib.sha256(base64.b64decode(b64)).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def pinned_file_exists(h: Path | None = None) -> bool:
    """Once a signers file exists, this computer is in signed mode for good (until you delete the file by hand):
    a damaged or emptied file then means 'install nothing', never 'fall back to unsigned updates'."""
    return signers_path(h).exists()


def trusted(h: Path | None = None) -> list[dict]:
    """The release keys pinned on THIS computer. Only this file counts; nothing is ever read from the repo."""
    try:
        lines = signers_path(h).read_text(encoding="utf-8-sig").splitlines()     # -sig: Notepad's BOM is fine
    except (OSError, ValueError):                                                # missing, or not UTF-8 (UTF-16)
        return []
    keys = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) < 4 or fields[0] != PRINCIPAL:
            continue
        opts = fields[1].split(",")
        if opts[0] != f'namespaces="{NAMESPACE}"' or len(opts) > 2:
            continue
        expires = None
        if len(opts) == 2:                        # anything but our own expiry option: not a line we wrote
            m = EXPIRES.fullmatch(opts[1])
            try:
                expires = datetime.strptime(m.group(1), "%Y%m%d").replace(tzinfo=timezone.utc).timestamp()
            except (AttributeError, ValueError):
                continue
        try:
            kind, b64 = parse_key(" ".join(fields[2:4]))
        except SigningError:
            continue
        fp = fingerprint(b64)
        same = next((k for k in keys if k["fingerprint"] == fp), None)
        if same:                                  # pinned twice: the strictest line wins (any end date, the earliest)
            ends = [e for e in (same["expires"], expires) if e is not None]
            same["expires"] = min(ends) if ends else None
            continue
        keys.append({"type": kind, "key": b64, "fingerprint": fp, "comment": " ".join(fields[4:]),
                     "expires": expires})
    return keys


def last_day(expires: float) -> str:
    """The last day a key is trusted (it stops at the end of that day, UTC), as YYYY-MM-DD."""
    return (datetime.fromtimestamp(expires, timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")


WARN_DAYS = 30


def key_warnings(h: Path | None = None, now: float | None = None) -> list[str]:
    """Reminders about release keys that end within WARN_DAYS or already ended. Uses the local clock on purpose:
    it is only a reminder, never touches the network, and is fast (the per-message hook calls it). Never raises."""
    try:
        now = time.time() if now is None else now
        out = []
        for k in trusted(h):
            exp = k.get("expires")
            if exp is None:
                continue
            short = k["fingerprint"].split(":", 1)[-1][:6]
            day = last_day(exp)
            if now >= exp:
                out.append(f"⚠ release key {short} has ended ({day}): remove it with  python -m moonstem update "
                           f"trust remove {k['fingerprint']}  (hand-back steps: docs/RELEASE-KEYS.md)")
            elif exp - now <= WARN_DAYS * 86400:
                n = -int(-(exp - now) // 86400)
                out.append(f"⚠ release key {short} ends {day} ({n} days left): see docs/RELEASE-KEYS.md "
                           "(move signing off that computer, then hand-back steps)")
        return out
    except Exception:
        return []


def _write_signers(keys: list[dict], h) -> None:
    p = signers_path(h)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = "# Moonstem release keys trusted on this computer (python -m moonstem update trust ...)\n" + "".join(
        f'{PRINCIPAL} namespaces="{NAMESPACE}"'
        + (datetime.fromtimestamp(k["expires"], timezone.utc).strftime(',valid-before="%Y%m%dZ"')
           if k.get("expires") is not None else "")
        + f' {k["type"]} {k["key"]}'
        + (f' {clean(k["comment"], 60)}' if k.get("comment") else "") + "\n" for k in keys)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, p)


def trust_add(text: str, h: Path | None = None) -> dict:
    kind, b64 = parse_key(text)
    keys = trusted(h)
    fp = fingerprint(b64)
    if any(k["fingerprint"] == fp for k in keys):
        return {"fingerprint": fp, "added": False}
    comment = ""
    parts = text.split()
    if b64 in parts and parts.index(b64) + 1 < len(parts):
        comment = " ".join(parts[parts.index(b64) + 1:])
    keys.append({"type": kind, "key": b64, "fingerprint": fp, "comment": comment})
    _write_signers(keys, h)
    return {"fingerprint": fp, "added": True}


def trust_expire(fp: str, day: str, h: Path | None = None) -> bool:
    """Trust a pinned key only until the end of day (YYYY-MM-DD, UTC), or again for good with "never"."""
    if day == "never":
        expires = None
    else:
        try:
            d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            d = None
        if d is None or not 2000 <= d.year <= 9998:
            raise SigningError(f"not a date: {clean(day, 20)} (write it as YYYY-MM-DD, or never)")
        expires = (d + timedelta(days=1)).timestamp()
    keys = trusted(h)
    hit = [k for k in keys if k["fingerprint"] == fp.strip()]
    if not hit:
        return False
    hit[0]["expires"] = expires
    _write_signers(keys, h)
    return True


def trust_remove(fp: str, h: Path | None = None) -> bool:
    keys = trusted(h)
    left = [k for k in keys if k["fingerprint"] != fp.strip()]
    if len(left) == len(keys):
        return False
    _write_signers(left, h)
    return True


# --- the time, from clocks that can't be set back from this computer --------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):       # the answer must come from the https address itself
        return None


def _source_time(url: str) -> float | None:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "moonstem-update"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=10) as r:
            date = r.headers.get("Date")
    except urllib.error.HTTPError as e:         # a redirect or an error page still carries the server's time
        date = e.headers.get("Date") if e.headers else None
    except Exception:                           # any failure (proxy, TLS, a broken answer): this source didn't answer
        return None
    try:
        dt = email.utils.parsedate_to_datetime(date)
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()   # HTTP dates are UTC
    except Exception:
        return None


_clock = {"at": None, "now": None}


def online_now() -> float | None:
    """The current time, or None when no trusted clock answered. The latest of this computer's clock and every
    answer counts, so fooling one source (or setting this computer's clock back) can't make a key look unexpired."""
    if _clock["at"] is not None and time.monotonic() - _clock["at"] < 600:     # asked recently (also "no answer")
        return None if _clock["now"] is None else max(time.time(), _clock["now"] + time.monotonic() - _clock["at"])
    answers = [t for t in (_source_time(u) for u in TIME_SOURCES) if t]
    _clock.update(at=time.monotonic(), now=max(time.time(), *answers) if answers else None)
    return _clock["now"]


# --- checking a tag -------------------------------------------------------------------------------------------

def ssh_keygen() -> str:
    """Full path of ssh-keygen (from PATH). One inside the Moonstem folder is never used: a file dropped into
    the code checkout must not get to decide what counts as signed."""
    found = None
    names = ("ssh-keygen.exe", "ssh-keygen") if os.name == "nt" else ("ssh-keygen",)
    for d in os.environ.get("PATH", "").split(os.pathsep):         # PATH only: never the current folder
        if not d or not os.path.isabs(d):
            continue
        for n in names:
            if os.path.isfile(os.path.join(d, n)) and not found:
                found = os.path.join(d, n)
    if not found and os.name == "nt":                     # Git for Windows ships one that's usually not on PATH
        try:
            exec_path = subprocess.run(["git", "--exec-path"], capture_output=True, text=True, timeout=10,
                                       creationflags=_flags()).stdout.strip()
            for up in (Path(exec_path).parents[2:4] if exec_path else ()):
                if (up / "usr" / "bin" / "ssh-keygen.exe").exists():
                    found = str(up / "usr" / "bin" / "ssh-keygen.exe")
                    break
        except (OSError, subprocess.TimeoutExpired, IndexError):
            pass
    if not found:
        raise SigningError("ssh-keygen isn't installed or can't be found (it comes with OpenSSH and with Git)")
    path = Path(found).resolve()
    try:
        path.relative_to(code_root())
        raise SigningError(f"refusing to use {path}: it's inside the Moonstem folder")
    except ValueError:
        return str(path)


def split_signed(raw: bytes) -> tuple[bytes, bytes]:
    """(signed payload, signature) the way git splits a tag object: at the last line that starts a signature."""
    at, pos = -1, 0
    while pos < len(raw):
        if raw.startswith(SIG_STARTS, pos):
            at = pos
        nl = raw.find(b"\n", pos)
        pos = len(raw) if nl < 0 else nl + 1
    return (raw, b"") if at < 0 else (raw[:at], raw[at:])


def _headers(payload: bytes) -> dict | None:
    """The tag's header lines, in git's fixed order: object, type, tag, tagger. None if malformed."""
    head, sep, _ = payload.partition(b"\n\n")
    if not sep:
        return None
    try:
        lines = head.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        return None
    if len(lines) < 4:
        return None
    out = {}
    for key, line in zip(("object", "type", "tag", "tagger"), lines[:4]):
        k, _, v = line.partition(" ")
        if k != key or not v:
            return None
        out[key] = v
    if any(line.split(" ", 1)[0] in out for line in lines[4:]):      # a second "object" or "tag" line
        return None
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", out["object"]):
        return None
    return out


def message(name: str) -> str:
    """The exact message of a release tag: a signature on any other text (say a tag made for another repo with
    the same key) doesn't count."""
    return f"Moonstem {name}\n"


def verify_tag(raw: bytes, ref_name: str, h: Path | None = None, expiry: bool = True) -> dict:
    """Check one tag object (the bytes of git cat-file tag) against this computer's pinned keys.
    Returns {"ok": True, "tag", "commit", "version", "fingerprint"} or {"ok": False, "why"}."""
    def no(why):
        return {"ok": False, "tag": clean(ref_name, 60), "why": why}
    version = version_of(ref_name)
    if version is None:
        return no("not a version tag (v<major>.<minor>.<patch>)")
    keys = trusted(h)
    if not keys:
        return no("no release key is pinned on this computer (python -m moonstem update trust add ...)")
    payload, sig = split_signed(raw)
    if not sig:
        return no("not signed")
    if not sig.startswith(SSH_SIG):
        return no("signed, but not with an SSH key (only the pinned SSH release key counts)")
    hd = _headers(payload)
    if hd is None:
        return no("the tag is malformed")
    if hd["type"] != "commit":
        return no(f"the tag points to a {clean(hd['type'], 20)}, not a commit")
    if hd["tag"] != ref_name:
        return no(f"the signed tag is really named '{clean(hd['tag'], 40)}': a renamed tag isn't trusted")
    if payload.partition(b"\n\n")[2] != message(ref_name).encode():
        return no("its message isn't the one Moonstem releases carry (a tag signed for something else)")
    fd, sig_file = tempfile.mkstemp(prefix="moonstem-sig-", suffix=".sig")
    fd2, allowed = tempfile.mkstemp(prefix="moonstem-signers-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(sig)
        with os.fdopen(fd2, "w", encoding="utf-8", newline="\n") as f:   # exactly the keys trusted() read: a
            f.writelines(f'{PRINCIPAL} namespaces="{NAMESPACE}" {k["type"]} {k["key"]}\n' for k in keys)  # hand-edited
        r = subprocess.run([ssh_keygen(), "-Y", "verify", "-f", allowed, "-I", PRINCIPAL,   # line can't add options
                            "-n", NAMESPACE, "-s", sig_file], input=payload, capture_output=True, timeout=30,
                           creationflags=_flags())
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SigningError(f"couldn't run ssh-keygen: {clean(e)}")
    finally:
        for p in (sig_file, allowed):
            try:
                os.unlink(p)
            except OSError:
                pass
    said = (r.stdout + r.stderr).decode("utf-8", "replace")
    if "usage:" in said.lower() or "unknown option" in said.lower():
        raise SigningError("this ssh-keygen can't check signatures (needs OpenSSH 8.2 or newer)")
    m = re.search(r'Good "git" signature for moonstem-release with \S+ key (SHA256:[A-Za-z0-9+/]+)', said)
    if r.returncode != 0 or not m:
        return no("the signature doesn't match a pinned release key (wrong key, or the tag was changed after signing)")
    key = next((k for k in keys if k["fingerprint"] == m.group(1)), None)
    if key is None:
        return no("signed by a key that isn't pinned here")
    if expiry and key.get("expires") is not None:
        now = online_now()
        if now is None:
            return no(f"signed with the key {m.group(1)[:15]}..., which expires after {last_day(key['expires'])}, "
                      "and no online clock answered to confirm it hasn't")
        if now >= key["expires"]:
            return no(f"signed with the key {m.group(1)[:15]}..., which expired after {last_day(key['expires'])}")
    return {"ok": True, "tag": ref_name, "commit": hd["object"], "version": version, "fingerprint": m.group(1)}


# --- making a release (on the release PC only) -----------------------------------------------------------------

def pub_of(key: Path) -> Path:
    return Path(str(key) + ".pub")          # ssh-keygen's name (with_suffix would turn rel.key into rel.pub)


def default_key() -> Path:
    return Path(os.environ.get("MOONSTEM_RELEASE_KEY") or Path.home() / ".ssh" / "moonstem_release")


def _git(args, root, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(root), text=True, encoding="utf-8", errors="replace",
                          creationflags=_flags(), **kw)


def _out(args, root) -> str:
    r = _git(args, root, capture_output=True, timeout=120)
    if r.returncode != 0:
        raise SigningError(f"git {' '.join(args[:2])} failed: {clean((r.stderr or r.stdout).strip(), 200)}")
    return r.stdout.strip()


def pyproject_version(text: str) -> str | None:
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text or "")
    return m.group(1) if m else None


def keygen(key: Path | None = None, h: Path | None = None) -> dict:
    """Make the release key (ssh-keygen asks for a passphrase: give it one) and pin its public half here."""
    key = Path(key or default_key())
    if key.exists():
        raise SigningError(f"{key} already exists: not overwriting a key")
    key.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([signer(), "-t", "ed25519", "-C", PRINCIPAL, "-f", str(key)])   # interactive: Windows' own
    if r.returncode != 0 or not pub_of(key).exists():
        raise SigningError("ssh-keygen didn't make the key")
    pub = pub_of(key).read_text(encoding="utf-8").strip()
    return {**trust_add(pub, h), "public": pub, "key": str(key)}


def signer() -> str:
    """The ssh-keygen that signs (on the release PC). On Windows, Windows' own OpenSSH first: Git's copy ignores
    Enter at the passphrase prompt in a PowerShell window."""
    if os.name == "nt":
        try:                                  # the real System32 from Windows itself, not from an environment variable
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            system32 = buf.value if ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260) else r"C:\Windows\System32"
        except (OSError, AttributeError):
            system32 = r"C:\Windows\System32"
        own = Path(system32) / "OpenSSH" / "ssh-keygen.exe"
        if own.is_file():
            try:
                own.resolve().relative_to(code_root())
            except ValueError:
                return str(own)
    return ssh_keygen()


def sign(payload: bytes, key: Path) -> bytes:
    """Sign payload with the release key: ssh-keygen -Y sign, run in this window so it can ask for the
    passphrase itself. Returns the signature (-----BEGIN SSH SIGNATURE----- ...)."""
    with tempfile.TemporaryDirectory(prefix="moonstem-release-") as d:
        f = Path(d) / "tag"
        f.write_bytes(payload)
        print("ssh-keygen will ask for the release key's passphrase (nothing shows as you type).")
        try:
            r = subprocess.run([signer(), "-Y", "sign", "-n", NAMESPACE, "-f", str(key), str(f)])
        except OSError as e:
            raise SigningError(f"couldn't run ssh-keygen: {clean(e)}")
        sig = Path(str(f) + ".sig")
        if r.returncode != 0 or not sig.is_file():
            raise SigningError("signing failed: a wrong passphrase, or ssh-keygen refused the key file (an "
                               "'UNPROTECTED PRIVATE KEY FILE' message above means its permissions are too open)")
        out = sig.read_bytes().replace(b"\r\n", b"\n")        # same bytes on every OS
        if not out.startswith(SSH_SIG) or not out.rstrip().endswith(b"-----END SSH SIGNATURE-----"):
            raise SigningError("ssh-keygen wrote something that isn't an SSH signature")
        return out if out.endswith(b"\n") else out + b"\n"


def confirm(prompt: str) -> str:
    return input(prompt).strip()


def release(push: bool = True, key: Path | None = None, h: Path | None = None, root: Path | None = None) -> dict:
    """Sign v<version> on main and push the tag. Run it yourself: it asks for the key's passphrase."""
    root = Path(root) if root else code_root()
    key = Path(key or default_key())
    if not key.exists():
        raise SigningError(f"no release key at {key}: run python -m moonstem release keygen first")
    pub = pub_of(key)
    try:
        fp = fingerprint(parse_key(pub.read_text(encoding="utf-8"))[1])
    except OSError:
        raise SigningError(f"{pub} is missing")
    if fp not in {k["fingerprint"] for k in trusted(h)}:
        raise SigningError(f"{key} ({fp}) isn't pinned on this computer: "
                           f"python -m moonstem update trust add --file {pub}")
    if _out(["rev-parse", "--abbrev-ref", "HEAD"], root) != "main":
        raise SigningError("releases are made from main")
    if _out(["status", "--porcelain", "--untracked-files=no"], root):
        raise SigningError("commit or drop your changes first")
    head = _out(["rev-parse", "HEAD"], root)
    version = pyproject_version(_out(["show", "HEAD:pyproject.toml"], root))
    name = f"v{version}"
    if version_of(name) is None:
        raise SigningError(f"pyproject.toml's version '{clean(version, 40)}' isn't x.y.z")
    # Only RELEASES count (tags that verify against the pinned key): an unsigned v999.0.0 someone pushed to
    # GitHub must not block releasing, and must not decide what "since the last release" means.
    _out(["fetch", "--no-tags", "origin", f"+refs/tags/v*:refs/moonstem/tags/v*"], root)
    released = []
    for line in _out(["for-each-ref", "--format=%(refname:lstrip=3) %(objectname)", "refs/moonstem/tags/"],
                     root).splitlines():
        tag, _, sha = line.partition(" ")
        if version_of(tag):
            raw = subprocess.run(["git", "cat-file", "tag", sha], cwd=str(root), capture_output=True,
                                 creationflags=_flags()).stdout
            r = verify_tag(raw, tag, h, expiry=False)    # a past release stays a past release after its key's
            if r["ok"]:                                 # end date (this only sets "newer than" and "since")
                released.append(r)
    last = max(released, key=lambda r: r["version"], default=None)
    if last and last["version"] >= version_of(name):
        raise SigningError(f"{name} isn't newer than the last release {last['tag']}: bump the version first")
    if last and _git(["merge-base", "--is-ancestor", last["commit"], head], root).returncode != 0:
        raise SigningError(f"main doesn't contain the last release {last['tag']}: computers couldn't fast-forward")
    if _git(["rev-parse", "-q", "--verify", f"refs/tags/{name}"], root, capture_output=True).returncode == 0:
        raise SigningError(f"there's already a local tag {name} (git tag -d {name} if it's a failed attempt)")
    # Show exactly what this signature will vouch for, so a commit someone slipped onto GitHub's main
    # (and you pulled) is seen before it's signed, not after.
    span = f"{last['commit']}..{head}" if last else head
    # commit text comes from whoever pushed it: clean() stops escape codes from hiding a line of this list
    log = "\n".join(clean(line, 200) for line in
                    _out(["log", "--format=%h  %an <%ae>  %s", "--max-count=200", span], root).split("\n"))
    total = int(_out(["rev-list", "--count", span], root))
    print(f"{name} will include {total} commit(s) since {last['tag'] if last else 'the beginning'}:\n{log}\n"
          + (f"... and {total - 200} older ones not shown (git log {span})\n" if total > 200 else ""))
    if confirm(f"Read them. Type {name} to sign it (anything else stops): ") != name:
        raise SigningError("not signed")
    # The tag is built here and signed by ssh-keygen directly, in this window. (git tag -s runs ssh-keygen with
    # its input taken away, so on Windows the passphrase prompt hung and ignored Enter.)
    payload = (f"object {head}\ntype commit\ntag {name}\ntagger {_out(['var', 'GIT_COMMITTER_IDENT'], root)}\n\n"
               + message(name)).encode("utf-8")
    print(f"Signing {name} = {head[:7]} with {key} ({fp}).")
    raw = payload + sign(payload, key)
    check = verify_tag(raw, name, h)
    if not check["ok"]:
        raise SigningError(f"the new signature didn't verify, so nothing was tagged: {check['why']}")
    mk = subprocess.run(["git", "mktag", "--strict"], input=raw, cwd=str(root), capture_output=True,
                        creationflags=_flags())
    tag_sha = mk.stdout.decode("ascii", "replace").strip()
    if mk.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tag_sha):
        raise SigningError(f"git mktag refused the tag: {clean(mk.stderr.decode('utf-8', 'replace'), 200)}")
    _out(["update-ref", f"refs/tags/{name}", tag_sha, ""], root)        # "": only if the tag doesn't exist yet
    if push:
        try:
            p = _git(["push", "origin", f"refs/tags/{name}"], root, capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SigningError(f"signed {name}, but pushing failed: {clean(e, 200)} (git push origin {name})")
        if p.returncode != 0:
            raise SigningError(f"signed {name}, but pushing failed: {clean(p.stderr, 200)} (git push origin {name})")
    return {"tag": name, "commit": head[:7], "fingerprint": fp, "pushed": push}


def release_main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        if argv[:1] == ["keygen"]:
            r = keygen()
            print(f"✓ release key {r['key']} (keep it on this PC only; never copy it)\n"
                  f"  fingerprint {r['fingerprint']}\n\nPin it on each other computer with:\n"
                  f"  python -m moonstem update trust add \"{r['public']}\"\n"
                  f"and check that it prints the same fingerprint.")
            return 0
        if argv and argv != ["--no-push"]:
            print("usage: python -m moonstem release [--no-push] | release keygen")
            return 2
        r = release(push="--no-push" not in argv)
        print(f"✓ signed {r['tag']} ({r['commit']}) with {r['fingerprint']}"
              + (" and pushed it: computers install it on their next daily check" if r["pushed"] else
                 f" (not pushed: git push origin {r['tag']})"))
        return 0
    except SigningError as e:
        print(f"release failed: {e}", file=sys.stderr)
        return 1
