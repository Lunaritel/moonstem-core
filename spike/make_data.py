"""Write the two data files the renderer spike loads.

    MOONSTEM_DB=path/to/a/COPY.db python spike/make_data.py

- spike/data-real.js : the real graph (from StudioApi.graph) with note bodies/summaries stripped
- spike/data-5000.js : a made-up graph, 5000 notes, ~2.2 links per note, 40 clusters

Both define  window.SPIKE_DATA = {notes, edges, clusters}  in the same slim shape:
  notes    [{id, title, cluster, space, kind, size}]   cluster = top-level cluster id or null; size = link count
  edges    [{source, target}]
  clusters [{id, name, size}]                          top-level clusters only
"""
import json
import os
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))          # so "import moonstem" works from the repo root


def write(name: str, data: dict) -> None:
    out = HERE / f"data-{name}.js"
    out.write_text("window.SPIKE_DATA = " + json.dumps(data, separators=(",", ":")) + ";\n", encoding="utf-8")
    print(f"wrote {out.name}: {len(data['notes'])} notes, {len(data['edges'])} edges, {len(data['clusters'])} clusters")


def real(db_path: str) -> dict:
    from moonstem.studio.api import StudioApi
    g = StudioApi(db_path).graph("real")
    # Each note names its deepest cluster; the spike colours by the top-level one, so walk up.
    parent = {c["id"]: c["parent"] for c in g["clusters"]}

    def top(cid):
        while cid is not None and parent.get(cid) is not None:
            cid = parent[cid]
        return cid
    clusters = [{"id": c["id"], "name": c["name"] or c["auto_name"] or "cluster", "size": c["size"]}
                for c in g["clusters"] if c["parent"] is None]
    notes = [{"id": n["id"], "title": n["title"], "cluster": top(n["cluster"]), "space": n["space"],
              "kind": n["kind"], "size": n["degree"]} for n in g["notes"]]    # no summary, no body
    edges = [{"source": e["source"], "target": e["target"]} for e in g["edges"]]
    return {"notes": notes, "edges": edges, "clusters": clusters}


def synthetic(n_notes=5000, n_clusters=40, per_note=2.2, seed=7) -> dict:
    rnd = random.Random(seed)                  # seeded: the same file every run
    weights = [1 / (i + 1) ** 0.6 for i in range(n_clusters)]      # a few big clusters, many small
    cluster_of = rnd.choices(range(n_clusters), weights, k=n_notes)
    members = [[] for _ in range(n_clusters)]
    for i, c in enumerate(cluster_of):
        members[c].append(i)
    want = int(n_notes * per_note)
    seen, edges = set(), []
    while len(edges) < want:
        a = rnd.randrange(n_notes)
        if rnd.random() < 0.85:                # most links stay inside the cluster
            group = members[cluster_of[a]]
            b = group[int(len(group) * rnd.random() ** 2)]    # squared: early notes become hubs
        else:
            b = rnd.randrange(n_notes)
        if a == b or (min(a, b), max(a, b)) in seen:
            continue
        seen.add((min(a, b), max(a, b)))
        edges.append((a, b))
    degree = [0] * n_notes
    for a, b in edges:
        degree[a] += 1
        degree[b] += 1
    spaces = ["school", "hobbies", "habits", "projects", "writing"]
    return {
        "notes": [{"id": f"n{i}", "title": f"Note {i} on topic {cluster_of[i]}", "cluster": f"c{cluster_of[i]}",
                   "space": spaces[i % 5], "kind": "note", "size": degree[i]} for i in range(n_notes)],
        "edges": [{"source": f"n{a}", "target": f"n{b}"} for a, b in edges],
        "clusters": [{"id": f"c{c}", "name": f"Topic {c}", "size": len(members[c])} for c in range(n_clusters)],
    }


if __name__ == "__main__":
    db = os.environ.get("MOONSTEM_DB")
    if not db:
        sys.exit("MOONSTEM_DB is not set. Point it at a COPY of your database, never the real one.")
    write("real", real(db))
    write("5000", synthetic())
