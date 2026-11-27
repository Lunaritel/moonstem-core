"""Fuzz test: random sequences of operations, checking invariants after every step.
   python -m tests.fuzz [steps] [seed]

After each operation:
  * integrity: SQLite + full-text index consistent, no links to missing notes, no orphan memberships
  * undo: applying undo() must restore the database to exactly the state before the operation
"""
import os
import random
import sqlite3
import sys
import tempfile

from moonstem import MoonstemError, Vault, semantic
from moonstem.db import NODE_COLS
import moonstem.clusters as C

WORDS = ("cell energy atp gym lift squat dune spice paul guitar chord essay history war treaty math "
         "quadratic varn king storm glass mage capital volcano sleep coffee bakery laptop").split()


def snapshot(v: Vault):
    q = lambda sql: sorted(tuple(r) for r in v.db.execute(sql))
    return (q("SELECT id, universe, space, kind, title, summary, body, tags, importance, version FROM nodes"),
            q("SELECT src, dst, rel, weight, note, origin FROM edges"))


def integrity(v: Vault) -> list[str]:
    problems = []
    if v.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        problems.append("sqlite integrity_check failed")
    try:
        v.db.execute("INSERT INTO nodes_fts(nodes_fts, rank) VALUES('integrity-check', 1)")
    except sqlite3.DatabaseError as e:
        problems.append(f"full-text index out of sync: {e}")
    bad = v.db.execute("PRAGMA foreign_key_check").fetchall()
    if bad:
        problems.append(f"foreign key violations: {bad[:3]}")
    n = v.db.execute("SELECT COUNT(*) FROM edges WHERE src NOT IN (SELECT id FROM nodes) OR dst NOT IN (SELECT id FROM nodes)").fetchone()[0]
    if n:
        problems.append(f"{n} dangling links")
    fts_rows = v.db.execute("SELECT COUNT(*) FROM nodes_fts").fetchone()[0]
    nodes = v.db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
    if fts_rows != nodes:
        problems.append(f"fts rows {fts_rows} != nodes {nodes}")
    if semantic.installed():                         # every note's meaning-vector matches its current text
        import hashlib
        from moonstem.vault import _semantic_text
        have = dict(v.db.execute("SELECT node_id, text_hash FROM embeddings"))
        for r in v.db.execute(f"SELECT {', '.join(NODE_COLS)} FROM nodes"):
            if have.get(r["id"]) != hashlib.sha1(_semantic_text(r).encode()).hexdigest()[:16]:
                problems.append(f"stale or missing meaning-vector for '{r['title']}'")
                break
    for r in v.db.execute("SELECT title FROM nodes ORDER BY RANDOM() LIMIT 3"):   # each note findable by its title
        w = [t for t in r[0].lower().split() if t.isalpha() and len(t) > 2]
        if w and not v.db.execute("SELECT 1 FROM nodes_fts WHERE nodes_fts MATCH ?", (f'"{w[0]}"',)).fetchone():
            problems.append(f"note '{r[0]}' not findable by its own title")
    return problems


def text(rnd, n):
    return " ".join(rnd.choice(WORDS) for _ in range(n))


def random_op(v: Vault, rnd: random.Random):
    ids = [r[0] for r in v.db.execute("SELECT id FROM nodes")]
    op = rnd.choice(["remember"] * 5 + ["update"] * 3 + ["link", "unlink", "merge", "forget", "wikilink"])
    universe = rnd.choice(["real", "real", "varn"])
    space = rnd.choice([None, "school", "habits"]) if universe == "real" else None
    if op == "remember" or not ids:
        title = rnd.choice([text(rnd, 2), rnd.choice(WORDS).title()])        # sometimes repeated titles
        return "remember", lambda: v.remember(title, text(rnd, rnd.randint(0, 12)), universe=universe, space=space,
                                              tags=[rnd.choice(WORDS)] if rnd.random() < .3 else [])
    if op == "wikilink":
        target = rnd.choice(WORDS).title()
        return "remember+[[link]]", lambda: v.remember(text(rnd, 2), f"about [[{target}]] {text(rnd, 4)}",
                                                       universe=universe, space=space)
    a = rnd.choice(ids)
    if op == "update":
        field = rnd.choice(["body", "title", "tags", "importance", "summary"])
        val = {"body": text(rnd, 8) + (f" [[{rnd.choice(WORDS).title()}]]" if rnd.random() < .3 else ""),
               "title": text(rnd, 2), "tags": [rnd.choice(WORDS)], "importance": rnd.random(),
               "summary": text(rnd, 4)}[field]
        return f"update {field}", lambda: v.update(a, **{field: val})
    if op == "forget":
        return "forget", lambda: v.forget(a)
    b = rnd.choice(ids)
    if op == "link":
        return "link", lambda: v.link(a, b, rnd.choice(["related", "part_of"]), rnd.random(), cross_universe=rnd.random() < .3)
    if op == "unlink":
        e = v.db.execute("SELECT src, dst, rel FROM edges ORDER BY RANDOM() LIMIT 1").fetchone()
        return "unlink", (lambda: v.unlink(*e)) if e else (lambda: None)
    return "merge", lambda: v.merge(a, b)


def main(steps=1500, seed=1) -> int:
    C.MIN_NOTES, C.AUTO_EVERY = 12, 15            # make consolidation happen often during the fuzz
    rnd = random.Random(seed)
    failures = 0
    with tempfile.TemporaryDirectory() as d, Vault(os.path.join(d, "fuzz.db")) as v:
        v.create_universe("varn")
        for step in range(steps):
            name, fn = random_op(v, rnd)
            before = snapshot(v)
            hist_before = v.db.execute("SELECT COUNT(*) FROM history").fetchone()[0]
            try:
                fn()
            except MoonstemError:
                if snapshot(v) != before:
                    print(f"[{step}] {name}: raised an error but changed the database")
                    failures += 1
                continue
            for p in integrity(v):
                print(f"[{step}] {name}: {p}")
                failures += 1
            changed = snapshot(v) != before
            if changed and rnd.random() < 0.5:     # undo half of the changes and check exact restoration
                v.undo()
                after = snapshot(v)
                if after != before:
                    print(f"[{step}] undo of '{name}' did not restore the previous state:")
                    bn, be = before; an, ae = after
                    print(f"     nodes +{set(an) - set(bn)}"[:300]); print(f"     nodes -{set(bn) - set(an)}"[:300])
                    print(f"     edges +{set(ae) - set(be)}"[:300]); print(f"     edges -{set(be) - set(ae)}"[:300])
                    failures += 1
                    if failures > 8:
                        break
                for p in integrity(v):
                    print(f"[{step}] after undo of {name}: {p}")
                    failures += 1
            elif changed and v.db.execute("SELECT COUNT(*) FROM history").fetchone()[0] == hist_before:
                print(f"[{step}] {name} changed data but logged nothing (can't be undone)")
                failures += 1
        print(f"{steps} steps, seed {seed}: {failures} problems; final {v.stats()['nodes']} notes, {v.stats()['edges']} links")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(*(int(a) for a in sys.argv[1:3])))
