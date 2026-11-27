"""Plain data objects returned by the Vault."""
from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass, field


@dataclass
class Node:
    id: str
    universe: str
    space: str | None
    kind: str
    title: str
    summary: str
    body: str
    tags: list[str]
    source: str
    importance: float
    hits: int
    created: float
    updated: float
    accessed: float
    version: int
    keywords: list[str] = field(default_factory=list)   # words people might ask with (document expansion)
    # Not stored: notices for the AI after a save, e.g. possible duplicates to decide on.
    warnings: list[dict] = field(default_factory=list)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Node":
        d = dict(row)
        d["tags"] = d["tags"].split() if d["tags"] else []
        if "keywords" in d:
            d["keywords"] = d["keywords"].split() if d["keywords"] else []
        return cls(**d)

    def card(self) -> dict:
        """Compact view: what search results show, so the AI spends few tokens."""
        return {"id": self.id, "universe": self.universe, "space": self.space,
                "kind": self.kind, "title": self.title, "summary": self.summary, "tags": self.tags}

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Edge:
    src: str
    dst: str
    rel: str
    weight: float
    note: str
    created: float
    origin: str = "manual"     # manual (deliberate), auto (similarity), wikilink ([[...]] in text)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Edge":
        return cls(**dict(row))


@dataclass
class Hit:
    """One search result: the node plus how well it matched (0..1, best match = 1)."""
    node: Node
    score: float
    why: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {**self.node.card(), "score": round(self.score, 3), "why": self.why}
