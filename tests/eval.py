"""Recall quality report:  python -m tests.eval

Compares plain keyword search (Phase 1) with the full Phase 4 pipeline on tests/eval_data.py.
  Recall@k  share of questions whose right note is in the top k
  MRR       mean reciprocal rank: 1 if the right note is first, 1/2 if second, 1/3 if third... averaged
"""
import os
import sys
import tempfile

from moonstem import Vault
from tests.eval_data import QUESTIONS, UNKNOWN, build


def rank_of(titles: list[str], want: str) -> int | None:
    return titles.index(want) + 1 if want in titles else None


def evaluate(v: Vault, method: str, k: int = 5) -> dict:
    ranks, misses = [], []
    for q, want, universe in QUESTIONS:
        if method == "keyword":
            titles = [h.node.title for h in v.search(q, universe=universe, limit=10)]
        else:
            titles = [h.node.title for h in v.recall(q, universe=universe, k=10)]
        r = rank_of(titles, want)
        ranks.append(r)
        if r is None or r > k:
            misses.append((q, want, titles[:3]))
    n = len(QUESTIONS)
    return {
        "recall@1": sum(1 for r in ranks if r == 1) / n,
        f"recall@{k}": sum(1 for r in ranks if r and r <= k) / n,
        "mrr": sum(1 / r for r in ranks if r) / n,
        "misses": misses,
    }


def unknown_rejected(v: Vault) -> float:
    return sum(1 for q, u in UNKNOWN if not v.recall(q, universe=u)) / len(UNKNOWN)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory() as d, Vault(os.path.join(d, "eval.db")) as v:
        build(v)
        for method in ("keyword", "pipeline"):
            r = evaluate(v, method)
            print(f"{method:9} recall@1 {r['recall@1']:.0%}  recall@5 {r['recall@5']:.0%}  MRR {r['mrr']:.2f}")
            for q, want, got in r["misses"]:
                print(f"           miss: {q!r} wanted {want!r}, got {got}")
        print(f"unknown questions correctly answered 'I don't know': {unknown_rejected(v):.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
