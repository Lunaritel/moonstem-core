"""Phase 3: clusters. The network sorts itself into sections, sub-sections, and bridges.

Pipeline (run by Vault.consolidate, once per universe; clusters never cross universes):
  1. Louvain community detection on the weighted link graph → top-level clusters
  2. Re-run inside each big cluster at a higher "zoom" → sub-clusters (up to MAX_DEPTH levels)
  3. Keyword signature per cluster (words common inside it, rare elsewhere) → automatic names
  4. Notes with no links get placed in the cluster whose signature they match best
  5. Membership strengths: each note's share of link weight into *every* cluster it touches,
     weak ties included, so a note has a whole profile, not just one home.
     A note strongly (≥ BRIDGE_MIN) in 2+ clusters is a *bridge*.
  6. New clusters are matched to the previous run's (by member overlap), so ids and names stay stable.

Clusters are *derived data*: always rebuildable from notes and links, so they're not in undo history.
"""
from __future__ import annotations

import json
import math
import random
import time
import uuid
from collections import defaultdict

from .db import NODE_COLS

MIN_NOTES = 30          # below this a universe is too small for meaningful clusters
MIN_CLUSTER = 3         # smaller groups aren't clusters (their notes get placed by similarity)
SPLIT_MIN = 30          # a cluster needs this many notes before it's split into sub-clusters
MAX_DEPTH = 3           # levels: section → sub-section → sub-sub-section
SPLIT_QUALITY = 0.3     # sub-sections only if the split's modularity shows real structure (noise is ~0.1–0.2)
SAME_TOPIC = 0.5        # sibling groups whose keyword signatures are this similar are one topic: merged back
RESOLUTION = {1: 0.4, 2: 0.7, 3: 1.0}   # "zoom" per level: low = big groups, high = small groups (tuned)
MEMBER_MIN = 0.05       # any cluster getting ≥ 5% of a note's link weight is recorded: the web of weak ties
BRIDGE_MIN = 0.25       # a note with ≥ 25% in two or more clusters is a bridge between them
ASSIGN_MIN = 0.08       # unlinked notes join a cluster only if they match its signature at least this much
SIGNATURE_WORDS = 8
MATCH_MIN = 0.3         # member overlap needed to count as "the same cluster as last time"
AUTO_EVERY = 50         # consolidate automatically after this many new notes in a universe

Adj = dict[str, dict[str, float]]


# ============================================================================ Louvain
def louvain(adj: Adj, resolution: float = 1.0, seed: int = 42) -> dict[str, int]:
    """Group nodes into communities by maximising *modularity*. Returns {node: community number}.

    Modularity = (link weight inside groups) - (what you'd expect if links were random).
    Louvain repeats two steps until nothing improves:
      a. local moves: each node joins whichever neighbouring group raises modularity most
      b. aggregation: each group becomes one "super-node", then repeat on that smaller graph
    `adj` must be symmetric: adj[a][b] == adj[b][a]. Self-loops (adj[a][a]) are allowed.
    """
    rng = random.Random(seed)            # fixed seed: same input → same clusters every run
    partition = {u: u for u in adj}      # original node -> current super-node
    graph = adj
    while True:
        node2com, moved = _local_moves(graph, resolution, rng)
        if not moved:
            break
        labels = {c: i for i, c in enumerate(sorted(set(node2com.values()), key=str))}
        node2com = {u: labels[c] for u, c in node2com.items()}
        partition = {u: node2com[partition[u]] for u in partition}
        graph = _aggregate(graph, node2com)
    labels = {c: i for i, c in enumerate(sorted(set(partition.values()), key=str))}
    return {u: labels[c] for u, c in partition.items()}


def _local_moves(adj: Adj, resolution: float, rng: random.Random) -> tuple[dict, bool]:
    degree = {u: sum(w for v, w in nb.items() if v != u) + 2 * nb.get(u, 0.0) for u, nb in adj.items()}
    m2 = sum(degree.values())            # = 2 × total link weight
    node2com = {u: u for u in adj}
    if m2 == 0:
        return node2com, False
    tot = dict(degree)                   # total degree of each community
    order = sorted(adj, key=str)
    rng.shuffle(order)
    moved_any, improved = False, True
    while improved:
        improved = False
        for u in order:
            cu, ku = node2com[u], degree[u]
            links = defaultdict(float)   # weight from u into each neighbouring community
            for v, w in adj[u].items():
                if v != u:
                    links[node2com[v]] += w
            tot[cu] -= ku                # take u out of its community...
            best, best_gain = cu, links.get(cu, 0.0) - resolution * tot[cu] * ku / m2
            for c, w_in in links.items():  # ...and see where it fits best
                gain = w_in - resolution * tot[c] * ku / m2
                if gain > best_gain + 1e-12:
                    best, best_gain = c, gain
            tot[best] += ku
            if best != cu:
                node2com[u] = best
                improved = moved_any = True
    return node2com, moved_any


def _aggregate(adj: Adj, node2com: dict) -> Adj:
    new: Adj = defaultdict(lambda: defaultdict(float))
    for u, nb in adj.items():
        cu = node2com[u]
        new[cu]  # make sure every community exists, even without links
        for v, w in nb.items():
            cv = node2com[v]
            if u == v:
                new[cu][cu] += w
            elif cu == cv:
                new[cu][cu] += w / 2     # internal link, seen once from each end
            else:
                new[cu][cv] += w
    return {u: dict(nb) for u, nb in new.items()}


def modularity(adj: Adj, partition: dict[str, int], resolution: float = 1.0) -> float:
    """How much better than random a grouping is: 0 = no better, ~0.3+ = real structure, max 1."""
    degree = {u: sum(w for v, w in nb.items() if v != u) + 2 * nb.get(u, 0.0) for u, nb in adj.items()}
    m2 = sum(degree.values())
    if m2 == 0:
        return 0.0
    inside: dict[int, float] = defaultdict(float)
    tot: dict[int, float] = defaultdict(float)
    for u, nb in adj.items():
        tot[partition[u]] += degree[u]
        for v, w in nb.items():
            if partition[v] == partition[u]:
                inside[partition[u]] += w if u != v else 2 * w
    return sum(inside[c] / m2 - resolution * (tot[c] / m2) ** 2 for c in tot)


def groups(partition: dict[str, int]) -> list[set[str]]:
    out: dict[int, set[str]] = defaultdict(set)
    for u, c in partition.items():
        out[c].add(u)
    return list(out.values())


def jaccard(a: set, b: set) -> float:
    """Overlap of two sets: shared / total distinct. 1.0 = identical, 0 = nothing in common."""
    return len(a & b) / len(a | b) if a or b else 0.0


# ============================================================================ building clusters
class Clusterer:
    def __init__(self, vault):
        self.v, self.db, self.sim = vault, vault.db, vault.sim

    def run(self, universe: str) -> dict:
        t0 = time.time()
        cols = ", ".join(NODE_COLS)
        rows = {r["id"]: r for r in self.db.execute(f"SELECT {cols} FROM nodes WHERE universe = ?", (universe,))}
        old = self._load_old(universe)
        if len(rows) < MIN_NOTES:
            with self.db:
                ids = {o["id"] for o in old}                       # names come back when it grows again
                self._keep_names(universe, [o for o in old if o["name"]]
                                 + [k for k in self._kept_names(universe) if k["id"] not in ids], rows)
                self.db.execute("DELETE FROM clusters WHERE universe = ?", (universe,))
                self._mark_done(universe, len(rows))
            return {"universe": universe, "notes": len(rows), "clusters": 0,
                    "note": f"needs at least {MIN_NOTES} notes to form clusters"}

        adj: Adj = defaultdict(dict)
        for e in self.db.execute("SELECT src, dst, weight FROM edges"):
            a, b = e["src"], e["dst"]
            if a in rows and b in rows:    # both ends in this universe: crossings never shape clusters
                adj[a][b] = adj[a].get(b, 0.0) + e["weight"]
                adj[b][a] = adj[b].get(a, 0.0) + e["weight"]

        self._rows = rows
        tree = self._split(set(rows), adj, level=1)
        flat = list(_walk(tree))
        for c in flat:
            c["signature"] = self._signature(c["members"], rows)

        # Place notes that ended up outside any cluster (no links yet, or in a tiny group).
        placed_strength: dict[str, float] = {}
        unclustered = set(rows) - set().union(*(c["members"] for c in tree)) if tree else set(rows)
        for nid in sorted(unclustered):
            self._place(nid, rows[nid], tree, placed_strength)
        unclustered = set(rows) - set().union(*(c["members"] for c in tree)) if tree else set(rows)

        members = self._memberships(tree, adj, set(rows), placed_strength)
        ids = self._persist(universe, flat, members, old, rows)
        return {"universe": universe, "notes": len(rows), "clusters": len(flat),
                "top_level": len(tree), "levels": max((c["level"] for c in flat), default=0),
                "unclustered": len(unclustered), "renamed_kept": sum(1 for c in flat if c.get("name")),
                "seconds": round(time.time() - t0, 3), "ids": ids}

    # -------------------------------------------------------------- steps
    def _split(self, members: set[str], adj: Adj, level: int) -> list[dict]:
        sub = {u: {v: w for v, w in adj.get(u, {}).items() if v in members} for u in members}
        sub = {u: nb for u, nb in sub.items() if nb}
        if not sub:
            return []
        partition = louvain(sub, RESOLUTION.get(level, 1.0))
        if level > 1 and modularity(sub, partition) < SPLIT_QUALITY:
            return []                    # no real sub-structure: don't invent sub-sections from noise
        found = self._merge_same_topic([g for g in groups(partition) if len(g) >= MIN_CLUSTER])
        if level > 1 and len(found) < 2:
            return []
        out = []
        for g in sorted(found, key=lambda g: (-len(g), min(g))):
            node = {"members": set(g), "level": level, "children": []}
            if level < MAX_DEPTH and len(g) >= SPLIT_MIN:
                node["children"] = self._split(g, adj, level + 1)
            out.append(node)
        return out

    def _merge_same_topic(self, found: list[set[str]]) -> list[set[str]]:
        """Link structure alone can split one topic into fragments (sparse networks look 'clumpy'
        even at random). So groups whose keyword signatures are near-identical are joined back.
        Uses union-find: each group points to a representative; merging = re-pointing one root."""
        if len(found) < 2:
            return found
        sigs = [self._signature(g, self._rows)["vector"] for g in found]
        parent = list(range(len(found)))

        def root(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i in range(len(found)):
            for j in range(i + 1, len(found)):
                if root(i) != root(j) and self.sim.cosine(sigs[i], sigs[j]) >= SAME_TOPIC:
                    parent[root(j)] = root(i)
        merged: dict[int, set[str]] = defaultdict(set)
        for i, g in enumerate(found):
            merged[root(i)] |= g
        return list(merged.values())

    def _signature(self, members: set[str], rows) -> dict:
        """Words that are common inside the cluster and rare elsewhere (cluster-level TF-IDF)."""
        inside: dict[str, int] = defaultdict(int)
        surface: dict[str, str] = {}
        for nid in members:
            for stem_, (_, word) in self.sim._counts(rows[nid]).items():
                inside[stem_] += 1
                surface.setdefault(stem_, word)
        size = len(members)
        common = sorted(inside, key=lambda s: (-inside[s], s))[:40]
        score = {s: (inside[s] / size) * self.sim._idf(surface[s]) for s in common}
        best = [s for s in sorted(score, key=lambda s: (-score[s], s)) if score[s] > 0]
        return {"vector": {s: score[s] for s in best[:30]},
                "words": [surface[s] for s in best[:SIGNATURE_WORDS]]}

    def _place(self, nid: str, row, level_clusters: list[dict], strength: dict[str, float]) -> None:
        """Put an unlinked note into the best-matching cluster, then the best sub-cluster in it, etc."""
        if not level_clusters:
            return
        vec = self.sim.vector(row)
        best, best_s = None, ASSIGN_MIN
        for c in level_clusters:
            s = self.sim.cosine(vec, c["signature"]["vector"])
            if s > best_s:
                best, best_s = c, s
        if best is None:
            return
        best["members"].add(nid)
        strength.setdefault(nid, round(best_s, 3))
        self._place(nid, row, best["children"], strength)

    def _memberships(self, tree: list[dict], adj: Adj, scope: set[str], placed: dict) -> list[tuple]:
        """(node, cluster, strength, is_primary) for every level. Strength = share of link weight."""
        out: list[tuple] = []

        def level(siblings: list[dict], scope: set[str]) -> None:
            home = {nid: c for c in siblings for nid in c["members"]}
            for nid, c_home in home.items():
                nb = {v: w for v, w in adj.get(nid, {}).items() if v in scope}
                total = sum(nb.values())
                into: dict[int, float] = defaultdict(float)
                for v, w in nb.items():
                    if v in home:
                        into[id(home[v])] += w
                primary = round(into[id(c_home)] / total, 3) if total else placed.get(nid, 0.0)
                out.append((nid, c_home, max(primary, placed.get(nid, 0.0)), 1))
                for c in siblings:
                    if c is not c_home and total and into[id(c)] / total >= MEMBER_MIN:
                        out.append((nid, c, round(into[id(c)] / total, 3), 0))
            for c in siblings:
                if c["children"]:
                    level(c["children"], c["members"])

        level(tree, scope)
        return out

    def _load_old(self, universe: str) -> list[dict]:
        old = []
        for r in self.db.execute("SELECT id, level, name, created FROM clusters WHERE universe = ?", (universe,)):
            mem = {m[0] for m in self.db.execute(
                "SELECT node_id FROM memberships WHERE cluster_id = ? AND is_primary = 1", (r["id"],))}
            old.append({**dict(r), "members": mem})
        return old

    # Names you gave to sections that no longer exist (the universe shrank under MIN_NOTES, or a re-sort
    # found nothing similar) are parked in meta, and given back to a matching section later.
    KEEP_NAMES_MAX = 50

    def _kept_names(self, universe: str) -> list[dict]:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (f"kept_names:{universe}",)).fetchone()
        try:
            return [{**k, "members": set(k["members"]), "kept": True} for k in json.loads(row[0])] if row else []
        except (ValueError, KeyError, TypeError):
            return []

    def _keep_names(self, universe: str, named: list[dict], rows) -> None:
        live = [{"id": k["id"], "level": k["level"], "name": k["name"], "created": k["created"],
                 "members": sorted(set(k["members"]) & set(rows))} for k in named]
        live = [k for k in live if k["members"]][-self.KEEP_NAMES_MAX:]
        if not live:
            self.db.execute("DELETE FROM meta WHERE key = ?", (f"kept_names:{universe}",))
            return
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                        (f"kept_names:{universe}", json.dumps(live)))

    def _persist(self, universe: str, flat: list[dict], members: list[tuple], old: list[dict], rows) -> list[str]:
        kept = self._kept_names(universe)
        old = old + [k for k in kept if k["id"] not in {o["id"] for o in old}]
        # Match each new cluster to last run's cluster with the biggest member overlap (same level).
        pairs = sorted(((jaccard(c["members"], o["members"]), i, j)
                        for i, c in enumerate(flat) for j, o in enumerate(old) if o["level"] == c["level"]),
                       reverse=True)
        used_new, used_old = set(), set()
        for score, i, j in pairs:
            if score < MATCH_MIN:
                break
            if i in used_new or j in used_old:
                continue
            used_new.add(i)
            used_old.add(j)
            flat[i].update(id=old[j]["id"], name=old[j]["name"], created=old[j]["created"])
        parked = [o for j, o in enumerate(old) if j not in used_old and o["name"]]
        self._keep_names(universe, parked, rows)
        now = time.time()
        for c in flat:
            c.setdefault("id", uuid.uuid4().hex[:10])
            c.setdefault("name", "")
            c.setdefault("created", now)
        with self.db:
            self.db.execute("DELETE FROM clusters WHERE universe = ?", (universe,))
            for parent, c in _walk_with_parent(flat_tree_roots(flat)):
                spaces: dict[str, int] = defaultdict(int)
                for nid in c["members"]:
                    spaces[rows[nid]["space"] or "(none)"] += 1
                self.db.execute(
                    "INSERT INTO clusters(id, universe, parent, level, name, auto_name, signature, size, spaces,"
                    " created, updated, vector) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (c["id"], universe, parent["id"] if parent else None, c["level"], c["name"],
                     " · ".join(c["signature"]["words"][:3]), json.dumps(c["signature"]["words"]),
                     len(c["members"]), json.dumps(dict(sorted(spaces.items(), key=lambda kv: -kv[1]))),
                     c["created"], now,
                     json.dumps({k: round(w, 4) for k, w in c["signature"]["vector"].items()})))
            self.db.executemany(
                "INSERT OR REPLACE INTO memberships(node_id, cluster_id, strength, is_primary) VALUES (?,?,?,?)",
                [(nid, c["id"], s, p) for nid, c, s, p in members])
            self._mark_done(universe, len(rows))
        return [c["id"] for c in flat]

    def _mark_done(self, universe: str, count: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                        (f"consolidated:{universe}", json.dumps({"notes": count, "at": time.time()})))


def _walk(tree: list[dict]):
    for c in tree:
        yield c
        yield from _walk(c["children"])


def flat_tree_roots(flat: list[dict]) -> list[dict]:
    return [c for c in flat if c["level"] == 1]


def _walk_with_parent(roots: list[dict], parent: dict | None = None):
    for c in roots:
        yield parent, c
        yield from _walk_with_parent(c["children"], c)
