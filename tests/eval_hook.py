"""Auto-recall hook evaluation:  python -m tests.eval_hook

For memories of different sizes (1, 5, 15, all notes), sends every test question through the
hook's decision and scores it:
  answered  question's answer is in memory → the hook attached a block containing that note (good)
  missed    answer is in memory → the hook stayed silent, or attached without the right note (bad)
  noise     question unrelated to memory → the hook attached something anyway (wasted tokens)
  tokens    average tokens attached per noisy message
Sweeps the hook's threshold and prints the trade-off for each value.
"""
import os
import random
import sys
import tempfile
from pathlib import Path

import moonstem.hook as hook
from moonstem import Vault
from moonstem.text import est_tokens
from tests.eval_data import HELDOUT_QUESTIONS, HELDOUT_UNKNOWN, QUESTIONS, REAL, UNKNOWN, VARN

SIZES = (1, 5, 15, len(REAL))
THRESHOLDS = (0.08, 0.10, 0.12, 0.15, 0.18, 0.20, 0.25)


def build_memories(root: Path) -> dict[int, tuple[Path, set[str]]]:
    """One throwaway database per size. Small ones get a random subset of the notes."""
    rnd = random.Random(11)
    out = {}
    for size in SIZES:
        notes = REAL if size >= len(REAL) else rnd.sample(REAL, size)
        path = root / f"hook_eval_{size}.db"
        with Vault(path) as v:
            v.create_universe("varn")
            for title, body, space in notes:
                v.remember(title, body, space=space)
            for title, body in VARN:
                v.remember(title, body, universe="varn")
            v.consolidate()
        out[size] = (path, {t for t, _, _ in notes} | {t for t, _ in VARN})
    return out


def collect(memories, questions=QUESTIONS, unknowns=UNKNOWN) -> tuple[list, list]:
    """Run every question through the hook ONCE (recall updates usage counts, so repeating it would
    change the memory under test). Returns (answerable, unknown) lists of (relevance, ok, tokens)."""
    answerable, unknown = [], []
    for size, (path, titles) in memories.items():
        for q, want, universe in questions:
            if want not in titles:
                continue                                   # answer not in this memory: not scored
            prompt = q if universe == "real" or "varn" in q.lower() else f"in Varn, {q}"
            block, rel = hook.candidate(prompt, path)
            answerable.append((rel, bool(block and f"## {want} [" in block), est_tokens(block or ""), q, size))
        for q, universe in unknowns:
            prompt = q if universe == "real" or "varn" in q.lower() else f"in Varn, {q}"
            block, rel = hook.candidate(prompt, path)
            unknown.append((rel, bool(block), est_tokens(block or ""), q, size))
    return answerable, unknown


def score(answerable, unknown, threshold: float) -> dict:
    answered = sum(1 for rel, ok, *_ in answerable if ok and rel >= threshold)
    noisy = [(rel, tok) for rel, has, tok, *_ in unknown if has and rel >= threshold]
    return {"threshold": threshold, "answered": answered / len(answerable), "missed": len(answerable) - answered,
            "noise": len(noisy) / len(unknown), "noise_n": len(noisy),
            "noise_tokens": sum(t for _, t in noisy) / max(len(noisy), 1)}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory() as d:
        memories = build_memories(Path(d))
        answerable, unknown = collect(memories)
        if "-v" in sys.argv:
            for rel, ok, _, q, size in sorted(answerable)[:8]:
                print(f"  low answerable  {rel:.3f} {'ok ' if ok else 'BAD'} [{size:>2} notes] {q}")
            for rel, has, _, q, size in sorted(unknown, reverse=True)[:8]:
                print(f"  high unknown    {rel:.3f} [{size:>2} notes] {q}")
        print("tuning set:")
        for t in THRESHOLDS:
            r = score(answerable, unknown, t)
            print(f"threshold {t:.2f}: answered {r['answered']:.0%} (missed {r['missed']}) | "
                  f"noise {r['noise']:.0%} ({r['noise_n']} msgs, ~{r['noise_tokens']:.0f} tokens each)")
        print(f"held-out set (never used for tuning), at the chosen threshold {hook.HOOK_MIN}:")
        answerable, unknown = collect(memories, HELDOUT_QUESTIONS, HELDOUT_UNKNOWN)
        for t in sorted({hook.HOOK_MIN, 0.15, 0.18}):
            r = score(answerable, unknown, t)
            print(f"  threshold {t:.2f}: answered {r['answered']:.0%} (missed {r['missed']}) | "
                  f"noise {r['noise']:.0%} ({r['noise_n']} msgs, ~{r['noise_tokens']:.0f} tokens each)")
        for rel, ok, _, q, size in answerable:
            if not ok or rel < hook.HOOK_MIN:
                print(f"  held-out miss: [{size} notes] {q!r} (relevance {rel:.3f})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
