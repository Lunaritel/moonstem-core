"""Tune and validate recall settings:  python -m tests.tune

Compares word-only search (the old way) against hybrid word + meaning search, with and without
Claude-written keywords, across settings. Picks the best on TUNING questions, then reports it on
HELD-OUT questions that played no part in choosing (to catch overfitting).

Question sets
  hand-written   tests/eval_data.py QUESTIONS (30) / UNKNOWN (18)          → tuning
  reworded       tests/eval_generated.py PARAPHRASE (55, written by a fresh Claude that only saw
                 the notes): even rows → tuning, odd rows → held-out
  held-out       HELDOUT_QUESTIONS (18) / HELDOUT_UNKNOWN (10)              → held-out
"""
import itertools
import os
import sys
import tempfile
from pathlib import Path

import moonstem.recall as R
from moonstem import Vault, semantic
from tests.eval_data import HELDOUT_QUESTIONS, HELDOUT_UNKNOWN, QUESTIONS, REAL, UNKNOWN, VARN
from tests.eval_generated import KEYWORDS, PARAPHRASE

WEIGHTS = (0.0, 0.3, 0.5, 0.7)
FLOORS = (0.15, 0.25, 0.35)
HOOK_THRESHOLDS = (0.08, 0.10, 0.12, 0.15, 0.18, 0.20, 0.25)

TUNE_Q = QUESTIONS + PARAPHRASE[0::2]
TUNE_U = UNKNOWN
HOLD_Q = HELDOUT_QUESTIONS + PARAPHRASE[1::2]
HOLD_U = HELDOUT_UNKNOWN


def build(path: Path, keywords: bool) -> None:
    with Vault(path) as v:
        v.create_universe("varn")
        for title, body, space in REAL:
            v.remember(title, body, space=space, keywords=KEYWORDS.get(title, []) if keywords else [])
        for title, body in VARN:
            v.remember(title, body, universe="varn", keywords=KEYWORDS.get(title, []) if keywords else [])
        v.consolidate()
        v.refresh_embeddings()


def universe_of(q: str, u: str) -> tuple[str, str]:
    """Hand-written varn questions don't say 'Varn'; the hook would get them as 'in Varn, ...'."""
    if u == "varn":
        return q.replace("in Varn, ", "").replace("In Varn, ", ""), "varn"
    return q, "real"


def evaluate(v: Vault, questions, unknowns) -> dict:
    ranks, hook_ok, unk_rel = [], [], []
    for q, want, u in questions:
        q, u = universe_of(q, u)
        res = v.recaller.run(q, u, k=10)
        titles = [h.node.title for h in res["hits"]]
        ranks.append(titles.index(want) + 1 if want in titles else None)
        block = v.recaller.pack(res, 300, u) if res["hits"] else ""
        hook_ok.append((res.get("relevance", 0.0) if res["hits"] else 0.0, f"## {want} [" in block))
    for q, u in unknowns:
        q, u = universe_of(q, u)
        res = v.recaller.run(q, u, k=10)
        unk_rel.append(res.get("relevance", 0.0) if res["hits"] else 0.0)
    n = len(questions)
    out = {"r@1": sum(r == 1 for r in ranks) / n, "r@5": sum(1 for r in ranks if r and r <= 5) / n,
           "mrr": sum(1 / r for r in ranks if r) / n, "rejected": sum(r == 0 for r in unk_rel) / len(unk_rel)}
    best = None
    for t in HOOK_THRESHOLDS:              # hook trade-off: answered vs noise, at each cut-off
        answered = sum(ok and rel >= t for rel, ok in hook_ok) / n
        noise = sum(rel >= t for rel in unk_rel) / len(unk_rel)
        j = answered - noise
        if best is None or j > best[0] + 1e-9:
            best = (j, t, answered, noise)
    out.update(hook_j=best[0], hook_t=best[1], hook_answered=best[2], hook_noise=best[3])
    return out


def at_threshold(v: Vault, questions, unknowns, t: float) -> tuple[float, float]:
    ok = noise = 0
    for q, want, u in questions:
        q, u = universe_of(q, u)
        res = v.recaller.run(q, u, k=10)
        if res["hits"] and res.get("relevance", 0) >= t and f"## {want} [" in v.recaller.pack(res, 300, u):
            ok += 1
    for q, u in unknowns:
        q, u = universe_of(q, u)
        res = v.recaller.run(q, u, k=10)
        noise += bool(res["hits"] and res.get("relevance", 0) >= t)
    return ok / len(questions), noise / len(unknowns)


def fmt(name, r):
    return (f"{name:34} top1 {r['r@1']:.0%}  top5 {r['r@5']:.0%}  MRR {r['mrr']:.2f}  "
            f"rejects-unknown {r['rejected']:.0%}  | hook@{r['hook_t']:.2f}: answered {r['hook_answered']:.0%}, "
            f"noise {r['hook_noise']:.0%}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if not semantic.installed():
        print("meaning model not installed: run `python -m moonstem semantic enable` first")
        return 1
    with tempfile.TemporaryDirectory() as d:
        paths = {}
        for kw in (False, True):
            paths[kw] = Path(d) / f"tune_kw{int(kw)}.db"
            build(paths[kw], kw)
        results = []
        for kw, w, floor in itertools.product((False, True), WEIGHTS, FLOORS):
            if w == 0 and floor != FLOORS[0]:
                continue                              # floor is irrelevant without meaning search
            R.SEM_WEIGHT, R.SEM_FLOOR = w, floor
            with Vault(paths[kw], readonly=True) as v:
                r = evaluate(v, TUNE_Q, TUNE_U)
            name = f"{'keywords' if kw else 'no-keywords'} meaning={w} floor={floor}"
            results.append((r["mrr"] + r["hook_j"] + r["rejected"] * 0.5, name, kw, w, floor, r))
        results.sort(key=lambda x: -x[0])
        print("TUNING SET (hand-written + half the reworded questions):")
        base = [x for x in results if not x[2] and x[3] == 0][0]
        print("  baseline  " + fmt(base[1], base[5]))
        for x in results[:6]:
            print("            " + fmt(x[1], x[5]))
        _, name, kw, w, floor, r = results[0]
        print(f"\nCHOSEN: {name}, hook cut-off {r['hook_t']}")
        print("HELD-OUT SET (never used for choosing):")
        for label, (kw_, w_, f_, t_) in (("baseline (word-only, old)", (False, 0.0, FLOORS[0], R_HOOK_DEFAULT)),
                                         (f"chosen: {name}", (kw, w, floor, r["hook_t"]))):
            R.SEM_WEIGHT, R.SEM_FLOOR = w_, f_
            with Vault(paths[kw_], readonly=True) as v:
                h = evaluate(v, HOLD_Q, HOLD_U)
                ans, noise = at_threshold(v, HOLD_Q, HOLD_U, t_)
            print(f"  {label:44} top1 {h['r@1']:.0%}  top5 {h['r@5']:.0%}  MRR {h['mrr']:.2f}  "
                  f"rejects-unknown {h['rejected']:.0%}  | hook@{t_:.2f}: answered {ans:.0%}, noise {noise:.0%}")
    return 0


R_HOOK_DEFAULT = 0.12

if __name__ == "__main__":
    raise SystemExit(main())
