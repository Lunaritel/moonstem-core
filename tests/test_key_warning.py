"""Warn when a trusted release key ends within 30 days (or already ended): signing, status, hook (once a day)."""
import base64
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from moonstem import hook
from moonstem import signing as S
from moonstem import update as U

DAY = 86400


def fake_key(seed: int) -> str:
    name = b"ssh-ed25519"
    blob = len(name).to_bytes(4, "big") + name + (32).to_bytes(4, "big") + bytes([seed]) * 32
    return "ssh-ed25519 " + base64.b64encode(blob).decode()


class KeyWarningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.h = Path(self.tmp.name)
        self._db = os.environ.get("MOONSTEM_DB")
        os.environ["MOONSTEM_DB"] = str(self.h / "moonstem.db")

    def tearDown(self):
        if self._db is None:
            os.environ.pop("MOONSTEM_DB", None)
        else:
            os.environ["MOONSTEM_DB"] = self._db
        self.tmp.cleanup()

    def pin(self, days_left):
        """Pin a key that ends days_left days from now (None: no end date). Returns its fingerprint."""
        k = fake_key(1)
        S.trust_add(k, self.h)
        fp = S.trusted(self.h)[0]["fingerprint"]
        if days_left is not None:
            keys = S.trusted(self.h)
            keys[0]["expires"] = time.time() + days_left * DAY
            S._write_signers(keys, self.h)
        return fp

    def test_quiet_when_far_or_no_expiry(self):
        self.pin(None)
        self.assertEqual(S.key_warnings(self.h), [])
        self.pin(90)
        self.assertEqual(S.key_warnings(self.h), [])

    def test_warns_at_ten_days(self):
        self.pin(10)
        [w] = S.key_warnings(self.h)
        keys = S.trusted(self.h)
        self.assertIn(S.last_day(keys[0]["expires"]), w)
        self.assertIn("days left", w)
        self.assertIn("docs/RELEASE-KEYS.md", w)

    def test_ended(self):
        fp = self.pin(-3)
        [w] = S.key_warnings(self.h)
        self.assertIn("has ended", w)
        self.assertIn(f"update trust remove {fp}", w)

    def test_broken_signers_file(self):
        (self.h / "release-signers").write_bytes(b"\xff\xfe\x00garbage")
        self.assertEqual(S.key_warnings(self.h), [])

    def test_status_lines_include_it(self):
        self.pin(10)
        self.assertIn("days left", U._status_lines({}))

    def test_hook_shows_once_per_day(self):
        self.pin(10)

        def shown(day):
            with mock.patch("moonstem.hook._today", return_value=day):
                out = hook.hook_output(None, "ok")
            return json.loads(out)["systemMessage"] if out else ""

        self.assertIn("days left", shown("2030-01-01"))
        self.assertEqual(shown("2030-01-01"), "")
        self.assertIn("days left", shown("2030-01-02"))


if __name__ == "__main__":
    unittest.main()
