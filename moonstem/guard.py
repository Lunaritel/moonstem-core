"""Secret guard: refuse to store things that would be dangerous if the memory file were copied.

The database is a plain, unencrypted file. So before any save, the text is checked against
patterns for passwords, API keys, private keys, card numbers and ID numbers. It's a seatbelt,
not a vault: pattern matching catches common accidents, not every possible secret.
"""
from __future__ import annotations

import re

# (what it is, pattern). Patterns are deliberately specific to keep false alarms rare.
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("an Anthropic/OpenAI-style API key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}")),
    ("a GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}")),
    ("an AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a Stripe key", re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{20,}")),
    ("a login token (JWT)", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("a password", re.compile(
        r"\b(?:password|passwd|pwd|passcode|pass\s*code|pin(?:\s*code)?)\b(?:\s+(?:for|to|on)\s+[\w.@ -]{1,30}?)?"
        r"\s*(?:is|was|=|:)\s*[\"']?\S{3,}", re.IGNORECASE)),
    ("a US social security number", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
]
CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
# Words that make "password: ..." a description rather than an actual password.
NOT_A_SECRET = re.compile(r"\b(?:password|pin)\s*(?:is|was|:)\s*(?:stored|saved|in|on|managed|changed|reset|"
                          r"the same|weak|strong|long|short|hidden|secret|private)\b", re.IGNORECASE)


def luhn_ok(digits: str) -> bool:
    """The Luhn checksum that every real card number passes (and most random digit runs fail).

    From the right, double every second digit (subtract 9 if that's over 9), add everything up:
    a valid number's total ends in 0.
    """
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
    return total % 10 == 0


def find_secret(text: str) -> str | None:
    """Return what kind of secret the text seems to contain, or None if it looks clean."""
    if not text:
        return None
    for kind, pattern in PATTERNS:
        m = pattern.search(text)
        if m and not (kind == "a password" and NOT_A_SECRET.search(m.group(0))):
            return kind
    for m in CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and len(set(digits)) > 1 and luhn_ok(digits):
            return "a payment card number"
    return None
