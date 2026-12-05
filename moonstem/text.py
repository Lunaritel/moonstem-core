"""Small text helpers. No AI involved: plain string processing."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Iterable

# Letters and digits of any script (\w is Unicode-aware for str patterns): "résumé", "東京" and "Ελλάδα"
# are words too. It used to be [A-Za-z0-9_], which made non-English notes unsearchable.
TOKEN = re.compile(r"\w{2,}")

# Very common words carry no meaning for search ("the", "how"...), so we drop them.
STOP = set(
    "the a an and or of to in on for is are was were be been it this that with as at by from "
    "how what why when where who which do does did can could should would i you we they my me".split()
)


def est_tokens(text: str) -> int:
    """Rough token estimate. English averages about 4 characters per token."""
    return max(1, len(text) // 4)


def auto_summary(body: str, limit: int = 200) -> str:
    """If the AI gives no summary, use the first sentence(s) of the body, up to `limit` chars."""
    text = " ".join(body.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    dot = cut.rfind(". ")
    return cut[: dot + 1] if dot > 60 else cut.rstrip() + "..."


def normalize_name(name: str) -> str:
    """Universe and space names: lowercase, trimmed, inner spaces become dashes."""
    return "-".join(name.strip().lower().split())


def normalize_tags(tags: Iterable[str]) -> str:
    """{'#Biology', 'cell bio'} -> 'biology cell-bio' (sorted, unique, space separated)."""
    clean = {normalize_name(t.lstrip("#")) for t in tags if t and t.strip("# ")}
    return " ".join(sorted(clean))


def fts_query(text: str, max_terms: int = 24) -> str:
    """Turn free text into a safe FTS5 query.

    "How do cells make energy?" -> '"cells"* OR "make"* OR "energy"*'
      - quoting each word stops user text from being read as FTS syntax
      - the * means prefix match, so "cell" also finds "cells"
      - OR means any word can match; BM25 then ranks nodes that match more words higher
    """
    words = [w.lower() for w in TOKEN.findall(text)]
    words = [w for w in words if w not in STOP] or words
    unique = list(dict.fromkeys(words))[:max_terms]
    return " OR ".join(f'"{w}"*' for w in unique)


# ----------------------------------------------------------------------------- Phase 2
# [[Title]], [[Title|shown text]]. No "[" inside and bounded lengths: a long run of "[" used to make this take
# time growing with the square of its length (100 KB: minutes, holding the lock every memory tool waits on).
WIKILINK = re.compile(r"\[\[([^\[\]|#\n]{1,200})(?:[#|][^\[\]\n]{0,200})?\]\]")
MAX_TITLE = 200                 # characters
MAX_BODY = 100_000              # characters (the longest real note is a few thousand)
_LINE_BREAKERS = re.compile(r"[\s\x00-\x1f\x7f-\x9f]+")


def one_line(s: str, limit: int = MAX_TITLE) -> str:
    """Text made safe to show on one line: newlines, tabs and control characters become single spaces, and it is
    cut to `limit` characters. Titles go through this, so a title can't start a fake block in the recall text
    (a newline then "## ... [id:...]") or send terminal control codes to the screen."""
    return _LINE_BREAKERS.sub(" ", str(s or "")).strip()[:limit]


def defuse_ids(s: str) -> str:
    """Note text with any "[id:" written inside it made harmless (the colon becomes a look-alike ratio sign), so
    text in a note can't pose as the header of another note, or make the hook log a recall of a note not shown."""
    return str(s or "").replace("[id:", "[id" + chr(0x2236))


HASHTAG = re.compile(r"(?<![\w&#/])#([A-Za-z][\w-]{1,40})")            # #biology, not C# or url#anchor


def wikilinks(text: str) -> list[str]:
    """'see [[Cells]] and [[DNA|genes]]' -> ['Cells', 'DNA'] (unique, in order)."""
    return list(dict.fromkeys(t.strip() for t in WIKILINK.findall(text) if t.strip()))


def hashtags(text: str) -> list[str]:
    return list(dict.fromkeys(t.lower() for t in HASHTAG.findall(text)))


@lru_cache(maxsize=100_000)   # remember results: the same words get stemmed again and again
def stem(word: str) -> str:
    """A tiny stemmer: chops common English endings so 'cells'/'cell', 'running'/'run' match.

    Real stemmers (like the Porter stemmer the search index uses) have ~60 rules; these few
    cover most cases and that's all the similarity score needs.
    """
    w = word
    if w.endswith(("sses", "xes", "zes", "ches", "shes")) and len(w) >= 5:   # classes, boxes
        w = w[:-2]
    else:
        for suffix, repl, min_len in (("ies", "y", 5), ("ing", "", 6), ("ed", "", 5),
                                      ("ly", "", 5), ("s", "", 4)):
            if len(w) >= min_len and w.endswith(suffix) and not w.endswith("ss"):
                w = w[: len(w) - len(suffix)] + repl
                break
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "aeiouls":   # runn -> run
        w = w[:-1]
    return w


def terms(text: str) -> dict[str, tuple[int, str]]:
    """Count meaningful words: {stem: (count, first surface form)}. Stopwords are skipped."""
    out: dict[str, tuple[int, str]] = {}
    for w in TOKEN.findall(text.lower()):
        if w in STOP or w.isdigit():
            continue
        s = stem(w)
        n, surface = out.get(s, (0, w))
        out[s] = (n + 1, surface)
    return out


def normalize_keywords(keywords) -> str:
    """["Vehicle", "car insurance"] -> 'vehicle car insurance' (lowercase words, unique, in order)."""
    if isinstance(keywords, str):
        keywords = [keywords]
    words = [w.lower() for k in keywords or [] for w in TOKEN.findall(k)]
    return " ".join(dict.fromkeys(words))
