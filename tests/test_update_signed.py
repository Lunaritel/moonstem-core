"""Phase 17: signed auto-updates. Real keys and real signatures (ssh-keygen), a local bare repo for GitHub.

Attack tests: an unsigned commit, a plain (unsigned) tag, a tag signed with the wrong key, a tag changed after
signing, a renamed tag, a downgrade to an older signed tag, a repo that brings its own allowed-signers file and
git settings, a version tag on code with a different version, and a jump that isn't a fast-forward.
"""
import itertools
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from moonstem import signing as S
from moonstem import update as U

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(*args, cwd, ok=True):
    r = subprocess.run(["git", *args], cwd=str(cwd), env={**os.environ, **GIT_ENV}, capture_output=True, text=True)
    if ok:
        assert r.returncode == 0, (args, r.stderr)
    return r.stdout.strip()


def keygen(path: Path) -> str:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(path)], check=True,
                   capture_output=True)
    return path.with_suffix(".pub").read_text().strip()


@unittest.skipUnless(shutil.which("ssh-keygen") and shutil.which("git"), "needs ssh-keygen and git")
class SignedUpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.t = t
        self.remote, self.root, self.dev, self.h = t / "remote.git", t / "install", t / "dev", t / "home"
        self.key, self.bad = t / "release_key", t / "attacker_key"
        self.pub, self.badpub = keygen(self.key), keygen(self.bad)
        self._env = {k: os.environ.get(k) for k in [*GIT_ENV, "MOONSTEM_NO_AUTO_UPDATE", "MOONSTEM_DB"]}
        os.environ.update(GIT_ENV)
        os.environ.pop("MOONSTEM_NO_AUTO_UPDATE", None)
        os.environ["MOONSTEM_DB"] = str(self.h / "moonstem.db")       # throwaway home for anything that looks
        git("init", "--bare", "-b", "main", str(self.remote), cwd=t)
        git("clone", str(self.remote), str(self.dev), cwd=t)
        git("checkout", "-b", "main", cwd=self.dev)
        self.commit("0.0.1")
        git("push", "origin", "main", cwd=self.dev)
        self.sign("v0.0.1")
        git("clone", str(self.remote), str(self.root), cwd=t)          # the computer being updated, at v0.0.1
        self.pips = []
        self._pip, U._pip = U._pip, lambda root: self.pips.append(root)
        self._trusted, U.trusted_origin = U.trusted_origin, lambda url: True
        S.trust_add(self.pub, self.h)

    def tearDown(self):
        U._pip, U.trusted_origin = self._pip, self._trusted
        for k, v in self._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()

    # --- helpers ---
    def commit(self, version, extra="x"):
        (self.dev / "pyproject.toml").write_text(f'[project]\nname = "m"\nversion = "{version}"\n')
        (self.dev / "code.txt").write_text(f"{version} {extra}")
        git("add", ".", cwd=self.dev)
        git("commit", "-m", f"{version} {extra}", cwd=self.dev)
        return git("rev-parse", "HEAD", cwd=self.dev)

    def sign(self, name, key=None, target="HEAD", push=True):
        git("-c", "gpg.format=ssh", "-c", f"user.signingkey={key or self.key}", "tag", "-s", "-m", f"Moonstem {name}",
            name, target, cwd=self.dev)
        if push:
            git("push", "origin", f"refs/tags/{name}", cwd=self.dev)

    def release(self, version, key=None):
        self.commit(version)
        git("push", "origin", "main", cwd=self.dev)
        self.sign(f"v{version}", key)

    def head(self):
        return git("rev-parse", "HEAD", cwd=self.root)

    def at(self, ref):
        return git("rev-parse", f"{ref}^{{commit}}", cwd=self.dev)

    def push_raw_tag(self, ref_name, body: bytes):
        """Write a hand-made tag object to the fake GitHub (what an attacker with the account could do)."""
        sha = subprocess.run(["git", "hash-object", "-t", "tag", "-w", "--stdin", "--literally"], cwd=str(self.remote),
                             input=body, capture_output=True, check=True).stdout.decode().strip()
        git("update-ref", f"refs/tags/{ref_name}", sha, cwd=self.remote)

    def raw_tag(self, name):
        return subprocess.run(["git", "cat-file", "tag", name], cwd=str(self.dev), capture_output=True,
                              check=True).stdout

    # --- the normal path ---
    def test_a_signed_release_installs_by_itself(self):
        self.release("0.0.2")
        U._save_state(self.h, last_check=0, last_attempt=0)
        out = U.auto(h=self.h, root=self.root)
        self.assertTrue(out.startswith("updated v0.0.2"), out)
        self.assertEqual(self.head(), self.at("v0.0.2"))
        s = U.state(self.h)
        self.assertEqual(s["installed"]["tag"], "v0.0.2")
        self.assertIn("installed v0.0.2", (self.h / "update.log").read_text())
        self.assertEqual(self.pips, [self.root])               # pyproject changed -> reinstall

    def test_takes_the_newest_signed_version_and_status_shows_it(self):
        self.release("0.0.2")
        self.release("0.0.3")
        r = U.run(root=self.root, h=self.h, dry_run=True)
        self.assertEqual((r["status"], r["tag"]), ("available", "v0.0.3"))
        self.assertEqual(self.head(), git("rev-parse", "HEAD", cwd=self.root))   # dry run: nothing moved
        r = U.run(root=self.root, h=self.h)
        self.assertEqual((r["status"], r["tag"]), ("updated", "v0.0.3"))
        self.assertEqual(U.run(root=self.root, h=self.h)["status"], "up-to-date")

    def test_without_a_pinned_key_it_stays_check_only(self):
        S.signers_path(self.h).unlink()                              # no signers file at all: check-only
        self.release("0.0.2")
        old = self.head()
        U._save_state(self.h, last_check=0, last_attempt=0)
        U.auto(h=self.h, root=self.root)
        self.assertEqual(self.head(), old)
        self.assertTrue(U.state(self.h)["available"])

    # --- attacks ---
    def test_unsigned_commits_on_main_are_never_installed(self):
        old = self.head()
        self.commit("0.0.2", "evil")
        git("push", "origin", "main", cwd=self.dev)
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "up-to-date")
        self.assertEqual(self.head(), old)

    def test_a_plain_unsigned_tag_is_refused(self):
        old = self.head()
        self.commit("0.0.2", "evil")
        git("tag", "-a", "-m", "Moonstem v0.0.2", "v0.0.2", cwd=self.dev)   # annotated, but no signature
        git("tag", "v0.0.3", cwd=self.dev)                             # lightweight
        git("push", "origin", "--tags", cwd=self.dev)
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(self.head(), old)
        why = {x["tag"]: x["why"] for x in r["refused"]}
        self.assertIn("not signed", why["v0.0.2"])
        self.assertIn("not signed", why["v0.0.3"])
        self.assertIn("refused v0.0.2: not signed", (self.h / "update.log").read_text())

    def test_a_tag_signed_with_the_wrong_key_is_refused(self):
        old = self.head()
        self.release("0.0.2", key=self.bad)
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(self.head(), old)
        self.assertIn("doesn't match a pinned release key", r["refused"][0]["why"])
        self.assertIn("refused v0.0.2", "\n".join(f"refused {x['tag']}" for x in U.state(self.h)["refused"]))

    def test_a_tag_changed_after_signing_is_refused(self):
        self.release("0.0.2")
        good = self.raw_tag("v0.0.2")
        git("push", "origin", ":refs/tags/v0.0.2", cwd=self.dev)       # the real tag is gone...
        evil = self.commit("0.0.3", "evil")                          # ...and the signed text now names evil code
        git("push", "origin", "main", cwd=self.dev)
        old_commit = self.at("v0.0.2")
        tampered = good.replace(old_commit.encode(), evil.encode())
        self.assertNotEqual(tampered, good)
        self.push_raw_tag("v0.0.2", tampered)
        msg = good.replace(b"\nMoonstem v0.0.2\n", b"\nMoonstem v0.0.2 also run this\n")    # change only the message
        self.push_raw_tag("v0.0.4", msg.replace(b"tag v0.0.2", b"tag v0.0.4"))
        old = self.head()
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(self.head(), old)
        refused = {x["tag"] for x in r["refused"]}
        self.assertEqual(refused, {"v0.0.2", "v0.0.4"})

    def test_a_renamed_signed_tag_is_refused(self):
        self.release("0.0.2")
        self.push_raw_tag("v0.0.9", self.raw_tag("v0.0.2"))           # a real signature, under another name
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["tag"], "v0.0.2")                         # the real one still installs
        why = {x["tag"]: x["why"] for x in r["refused"]}
        self.assertIn("really named 'v0.0.2'", why["v0.0.9"])

    def test_never_goes_back_to_an_older_signed_version(self):
        self.release("0.0.2")
        self.release("0.0.3")
        self.assertEqual(U.run(root=self.root, h=self.h)["tag"], "v0.0.3")
        installed = self.head()
        # The attacker deletes the newest tag and rewinds main to v0.0.2: nothing moves.
        git("push", "origin", ":refs/tags/v0.0.3", cwd=self.dev)
        git("push", "-f", "origin", f"{self.at('v0.0.2')}:refs/heads/main", cwd=self.dev)
        self.assertEqual(U.run(root=self.root, h=self.h)["status"], "up-to-date")
        self.assertEqual(self.head(), installed)
        # Even if this copy were wound back by hand, the installed version is remembered: an older signed
        # version on offer is refused, never installed.
        git("reset", "--hard", self.at("v0.0.1"), cwd=self.root)
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "up-to-date")
        self.assertEqual(self.head(), self.at("v0.0.1"))
        self.assertIn("never going back", {x["tag"]: x["why"] for x in r["refused"]}["v0.0.2"])

    def test_an_older_signed_version_on_another_branch_is_refused(self):
        self.release("0.0.3")
        U.run(root=self.root, h=self.h)
        git("checkout", "-b", "side", self.at("v0.0.1"), cwd=self.dev)  # an old signed version off history
        self.release("0.0.2")
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(self.head(), self.at("v0.0.3"))
        self.assertIn("never going back", {x["tag"]: x["why"] for x in r["refused"]}["v0.0.2"])

    def test_the_repos_own_allowed_signers_and_git_settings_are_ignored(self):
        # The repo ships an allowed-signers file with the attacker's key, and this copy's git config points
        # git at it (and at a fake ssh-keygen). Only ~/.moonstem/release-signers counts.
        (self.dev / "allowed_signers").write_text(f"{S.PRINCIPAL} namespaces=\"git\" {self.badpub}\n")
        (self.dev / ".gitsigners").write_text(f"* {self.badpub}\n")
        self.release("0.0.2", key=self.bad)
        U.run(root=self.root, h=self.h)                              # fetches the attacker's files' commit too
        git("config", "gpg.ssh.allowedSignersFile", str(self.dev / "allowed_signers"), cwd=self.root)
        old = self.head()
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(self.head(), old)
        self.assertIn("v0.0.2", {x["tag"] for x in r["refused"]})
        # git verify-tag, reading this copy's config, WOULD have accepted it: proof the trap is live
        self.assertEqual(subprocess.run(["git", "verify-tag", "refs/moonstem/tags/v0.0.2"], cwd=str(self.root),
                                        capture_output=True).returncode, 0)

    def test_a_tag_whose_code_has_another_version_is_refused(self):
        self.commit("0.0.2")
        git("push", "origin", "main", cwd=self.dev)
        self.sign("v0.0.5")                                           # signed by mistake on the wrong commit
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "up-to-date")
        self.assertIn("says version 0.0.2", r["refused"][0]["why"])

    def test_a_signed_tag_that_isnt_a_fast_forward_is_refused(self):
        (self.root / "local.txt").write_text("mine")
        git("add", ".", cwd=self.root)
        git("commit", "-m", "local work", cwd=self.root)
        old = self.head()
        self.release("0.0.2")
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(self.head(), old)
        self.assertIn("not a fast-forward", r["refused"][0]["why"])

    def test_a_pgp_style_signature_block_is_not_accepted(self):
        self.commit("0.0.2")
        git("push", "origin", "main", cwd=self.dev)
        body = (f"object {self.at('HEAD')}\ntype commit\ntag v0.0.2\ntagger t <t@t> 0 +0000\n\nMoonstem v0.0.2\n"
                "-----BEGIN PGP SIGNATURE-----\nAAAA\n-----END PGP SIGNATURE-----\n").encode()
        self.push_raw_tag("v0.0.2", body)
        r = U.run(root=self.root, h=self.h)
        self.assertIn("not with an SSH key", r["refused"][0]["why"])

    # --- the key store ---
    def test_trust_store_add_list_remove_and_revoke(self):
        fp = S.fingerprint(S.parse_key(self.pub)[1])
        listed = subprocess.run(["ssh-keygen", "-lf", str(self.key.with_suffix(".pub"))], capture_output=True,
                                text=True).stdout
        self.assertIn(fp, listed)                                    # same fingerprint ssh-keygen shows
        self.assertFalse(S.trust_add(self.pub, self.h)["added"])     # no duplicates
        with self.assertRaises(S.SigningError):
            S.parse_key("ssh-ed25519 notbase64!!")
        with self.assertRaises(S.SigningError):
            S.parse_key("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n")
        # rotate: pin the new key, sign with it, drop the old one
        newkey = self.t / "new_key"
        newpub = keygen(newkey)
        S.trust_add(newpub, self.h)
        self.release("0.0.2", key=newkey)
        self.assertTrue(S.trust_remove(fp, self.h))
        self.assertEqual([k["fingerprint"] for k in S.trusted(self.h)], [S.fingerprint(S.parse_key(newpub)[1])])
        self.assertEqual(U.run(root=self.root, h=self.h)["tag"], "v0.0.2")
        # revoke: once removed, its signatures count for nothing, and with no key left nothing installs at all
        # (it never falls back to unsigned updates)
        S.trust_remove(S.fingerprint(S.parse_key(newpub)[1]), self.h)
        self.assertTrue(U.signed_mode(self.h))
        self.release("0.0.3", key=newkey)
        with self.assertRaises(U.UpdateError):
            U.run(root=self.root, h=self.h)
        self.assertEqual(self.head(), self.at("v0.0.2"))

    # --- key expiry (a key trusted only until a date, by online clocks) ---
    def clock(self, *answers):
        """Pretend the trusted online clocks answered these times (None: that source didn't answer)."""
        it = itertools.cycle(answers or (None,))
        old = S._source_time
        S._source_time = lambda url: next(it)
        S._clock.update(at=None, now=None)
        self.addCleanup(lambda: (setattr(S, "_source_time", old), S._clock.update(at=None, now=None)))

    def fp(self, pub=None):
        return S.fingerprint(S.parse_key(pub or self.pub)[1])

    def test_an_expiring_key_works_until_its_day_and_not_after(self):
        self.assertTrue(S.trust_expire(self.fp(), "2030-06-30", self.h))
        line = S.signers_path(self.h).read_text().splitlines()[1]
        self.assertIn('namespaces="git",valid-before="20300701Z" ssh-ed25519', line)   # standard SSH syntax
        self.assertEqual(S.last_day(S.trusted(self.h)[0]["expires"]), "2030-06-30")
        self.clock(time.time())                                        # online clocks say: today
        self.release("0.0.2")
        self.assertEqual(U.run(root=self.root, h=self.h)["tag"], "v0.0.2")
        self.clock(S.trusted(self.h)[0]["expires"] + 1)                # online clocks say: just past June 30
        self.release("0.0.3")
        r = U.run(root=self.root, h=self.h)
        self.assertNotEqual(r.get("tag"), "v0.0.3")
        self.assertIn("expired after 2030-06-30", str(r.get("refused")))
        self.assertEqual(self.head(), self.at("v0.0.2"))

    def test_setting_this_computers_clock_back_doesnt_revive_an_expired_key(self):
        S.trust_expire(self.fp(), "2030-06-30", self.h)
        later = S.trusted(self.h)[0]["expires"] + 86400
        self.clock(None, later, None)            # one online clock answers; this computer's own clock says 2026
        self.release("0.0.2")
        self.assertNotEqual(U.run(root=self.root, h=self.h).get("tag"), "v0.0.2")
        self.assertEqual(self.head(), self.at("v0.0.1"))

    def test_an_expiring_key_is_refused_when_no_online_clock_answers(self):
        S.trust_expire(self.fp(), "2030-06-30", self.h)
        self.clock(None)
        self.release("0.0.2")
        r = U.run(root=self.root, h=self.h)
        self.assertNotEqual(r.get("tag"), "v0.0.2")
        self.assertIn("no online clock answered", str(r.get("refused")))

    def test_a_key_without_expiry_never_asks_the_clock(self):
        def boom(url):
            raise AssertionError("asked an online clock for a key that doesn't expire")
        self.clock()
        S._source_time = boom
        self.release("0.0.2")
        self.assertEqual(U.run(root=self.root, h=self.h)["tag"], "v0.0.2")

    def test_rotation_with_expiry_the_new_key_carries_on(self):
        newkey = self.t / "new_key"
        newpub = keygen(newkey)
        S.trust_add(newpub, self.h)
        S.trust_expire(self.fp(), "2027-06-30", self.h)
        self.clock(S.trusted(self.h)[0]["expires"] + 1)                # after the old key's end
        self.release("0.0.2", key=newkey)
        self.assertEqual(U.run(root=self.root, h=self.h)["tag"], "v0.0.2")
        self.assertEqual([k["expires"] is None for k in S.trusted(self.h)], [False, True])

    def test_expire_dates_and_never(self):
        with self.assertRaises(S.SigningError):
            S.trust_expire(self.fp(), "30/06/2027", self.h)
        self.assertFalse(S.trust_expire("SHA256:nope", "2027-06-30", self.h))
        S.trust_expire(self.fp(), "2027-06-30", self.h)
        S.trust_expire(self.fp(), "never", self.h)
        self.assertIsNone(S.trusted(self.h)[0]["expires"])
        self.assertNotIn("valid-before", S.signers_path(self.h).read_text())

    def test_unknown_or_bad_key_options_make_the_line_untrusted(self):
        p = S.signers_path(self.h)
        p.write_text(p.read_text() + "".join(f'moonstem-release namespaces="git",{o} {self.badpub}\n' for o in
                     ('valid-before="20301301Z"', 'valid-before="20300101"', 'cert-authority',
                      'valid-before="20300101Z",cert-authority')))
        self.assertEqual(len(S.trusted(self.h)), 1)

    def test_a_key_pinned_twice_takes_the_strictest_end_date(self):
        p = S.signers_path(self.h)
        line = p.read_text().splitlines()[1]
        dated = line.replace('namespaces="git"', 'namespaces="git",valid-before="20300701Z"')
        for order in ((line, dated), (dated, line)):
            p.write_text("\n".join(order) + "\n")
            keys = S.trusted(self.h)
            self.assertEqual(len(keys), 1)
            self.assertEqual(S.last_day(keys[0]["expires"]), "2030-06-30")
        S.trust_expire(self.fp(), "2031-01-01", self.h)
        self.assertEqual(p.read_text().count("ssh-ed25519"), 1)          # written back once

    def test_past_releases_still_count_for_release_after_the_end_date(self):
        S.trust_expire(self.fp(), "2030-06-30", self.h)
        self.clock(S.trusted(self.h)[0]["expires"] + 1)
        raw = self.raw_tag("v0.0.1")
        self.assertFalse(S.verify_tag(raw, "v0.0.1", self.h)["ok"])                   # not installable any more
        self.assertTrue(S.verify_tag(raw, "v0.0.1", self.h, expiry=False)["ok"])     # but still the last release

    def test_odd_dates_are_refused(self):
        for day in ("9999-12-31", "1969-12-31", "0999-01-01", "2027-02-30"):
            with self.assertRaises(S.SigningError):
                S.trust_expire(self.fp(), day, self.h)

    def test_a_broken_clock_answer_counts_as_no_answer(self):
        import http.client
        import urllib.request
        old = urllib.request.OpenerDirector.open
        def bad(self_, *a, **kw):
            raise http.client.BadStatusLine("junk from a proxy")
        urllib.request.OpenerDirector.open = bad
        try:
            self.assertIsNone(S._source_time("https://example.invalid"))
        finally:
            urllib.request.OpenerDirector.open = old
        self.clock(None)
        self.assertIsNone(S.online_now())

    def test_the_cached_time_never_lags_this_computers_clock(self):
        self.clock(100.0)
        S.online_now()
        self.assertGreaterEqual(S.online_now(), time.time() - 1)

    def test_online_clock_takes_the_latest_answer_and_only_https(self):
        self.clock(100.0, None, 5e9)
        self.assertEqual(S.online_now(), 5e9)
        self.assertTrue(all(u.startswith("https://") for u in S.TIME_SOURCES))

    def test_the_signers_file_ignores_lines_it_didnt_write(self):
        p = S.signers_path(self.h)
        p.write_text(p.read_text() + f"* {self.badpub}\nother namespaces=\"git\" {self.badpub}\n")
        self.assertEqual(len(S.trusted(self.h)), 1)
        self.release("0.0.2", key=self.bad)
        self.assertNotEqual(U.run(root=self.root, h=self.h).get("tag"), "v0.0.2")

    def test_a_damaged_signers_file_fails_closed(self):
        old = self.head()
        self.commit("0.0.2", "evil")
        git("push", "origin", "main", cwd=self.dev)                  # unsigned code on main
        p = S.signers_path(self.h)
        p.write_text(p.read_text(), encoding="utf-16")                # PowerShell 5's '>' writes UTF-16
        self.assertTrue(U.signed_mode(self.h))
        with self.assertRaises(U.UpdateError):
            U.run(root=self.root, h=self.h)                          # the Update click: refuses, never pulls main
        U._save_state(self.h, last_check=0, last_attempt=0)
        self.assertTrue(U.auto(h=self.h, root=self.root).startswith("error"))
        self.assertEqual(self.head(), old)

    def test_a_signers_file_with_a_bom_still_works(self):
        p = S.signers_path(self.h)
        p.write_text(p.read_text(), encoding="utf-8-sig")             # Notepad's UTF-8 with BOM
        self.assertEqual(len(S.trusted(self.h)), 1)
        self.release("0.0.2")
        self.assertEqual(U.run(root=self.root, h=self.h)["tag"], "v0.0.2")

    def test_an_extra_signature_block_after_a_real_one_is_refused(self):
        self.release("0.0.2")
        good = self.raw_tag("v0.0.2")
        git("push", "origin", ":refs/tags/v0.0.2", cwd=self.dev)
        self.push_raw_tag("v0.0.2", good + good[good.index(b"-----BEGIN SSH SIGNATURE-----"):])
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "up-to-date")
        self.assertEqual({x["tag"] for x in r["refused"]}, {"v0.0.2"})

    def test_a_flood_of_fake_tags_is_capped(self):
        self.release("0.0.2")
        fake = self.t / "fake"
        fake.mkdir()
        paths = []
        for i in range(U.MAX_CHECKS + 5):
            name = f"v9.{i}.0"
            body = (f"object {self.at('HEAD')}\ntype commit\ntag {name}\ntagger t <t@t> 0 +0000\n\nMoonstem {name}\n"
                    "-----BEGIN SSH SIGNATURE-----\nAAAA\n-----END SSH SIGNATURE-----\n")
            (fake / name).write_bytes(body.encode())
            paths.append(str(fake / name))
        shas = subprocess.run(["git", "hash-object", "-t", "tag", "-w", "--literally", "--stdin-paths"],
                              cwd=str(self.remote), input="\n".join(paths) + "\n", capture_output=True, text=True,
                              check=True).stdout.split()
        subprocess.run(["git", "update-ref", "--stdin"], cwd=str(self.remote), check=True,
                       input="".join(f"create refs/tags/v9.{i}.0 {sha}\n" for i, sha in enumerate(shas)).encode())
        t0 = time.time()
        r = U.run(root=self.root, h=self.h)
        self.assertEqual(r["status"], "up-to-date")                  # the flood is checked first and stops the look
        self.assertTrue(any("not checked" in x["why"] for x in r["refused"]))
        self.assertEqual(len([x for x in r["refused"] if "doesn't match" in x["why"]]), U.MAX_CHECKS)

    def test_a_tag_disappearing_from_github_is_logged(self):
        self.release("0.0.2")
        git("reset", "--hard", "HEAD~1", cwd=self.dev)
        U._save_state(self.h, newest_seen="v0.0.2")
        git("push", "origin", ":refs/tags/v0.0.2", cwd=self.dev)
        U.run(root=self.root, h=self.h)
        self.assertIn("v0.0.2 was on GitHub before", (self.h / "update.log").read_text())

    def test_missing_ssh_keygen_is_an_error_not_a_refusal(self):
        self.release("0.0.2")
        real = S.ssh_keygen
        S.ssh_keygen = lambda: (_ for _ in ()).throw(S.SigningError("ssh-keygen isn't installed"))
        try:
            with self.assertRaises(U.UpdateError):
                U.run(root=self.root, h=self.h)
        finally:
            S.ssh_keygen = real
        self.assertIn("ssh-keygen", U.state(self.h)["last_error"])
        self.assertNotIn("refused", U.state(self.h))

    def test_release_shows_the_commits_ignores_unsigned_tags_and_signs(self):
        git("tag", "v99.0.0", cwd=self.dev)                          # an unsigned tag someone pushed
        git("push", "origin", "v99.0.0", cwd=self.dev)
        self.commit("0.0.2", "new feature \x1b[2K\rhidden")
        asked = []
        real, real_signer = S.confirm, S.signer
        S.confirm = lambda prompt: asked.append(prompt) or "v0.0.2"
        # the test keys live in a temp folder whose permissions Windows' OpenSSH rejects: sign with the one on PATH
        S.signer = lambda: shutil.which("ssh-keygen")
        try:
            r = S.release(push=True, key=self.key, h=self.h, root=self.dev)
            self.assertEqual(r["tag"], "v0.0.2")
            S.confirm = lambda prompt: "no"
            self.commit("0.0.3")
            with self.assertRaises(S.SigningError):
                S.release(push=True, key=self.key, h=self.h, root=self.dev)   # not confirmed: not signed
        finally:
            S.confirm, S.signer = real, real_signer
        self.assertEqual(U.run(root=self.root, h=self.h)["tag"], "v0.0.2")
        self.assertEqual(git("tag", "-l", "v0.0.2", cwd=self.dev).strip(), "v0.0.2")   # a real tag in the repo
        with self.assertRaises(S.SigningError):                       # a key that isn't pinned can't release
            S.release(push=False, key=self.bad, h=self.h, root=self.dev)

    def test_a_failed_reinstall_doesnt_block_the_next_release(self):
        self.release("0.0.2")
        U._pip = lambda root: (_ for _ in ()).throw(U.UpdateError("pip install failed: broken dependency"))
        with self.assertRaises(U.UpdateError):
            U.run(root=self.root, h=self.h)                          # merged, but the install failed
        self.assertTrue(U.state(self.h)["pip_pending"])
        self.release("0.0.3")                                        # the fix
        with self.assertRaises(U.UpdateError):                       # pip still broken (its own error)...
            U.run(root=self.root, h=self.h)
        self.assertEqual(self.head(), self.at("v0.0.3"))             # ...yet v0.0.3 arrived
        self.assertIn("pip", (self.h / "update.log").read_text())

    def test_status_says_when_this_copy_is_past_the_last_signed_version(self):
        (self.root / "local.txt").write_text("mine")
        git("add", ".", cwd=self.root)
        git("commit", "-m", "local", cwd=self.root)
        r = U.run(root=self.root, h=self.h, dry_run=True)
        self.assertEqual(r["past_base"], 1)

    def test_a_huge_tag_object_is_refused_unread(self):
        self.commit("0.0.2")
        git("push", "origin", "main", cwd=self.dev)
        body = (f"object {self.at('HEAD')}\ntype commit\ntag v0.0.2\ntagger t <t@t> 0 +0000\n\nMoonstem v0.0.2\n"
                + "x" * 100_000 + "\n-----BEGIN SSH SIGNATURE-----\nAAAA\n-----END SSH SIGNATURE-----\n").encode()
        self.push_raw_tag("v0.0.2", body)
        r = U.run(root=self.root, h=self.h)
        self.assertIn("too big", r["refused"][0]["why"])

    def test_odd_text_from_outside_is_made_safe_to_print(self):
        self.assertEqual(S.clean("a\x1b[31mb\nc"), "a?[31mb c")

    def test_restart_unit_only_takes_a_service_name(self):
        with self.assertRaises(U.UpdateError):
            U.restart_unit("x; rm -rf ~")


if __name__ == "__main__":
    unittest.main()
