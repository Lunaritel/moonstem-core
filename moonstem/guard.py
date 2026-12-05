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
    ("a GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("a Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("an npm token", re.compile(r"\bnpm_[A-Za-z0-9]{30,}")),
    ("a SendGrid key", re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{30,}")),
    ("a Discord token", re.compile(r"\b[MNO][A-Za-z0-9]{23,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}")),
    ("an API key or token", re.compile(        # api_key=..., "token": "...", client_secret: ... with a long value
        r"\b(?:api[_ -]?key|access[_ -]?token|auth[_ -]?token|refresh[_ -]?token|secret[_ -]?key|client[_ -]?secret|"
        r"token|secret)[\"']?\s*[:=]\s*[\"']?(?=[A-Za-z0-9_\-./+=]*\d)[A-Za-z0-9_\-./+=]{16,}", re.IGNORECASE)),
        # (the value needs a digit, as real keys have: "token = request.headers.get" is code, not a key)
    ("a login token (JWT)", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("a password", re.compile(
        r"\b(?:password|passwd|passphrase|pwd|pw|passcode|pass\s*code|pin(?:\s*code)?)\b"
        r"(?:\s+(?:for|to|on)\s+[\w.@ -]{1,30}?)?\s*(?:is|was|=|:)\s*[\"']?\S{3,}", re.IGNORECASE)),
    # No "is" or ":" ("password hunter2", "PIN 4821"): only when what follows looks like one, so "password
    # manager" or "pin the tab" stay fine.
    ("a password", re.compile(r"\b(?:password|passwd|passphrase|pwd|pw)\s+(?=\S*[\d!@#$%^&*])\S{4,}", re.IGNORECASE)),
    ("a PIN", re.compile(r"\bpin(?:\s*code)?\s+\d{4,8}\b", re.IGNORECASE)),
    ("a US social security number", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
]
CARD = re.compile(r"\b(?:\d[ .-]?){13,19}\b")
# Words that make "password: ..." a description rather than an actual password. The word must stand on its
# own (followed by a space, the end, or punctuation then a space): "Short!Cake99" or "hidden-valley-42" are
# passwords that merely start with one of these words.
NOT_A_SECRET = re.compile(r"\b(?:password|pin)\s*(?:is|was|:)\s*(?:stored|saved|in|on|managed|changed|reset|"
                          r"the same|weak|strong|long|short|hidden|secret|private)(?=[.,;!?]?(?:\s|$))", re.IGNORECASE)
# After a word that describes the password itself ("hidden", "weak"...), the rest of the sentence can still give
# it away: "the wifi password is hidden, it's T0ps3cret!". A token there with letters AND digits or symbols counts.
DESCRIBES_IT = re.compile(r"\b(?:weak|strong|long|short|hidden|secret|private|same)\b", re.IGNORECASE)
LOOKS_LIKE_ONE = re.compile(r"(?<![\w'])(?=[^\s.,;!?]*[A-Za-z])(?=[^\s.,;!?]*[\d!@#$%^&*])[^\s,;]{6,}")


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
        for m in pattern.finditer(text):           # every match: an excused first one mustn't hide a real one
            if kind != "a password":
                return kind
            excuse = NOT_A_SECRET.match(text, m.start())   # judged on the text itself ("is the same as before")
            if not excuse:
                return kind
            if DESCRIBES_IT.search(excuse.group(0)):       # excused, but the rest of the sentence may give it away
                rest = re.split(r"[.!?\n](?:\s|$)", text[excuse.end():], maxsplit=1)[0]
                if LOOKS_LIKE_ONE.search(rest):
                    return kind
    for m in CARD.finditer(text):
        if _card_in(m.group(0)):
            return "a payment card number"
    return None


def _card_in(run: str) -> bool:
    """Is there a card number in this run of digit groups? The run can be longer than the card ("4111 1111
    1111 1111 12" ends with an expiry month), so try every span of whole groups, not just the whole run."""
    groups = [g for g in re.split(r"[ .-]", run) if g]
    for i in range(len(groups)):
        for j in range(len(groups), i, -1):
            digits = "".join(groups[i:j])
            if 13 <= len(digits) <= 19 and len(set(digits)) > 1 and luhn_ok(digits):
                return True
    return False
