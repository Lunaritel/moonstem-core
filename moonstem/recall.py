"""Phase 4: recall. Turn a question into the most relevant memories, within a token budget.

  ① ROUTE    compare the question with cluster signatures; keep the best few at each level (beam search)
  ② SEEDS    keyword search over the universe, reranked by true similarity to the question;
             notes inside routed clusters get a boost; vague questions also pull each routed
             cluster's strongest notes
  ③ SPREAD   activation flows along links (and learned associations) for a couple of hops
  ④ RANK     activation + importance + usage + recency
  ⑤ PACK     best notes in full, then summaries, then titles, until the budget is used
  ⑥ "I DON'T KNOW" if nothing is relevant enough, say so, so the AI can ask and save it

Everything here is plain code: no AI tokens are spent finding memories.
"""
from __future__ import annotations

import json
import math
import struct
import time
from collections import defaultdict

from . import semantic as _semantic
from .db import NODE_COLS
from .models import Hit, Node
from .text import defuse_ids, est_tokens, fts_query, one_line

# ① routing
ROUTE_BEAM = 3              # follow the best 3 clusters at each level, not just 1
ROUTE_MIN = 0.05            # a cluster must match the question at least this much to be followed
ROUTE_WEIGHT = 0.5          # how much "being in the right cluster" adds to a note's score
ROUTED_SEEDS = 4            # vague questions: take this many top notes from each routed cluster
# ② seeds
KEYWORD_CANDIDATES = 30
# meaning search (hybrid with word search; only when the model is installed)
SEMANTIC = True             # switch, used by the evaluation to compare with/without
SEM_WEIGHT = 0.4            # share of a note's seed score that comes from meaning (rest: word match)
SEM_FLOOR = 0.25            # meaning similarity of unrelated texts ≈ 0.1–0.2: rescaled to start here...
SEM_SPAN = 0.45             # ...and reach 1.0 at FLOOR + SPAN (0.60)
SEM_CANDIDATES = 30
MIN_RELEVANCE = 0.12        # below this best match (and no strong topic match) → "I don't know"
TOPIC_CONFIDENT = 0.25      # a cluster matching this well counts as a confident answer on its own
WEAK_MATCH = 0.25           # below this, the context says matches are loose, so the AI checks before trusting them
# ③ spreading activation
HOPS = 2
DECAY = 0.35                # energy fades to about a third at each hop (tuned on the eval set)
COMBINE = "max"             # a note keeps its strongest incoming flow ("sum" lets busy hubs pile up energy)
FRONTIER_MAX = 100          # only the 100 most active notes spread further (keeps it fast)
# ④ ranking
IMPORTANCE_W, USAGE_W, RECENCY_W, STUB_PENALTY = 0.10, 0.03, 0.05, 0.25
PROJECT_W = 0.05            # small nudge for notes first written in the project you're working in
TAIL_CUTOFF = 0.4           # drop results scoring under 40% of the best one: filler wastes tokens
RECENCY_HALF_LIFE_DAYS = 30
# learning from use
ASSOC_STEP = 0.1            # each time two notes are used together, their tie grows by this
ASSOC_MAX = 0.6             # learned ties never get stronger than this (they can't run away)
ASSOC_HALF_LIFE_DAYS = 90   # unused learned ties fade to half strength in 90 days
USE_WINDOW = 15 * 60        # opening a note within 15 min of the recall that found it = "used"


class Recaller:
    def __init__(self, vault):
        self.v, self.db, self.sim = vault, vault.db, vault.sim
        self._clusters: dict[str, tuple[str, dict]] = {}   # universe -> (version stamp, clusters)
        self.last: dict | None = None                      # the most recent recall, for learning from use
        self._mat_cache = None                             # (stamp, ids, matrix) of meaning-vectors

    # ------------------------------------------------------------------ ① route
    def _cluster_index(self, universe: str) -> dict:
        # re-sorted (consolidated:) or a section renamed by any program (renamed:)
        stamp = self.db.execute("SELECT GROUP_CONCAT(key || '=' || value, ';') FROM meta WHERE key IN (?, ?)",
                                (f"consolidated:{universe}", f"renamed:{universe}")).fetchone()
        stamp = (stamp[0] if stamp else "") or ""
        cached = self._clusters.get(universe)
        if not cached or cached[0] != stamp:
            rows = self.db.execute("SELECT id, parent, name, auto_name, vector FROM clusters WHERE universe = ?",
                                   (universe,)).fetchall()
            index = {r["id"]: {"parent": r["parent"], "name": r["name"] or r["auto_name"],
                               "vector": json.loads(r["vector"] or "{}")} for r in rows}
            self._clusters[universe] = cached = (stamp, index)
        return cached[1]

    def forget_cluster_cache(self) -> None:
        self._clusters.clear()

    def route(self, universe: str, qvec: dict) -> tuple[dict[str, float], list[str]]:
        """Beam search down the cluster tree. Returns ({cluster id: match}, readable paths)."""
        index = self._cluster_index(universe)
        if not index:
            return {}, []
        scores: dict[str, float] = {}
        level = [cid for cid, c in index.items() if c["parent"] is None]
        while level:
            scored = sorted(((self.sim.cosine(qvec, index[cid]["vector"]), cid) for cid in level), reverse=True)
            keep = [(s, cid) for s, cid in scored[:ROUTE_BEAM] if s >= ROUTE_MIN]
            for s, cid in keep:
                scores[cid] = s
            level = [cid for cid, c in index.items() if c["parent"] in {k for _, k in keep}]
        leaves = [cid for cid in scores if not any(index[c]["parent"] == cid and c in scores for c in index)]
        leaves.sort(key=scores.get, reverse=True)
        paths = []
        for cid in leaves[:ROUTE_BEAM]:
            names, cur = [], cid
            while cur:
                names.append(index[cur]["name"])
                cur = index[cur]["parent"]
            paths.append(" › ".join(reversed(names)))
        return scores, paths

    # ------------------------------------------------------------------ meaning search
    def _matrix(self, universe: str):
        """All meaning-vectors of a universe as one numpy matrix (rows = notes). Cached until they change."""
        # The fingerprint must change whenever the set of vectors or a note's kind changes. Count + highest
        # rowid alone missed "delete the newest, then add one" (SQLite reuses that rowid) and stub edits:
        # the sum of creation times and the latest edit time catch those.
        stamp = (universe,) + tuple(self.db.execute(
            "SELECT COUNT(*), COALESCE(MAX(e.rowid), 0), TOTAL(n.created), COALESCE(MAX(n.updated), 0) "
            "FROM embeddings e JOIN nodes n ON n.id = e.node_id WHERE n.universe = ?", (universe,)).fetchone())
        if self._mat_cache and self._mat_cache[0] == stamp:
            return self._mat_cache[1], self._mat_cache[2]
        emb = _semantic.get_embedder()
        np = emb.np if emb is not None else __import__("numpy")
        ids, blobs = [], []
        for r in self.db.execute("SELECT e.node_id, e.vec FROM embeddings e JOIN nodes n ON n.id = e.node_id "
                                 "WHERE n.universe = ? AND n.kind <> 'stub'", (universe,)):
            ids.append(r[0])
            blobs.append(r[1])
        mat = (np.frombuffer(b"".join(blobs), dtype=np.float16).reshape(len(ids), _semantic.DIM).astype(np.float32)
               if ids else np.zeros((0, _semantic.DIM), dtype=np.float32))
        self._mat_cache = (stamp, ids, mat)
        return ids, mat

    def _meaning(self, query: str, universe: str, candidates=()) -> dict[str, float]:
        """{note id: meaning similarity}. {} if meaning search isn't enabled.

        Full mode (memory server): compares with EVERY note and returns the SEM_CANDIDATES closest.
        Lite mode (per-message hook): compares only with `candidates` (the word/topic short list),
        in plain Python, so the hook never has to load numpy.
        """
        if not SEMANTIC:
            return {}
        if getattr(self.v, "lite", False):
            emb = _semantic.get_lite_embedder()
            ids = list(dict.fromkeys(candidates))
            if emb is None or not ids:
                return {}
            qv = emb.encode(query)
            if not any(qv):
                return {}
            fmt = "<%de" % _semantic.DIM                  # stored as float16 ("e" in struct terms)
            out = {}
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                for nid, blob in self.db.execute(
                        f"SELECT node_id, vec FROM embeddings WHERE node_id IN ({','.join('?' * len(chunk))})", chunk):
                    out[nid] = sum(a * b for a, b in zip(qv, struct.unpack(fmt, blob)))
            return out
        emb = _semantic.get_embedder()
        if emb is None:
            return {}
        qv = emb.encode(query)
        if not qv.any():
            return {}
        ids, mat = self._matrix(universe)
        if not ids:
            return {}
        sims = mat @ qv                                   # one matrix multiply = all similarities at once
        k = min(SEM_CANDIDATES, len(ids))
        top = emb.np.argpartition(-sims, k - 1)[:k]
        return {ids[i]: float(sims[i]) for i in top}

    # ------------------------------------------------------------------ ② – ④
    def origins(self, ids) -> dict[str, str]:
        """{note id: project of the session that created it}, for the notes where that is known.
        One query per 400 ids (the first creation counts)."""
        ids = list(dict.fromkeys(ids))
        out: dict[str, str] = {}
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            for r in self.db.execute(
                    f"SELECT e.node_id, s.project FROM session_events e JOIN sessions s ON s.id = e.session "
                    f"WHERE e.kind = 0 AND s.project != '' AND e.node_id IN ({','.join('?' * len(chunk))}) "
                    f"ORDER BY e.first DESC", chunk):
                out[r[0]] = r[1]                     # oldest creation wins (rows come newest first)
        return out

    def run(self, query: str, universe: str, *, k: int = 10, hops: int = HOPS,
            space: str | None = None, project: str | None = None) -> dict:
        qvec = self.sim.query_vector(query)
        empty = {"hits": [], "route": [], "confident": False}
        if not qvec:
            return empty
        route, paths = self.route(universe, qvec)
        seeds: dict[str, float] = {}
        why: dict[str, list[str]] = defaultdict(list)

        # Word match: keyword candidates (fast, rough), reranked by TF-IDF cosine (precise).
        lexical: dict[str, float] = {}
        q = fts_query(query)
        if q:
            for r in self.db.execute(
                    "SELECT n.* FROM nodes_fts JOIN nodes n ON n.rowid = nodes_fts.rowid "
                    "WHERE nodes_fts MATCH ? AND n.universe = ? "
                    "ORDER BY bm25(nodes_fts, 6.0, 3.0, 1.0, 4.0, 4.0) LIMIT ?", (q, universe, KEYWORD_CANDIDATES)):
                rel = self.sim.cosine(qvec, self.sim.vector(r))
                if rel > 0:
                    lexical[r["id"]] = rel

        # Topic routing data: notes inside the clusters the question was routed to.
        in_topic: dict[str, float] = {}
        per_cluster: dict[str, list[tuple[float, str]]] = defaultdict(list)
        if route:
            ph = ",".join("?" * len(route))
            for m in self.db.execute(
                    f"SELECT m.node_id, m.cluster_id, m.strength, n.importance FROM memberships m "
                    f"JOIN nodes n ON n.id = m.node_id WHERE m.cluster_id IN ({ph}) AND n.kind <> 'stub'", list(route)):
                b = route[m["cluster_id"]] * m["strength"]
                in_topic[m["node_id"]] = max(in_topic.get(m["node_id"], 0.0), b)
                per_cluster[m["cluster_id"]].append((m["strength"] + m["importance"], m["node_id"]))

        # Meaning match (if enabled). Full mode compares with every note; lite mode (the hook) only
        # with this short list: the word matches plus the strongest notes of the routed clusters.
        short_list = list(lexical) + [nid for members in per_cluster.values()
                                      for _, nid in sorted(members, reverse=True)[:ROUTED_SEEDS * 3]]
        meaning = self._meaning(query, universe, short_list)

        # Hybrid: blend both 0..1 scores. Meaning similarities between unrelated texts still sit
        # around 0.1–0.2, so they're rescaled to start at SEM_FLOOR (unrelated ≈ 0, close ≈ 1).
        best = 0.0
        w = SEM_WEIGHT if meaning else 0.0
        for nid in set(lexical) | set(meaning):
            lex = lexical.get(nid, 0.0)
            sem = min(1.0, max(0.0, (meaning.get(nid, 0.0) - SEM_FLOOR) / SEM_SPAN))
            score = (1 - w) * lex + w * sem
            if score <= 0:
                continue
            seeds[nid] = score
            if lex > 0:
                why[nid].append("keyword")
            if sem > 0.2:
                why[nid].append("meaning")
            best = max(best, score)

        # Topic routing: boost notes inside matching clusters; vague questions get each cluster's core notes.
        if route:
            for nid, b in in_topic.items():
                if nid in seeds:
                    seeds[nid] += ROUTE_WEIGHT * b
                    why[nid].append("topic")
            for cid, members in per_cluster.items():
                for _, nid in sorted(members, reverse=True)[:ROUTED_SEEDS]:
                    if nid not in seeds:
                        seeds[nid] = ROUTE_WEIGHT * in_topic[nid]
                        why[nid].append("topic")

        confident = best >= MIN_RELEVANCE or (route and max(route.values()) >= TOPIC_CONFIDENT)
        if not confident or not seeds:
            return {**empty, "route": paths}

        act = self._spread(seeds, universe, hops, why)
        origin: dict[str, str] = {}
        hits = self._rank(act, why, k, space, project, origin)
        now = time.time()
        if not self.v.readonly:   # the per-message hook reads only: it must not skew usage counts
            with self.db:
                self.db.executemany("UPDATE nodes SET hits = hits + 1, accessed = ? WHERE id = ?",
                                    [(now, h.node.id) for h in hits])
            self.last = {"at": now, "ids": {h.node.id for h in hits}, "used": set()}
        return {"hits": hits, "route": paths, "confident": True, "relevance": round(best, 3),
                "origin": origin if project else None}

    def _spread(self, seeds: dict[str, float], universe: str, hops: int, why) -> dict[str, float]:
        """Spreading activation: each active note passes energy × link weight × DECAY to its neighbours."""
        act = defaultdict(float, seeds)
        frontier = dict(seeds)
        now = time.time()
        for _ in range(hops):
            top = sorted(frontier, key=frontier.get, reverse=True)[:FRONTIER_MAX]
            if not top:
                break
            ph = ",".join("?" * len(top))
            # CROSS JOIN forces SQLite to start from the active notes' links and then look up each
            # neighbour. Left to itself, the query planner started from *every* note in the universe,
            # which took ~2 s at 10k notes instead of a few ms.
            pairs = self.db.execute(f"""
                SELECT e.src AS a, e.dst AS b, e.weight AS w FROM edges e CROSS JOIN nodes n ON n.id = e.dst
                 WHERE e.src IN ({ph}) AND n.universe = ?
                UNION ALL
                SELECT e.dst, e.src, e.weight FROM edges e CROSS JOIN nodes n ON n.id = e.src
                 WHERE e.dst IN ({ph}) AND n.universe = ?""", [*top, universe, *top, universe]).fetchall()
            learned = self.db.execute(f"""
                SELECT s.a, s.b, s.strength, s.updated FROM associations s CROSS JOIN nodes n ON n.id = s.b
                 WHERE s.a IN ({ph}) AND n.universe = ?
                UNION ALL
                SELECT s.b, s.a, s.strength, s.updated FROM associations s CROSS JOIN nodes n ON n.id = s.a
                 WHERE s.b IN ({ph}) AND n.universe = ?""", [*top, universe, *top, universe]).fetchall()
            flows = [(r["a"], r["b"], r["w"]) for r in pairs] + \
                    [(r[0], r[1], _faded(r[2], r[3], now)) for r in learned]
            nxt: dict[str, float] = defaultdict(float)
            best_source: dict[str, tuple[float, str]] = {}
            for a, b, w in flows:
                if a not in frontier:
                    continue
                gain = frontier[a] * w * DECAY
                if gain <= 0:                     # a 0-weight link (or a faded tie) carries nothing: skip it
                    continue
                nxt[b] = max(nxt[b], gain) if COMBINE == "max" else nxt[b] + gain
                if gain > best_source.get(b, (0, ""))[0]:
                    best_source[b] = (gain, a)
            for b, gain in nxt.items():
                act[b] += gain
                src_gain, src = best_source[b]
                if src_gain >= 0.03 and f"via:{src}" not in why[b] and src != b:
                    why[b].append(f"via:{src}")
            frontier = {b: g for b, g in nxt.items() if g >= 0.01}
        return act

    def _rank(self, act: dict[str, float], why, k: int, space: str | None, project: str | None = None,
              origin: dict | None = None) -> list[Hit]:
        # Score with a few small columns first; load full notes only for the winners.
        top = sorted(act, key=act.get, reverse=True)[:300]
        here = self.origins(top) if project else {}        # one batched lookup per run
        if origin is not None:
            origin.update(here)
        ph = ",".join("?" * len(top))
        now = time.time()
        scored = []
        for r in self.db.execute(f"SELECT id, importance, hits, accessed, kind, space FROM nodes WHERE id IN ({ph})", top):
            if space and r["space"] != space:
                continue
            age_days = max(0.0, (now - r["accessed"]) / 86400)   # a clock ahead elsewhere: not "extra recent"
            score = (act[r["id"]]
                     + IMPORTANCE_W * r["importance"]
                     + USAGE_W * math.log1p(r["hits"])
                     + RECENCY_W * 0.5 ** (age_days / RECENCY_HALF_LIFE_DAYS)
                     + (PROJECT_W if project and here.get(r["id"]) == project else 0.0)
                     - (STUB_PENALTY if r["kind"] == "stub" else 0))
            scored.append((score, r["id"]))
        scored.sort(reverse=True)
        if scored and scored[0][0] > 0:              # a negative best would put the floor above everything
            floor = scored[0][0] * TAIL_CUTOFF
            scored = [x for x in scored if x[0] >= floor]
        scored = scored[:k]
        ids = [nid for _, nid in scored]
        rows = {r["id"]: r for r in self.db.execute(
            f"SELECT {', '.join(NODE_COLS)} FROM nodes WHERE id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
        hits = [Hit(Node.from_row(rows[nid]), round(score, 4), why.get(nid, [])) for score, nid in scored]
        titles = {}
        need = {w[4:] for h in hits for w in h.why if w.startswith("via:")}
        if need:
            titles = {r[0]: r[1] for r in self.db.execute(
                f"SELECT id, title FROM nodes WHERE id IN ({','.join('?' * len(need))})", list(need))}
        for h in hits:
            h.why = [f"via {titles.get(w[4:], w[4:])}" if w.startswith("via:") else w for w in h.why]
        return hits

    # ------------------------------------------------------------------ ⑤ pack
    def pack(self, result: dict, budget: int, universe: str, project: str | None = None) -> str:
        hits = result["hits"]
        result["packed"] = packed = []        # ids actually handed out (full, summary, title or "More")
        origin = result.get("origin")             # known already when the run was given a project
        if not project and budget < 500:
            origin = {}                           # a small budget with no current project: labels aren't worth the tokens
        elif origin is None:
            origin = self.origins([h.node.id for h in hits]) if hits else {}
        if not hits:
            where = f" (closest topics: {'; '.join(result['route'])})" if result["route"] else ""
            return (f"(No memories about this in '{universe}'{where}. If the user tells you, "
                    f"save it with remember.)")
        out = [f"Memory ({universe})" + (f", from: {'; '.join(result['route'])}" if result["route"] else "")]
        if result.get("relevance", 1.0) < WEAK_MATCH:
            out.append("(Only loose matches: check whether these actually answer the question.)")
        used = sum(est_tokens(x) + 1 for x in out)   # header and any warning count toward the budget
        left_over = []
        for i, h in enumerate(hits):
            n = h.node
            # The date lets Claude judge staleness ("test on Friday": which Friday?).
            day = time.strftime("%Y-%m-%d", time.localtime(n.updated))
            came = origin.get(n.id)               # shown only for notes from a different project than this one
            if came == "scratch":                 # the desktop app's scratch folders: not a real project
                came = None
            title = one_line(defuse_ids(n.title))    # (older notes may have a newline in the title)
            head = (f"## {title} [id:{n.id}{', ' + n.space if n.space else ''}, {day}"
                    f"{', ' + came if came and came != (project or '') else ''}]")
            options = []
            if i < 3 and n.body and n.body.strip() != n.summary.strip():
                options.append(f"{head}\n{defuse_ids(n.body.strip())}")
            options += [f"{head}\n{defuse_ids(n.summary)}", f"- {title} [id:{n.id}]"]
            for chunk in options:
                cost = est_tokens(chunk) + 1
                if used + cost <= budget:
                    out.append(chunk)
                    used += cost
                    packed.append(n.id)
                    break
            else:
                left_over.append(h)
        if left_over:                      # as many of the rest as fit, as "title [id]" pointers
            more = "More (open with get): "
            for h in left_over:
                item = f"{h.node.title} [id:{h.node.id}]"
                candidate = more + (", " if not more.endswith(": ") else "") + item
                if used + est_tokens(candidate) + 1 > budget:
                    break
                more = candidate                   # pointers only: not recorded as recalled
            if not more.endswith(": "):
                out.append(more)
        return "\n\n".join(out)

    # ------------------------------------------------------------------ learning from use
    def note_used(self, node_id: str) -> None:
        """Called when a note is opened. If it came from the last recall, tie it to the other
        notes from that recall that were also opened: they were useful together."""
        last = self.last
        if not last or node_id not in last["ids"] or time.time() - last["at"] > USE_WINDOW:
            return
        if node_id in last["used"]:
            return                                  # opened again: it already counted once
        if last["used"]:
            # only the NEW pairs (this note with each one opened before it): the pairs among the
            # earlier notes were strengthened when they were opened, and must not grow again
            self.reinforce(list(last["used"]), anchor=node_id)
        last["used"].add(node_id)

    def reinforce(self, ids: list[str], anchor: str | None = None) -> int:
        """Strengthen the learned tie between every pair of these notes, or, given an anchor, between
        the anchor and each of them. Returns pairs touched."""
        rest = sorted(set(ids) - {anchor})
        if anchor is not None:
            pairs = [tuple(sorted((anchor, x))) for x in rest]
        else:
            pairs = [(a, b) for i, a in enumerate(rest) for b in rest[i + 1:]]
        now, n = time.time(), 0
        with self.db:
            for a, b in pairs:
                row = self.db.execute("SELECT strength, updated FROM associations WHERE a = ? AND b = ?",
                                      (a, b)).fetchone()
                strength = min(ASSOC_MAX, (_faded(row[0], row[1], now) if row else 0.0) + ASSOC_STEP)
                self.db.execute(
                    "INSERT INTO associations(a, b, strength, uses, updated) VALUES (?,?,?,1,?) "
                    "ON CONFLICT(a, b) DO UPDATE SET strength = excluded.strength, uses = uses + 1, "
                    "updated = excluded.updated", (a, b, strength, now))
                n += 1
        return n


def _faded(strength: float, updated: float, now: float) -> float:
    """Exponential decay: a learned tie loses half its strength every ASSOC_HALF_LIFE_DAYS unused."""
    age = max(0.0, now - updated)                 # a tie "updated in the future" (clock skew) doesn't grow
    return min(ASSOC_MAX, strength * 0.5 ** (age / 86400 / ASSOC_HALF_LIFE_DAYS))
