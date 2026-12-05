"""How similar are two notes? (Phase 2, used for auto-linking and duplicate warnings.)

Method: TF-IDF vectors compared with cosine similarity. See docs/LEARN.md (Phase 2).

  TF  (term frequency)          how often a word appears in this note (more = more about it)
  IDF (inverse document freq.)  how rare the word is across all notes (rarer = more telling)
  weight(word) = (1 + log TF) * IDF
  cosine(A, B) = how much the two weight-lists point the same way: 0 = nothing shared, 1 = identical

Candidate generation + rerank: the full-text index first finds ~20 notes that share any
words (fast, rough), then only those get the precise cosine score (slower, exact).
"""
from __future__ import annotations

import math
import sqlite3

from .text import fts_query, terms

MAX_TERMS = 40        # only the 40 most frequent words of a note count, which keeps scoring fast
BODY_CHARS = 4000     # long bodies: the opening is enough to tell what a note is about
MIN_COLLECTION = 50   # word rarity is computed as if there were at least this many notes (smoothing)
CANDIDATE_TERMS = 8   # how many distinctive words are used to find candidates
FIELD_BOOST = {"title": 3, "tags": 2, "keywords": 2, "summary": 1, "body": 1}
# For duplicate checks only the content counts: same text under a different title is still a duplicate.
CONTENT_ONLY = {"summary": 1, "body": 1}
MIN_CONTENT_TERMS = 5   # too little text to call two notes duplicates by content alone


class Similarity:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self._df: dict[str, int] = {}      # cache: word -> how many notes contain it
        self._df_at = 0                    # note count when the df cache was started
        self._n = 0
        # cache: (note id, version, fields) -> word counts. A note's version changes on every
        # edit, so a stale entry is never used. This is called *memoization*.
        self._counts_cache: dict[tuple, dict] = {}

    def invalidate(self) -> None:
        """Called after writes. Word rarity only shifts noticeably when the collection grows a lot,
        so the df cache is kept until the number of notes changes by more than 10%."""
        self._n = 0
        n = self._total()
        if abs(n - self._df_at) > max(20, self._df_at // 10) or len(self._df) > 50_000:
            self._df.clear()
            self._df_at = n
        if len(self._counts_cache) > 20_000:
            self._counts_cache.clear()

    # ------------------------------------------------------------------ pieces
    def _total(self) -> int:
        if not self._n:
            self._n = self.db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        return self._n

    def _idf(self, surface: str) -> float:
        if surface not in self._df:
            self._df[surface] = self.db.execute(
                "SELECT COUNT(*) FROM nodes_fts WHERE nodes_fts MATCH ?", (f'"{surface}"',)).fetchone()[0]
        # Smoothing: compute rarity as if there were at least MIN_COLLECTION notes. In a tiny memory
        # (say 1 note), every word in it looks "common" (in 100% of notes) and every missing word
        # looks very rare, so a question's absent words drowned out its matching ones and recall
        # came back empty. Found in the first real use. Above MIN_COLLECTION notes nothing changes.
        n = max(self._total(), MIN_COLLECTION)
        return math.log((n + 1) / (self._df[surface] + 0.5))

    def _counts(self, row, fields: dict[str, int] = FIELD_BOOST) -> dict[str, tuple[int, str]]:
        # Keyed by the text itself, not the version number: undo puts an old version number back, so
        # "same id + version + title" could mean different text.
        key = (row["id"], tuple(fields), hash(tuple(row[f] or "" for f in fields)))
        if key not in self._counts_cache:
            self._counts_cache[key] = self._count_terms(row, fields)
        return self._counts_cache[key]

    def _count_terms(self, row, fields: dict[str, int]) -> dict[str, tuple[int, str]]:
        counts: dict[str, tuple[int, str]] = {}
        for field_name, boost in fields.items():
            text = row[field_name] or ""
            if field_name == "body":
                text = text[:BODY_CHARS]
            for stem_, (n, surface) in terms(text.replace("-", " ")).items():
                old_n, old_s = counts.get(stem_, (0, surface))
                counts[stem_] = (old_n + n * boost, old_s)
        top = sorted(counts.items(), key=lambda kv: kv[1][0], reverse=True)[:MAX_TERMS]
        return dict(top)

    def vector(self, row, fields: dict[str, int] = FIELD_BOOST) -> dict[str, float]:
        vec = {}
        for stem_, (tf, surface) in self._counts(row, fields).items():
            w = (1 + math.log(tf)) * self._idf(surface)
            if w > 0:
                vec[stem_] = w
        return vec

    def query_vector(self, text: str) -> dict[str, float]:
        """A search question as a weight-list, comparable with note and cluster vectors.
        (Not cached: every question is different.)"""
        row = {"title": "", "tags": "", "summary": "", "body": text}
        vec = {}
        for stem_, (tf, surface) in self._count_terms(row, {"body": 1}).items():
            w = (1 + math.log(tf)) * self._idf(surface)
            if w > 0:
                vec[stem_] = w
        return vec

    @staticmethod
    def cosine(a: dict[str, float], b: dict[str, float]) -> float:
        if not a or not b:
            return 0.0
        if len(a) > len(b):
            a, b = b, a
        dot = sum(w * b.get(t, 0.0) for t, w in a.items())
        if dot == 0:
            return 0.0
        return dot / (math.sqrt(sum(w * w for w in a.values())) * math.sqrt(sum(w * w for w in b.values())))

    def content_similarity(self, a, b) -> float:
        """Similarity of the text alone (titles and tags ignored), for duplicate detection."""
        va, vb = self.vector(a, CONTENT_ONLY), self.vector(b, CONTENT_ONLY)
        if min(len(va), len(vb)) < MIN_CONTENT_TERMS:
            return 0.0
        return round(self.cosine(va, vb), 4)

    # ------------------------------------------------------------------ main entry
    def similar_to(self, row, limit: int = 20) -> list[tuple[str, float]]:
        """Notes in the same universe most similar to `row`, best first: [(id, 0..1), ...]."""
        counts = self._counts(row)
        mine = self.vector(row)
        # Find candidates with the note's most *distinctive* words, not its most frequent ones.
        # A word in 30% of all notes would drag thousands of rows into the query, and it
        # says little about what this note is about.
        n = self._total()
        surfaces = {stem_: surface for stem_, (_, surface) in counts.items()}
        ranked = sorted(mine, key=mine.get, reverse=True)
        picked = [surfaces[t] for t in ranked if self._df.get(surfaces[t], 0) <= max(50, n * 0.2)][:CANDIDATE_TERMS]
        q = fts_query(" ".join(picked or [surfaces[t] for t in ranked[:3]]), max_terms=CANDIDATE_TERMS)
        if not q:
            return []
        candidates = self.db.execute(
            "SELECT n.* FROM nodes_fts JOIN nodes n ON n.rowid = nodes_fts.rowid "
            "WHERE nodes_fts MATCH ? AND n.universe = ? AND n.id <> ? AND n.kind <> 'stub' "
            "ORDER BY bm25(nodes_fts, 6.0, 3.0, 1.0, 4.0, 4.0) LIMIT ?",
            (q, row["universe"], row["id"], limit)).fetchall()
        scored = [(c["id"], round(self.cosine(mine, self.vector(c)), 4)) for c in candidates]
        return sorted((s for s in scored if s[1] > 0), key=lambda s: s[1], reverse=True)
