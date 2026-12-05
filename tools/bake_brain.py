"""Bake the Studio's brain form from real MRI meshes into a small point file (moonstem/studio/web/brain_points.js).

Not part of the app: a one-off developer tool, kept so the file can be rebuilt. Standard library only.

Source meshes (both PUBLIC DOMAIN / CC0, from one MRI scan of the UCSF/UCSD Glass Brain project, on the NIH 3D
Print Exchange):
  3DPX-000757 "Brain - Left Hemisphere"   file lh_NIH3D.stl        -> the cortex (mirrored for the right half)
  3DPX-000761 "Brain subcortical meshes"  file subcortical_NIH3D.stl -> cerebellum, brain stem, deep structures
Download both STL files from https://3d.nih.gov, then:
  python tools/bake_brain.py lh_NIH3D.stl subcortical_NIH3D.stl

How it works
  * Surface points: random points on the triangles, picked in proportion to each triangle's area (so the density
    is even over the folds).
  * Inside points: the mesh is cut into 2 mm cubes (voxels). Cubes the surface passes through are walls. A flood
    fill from the outer edge reaches every cube outside the brain; the cubes it never reaches are inside.
  * Points are stored as signed bytes (-127..127, ~0.7 mm steps) in base64: about 60 KB in all.
Axes in the output: x = right, y = DOWN, z = front (MRI "RAS": x right, y front, z up).
"""
import base64, bisect, collections, random, struct, sys

LH_SHIFT_X = -12.0      # the hemisphere mesh sits 12 mm right of the midline used by the subcortical mesh
VOX = 2.0


def load(path):
    with open(path, "rb") as f:
        f.read(80)
        n = struct.unpack("<I", f.read(4))[0]
        data = f.read(50 * n)
    return [struct.unpack_from("<12f", data, 50 * i)[3:12] for i in range(n)]


def parts(tris):
    """Split a mesh into its separate pieces (triangles that share corners belong together): union-find."""
    par = {}

    def find(a):
        while par.setdefault(a, a) != a:
            par[a] = par[par[a]]
            a = par[a]
        return a

    key = lambda v, k: (round(v[k], 3), round(v[k + 1], 3), round(v[k + 2], 3))
    for v in tris:
        ra = find(key(v, 0))
        for k in (3, 6):
            rb = find(key(v, k))
            if rb != ra:
                par[rb] = ra
    groups = collections.defaultdict(list)
    for v in tris:
        groups[find(key(v, 0))].append(v)
    return sorted(groups.values(), key=len, reverse=True)


def area(v):
    ax, ay, az = v[3] - v[0], v[4] - v[1], v[5] - v[2]
    bx, by, bz = v[6] - v[0], v[7] - v[1], v[8] - v[2]
    cx, cy, cz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
    return 0.5 * (cx * cx + cy * cy + cz * cz) ** 0.5


def surface(tris, n, rnd):
    cum, s = [], 0.0
    for v in tris:
        s += area(v)
        cum.append(s)
    out = []
    for _ in range(n):
        v = tris[bisect.bisect_left(cum, rnd.random() * s)]
        a, b = rnd.random(), rnd.random()
        if a + b > 1:
            a, b = 1 - a, 1 - b
        out.append(tuple(v[k] + a * (v[3 + k] - v[k]) + b * (v[6 + k] - v[k]) for k in range(3)))
    return out


def inside(tris, n, rnd):
    xs = [v[k] for v in tris for k in (0, 3, 6)]
    ys = [v[k] for v in tris for k in (1, 4, 7)]
    zs = [v[k] for v in tris for k in (2, 5, 8)]
    x0, y0, z0 = min(xs) - 2 * VOX, min(ys) - 2 * VOX, min(zs) - 2 * VOX
    nx, ny, nz = int((max(xs) - x0) / VOX) + 3, int((max(ys) - y0) / VOX) + 3, int((max(zs) - z0) / VOX) + 3
    cell = lambda p: (int((p[0] - x0) / VOX), int((p[1] - y0) / VOX), int((p[2] - z0) / VOX))
    wall = set()
    for p in surface(tris, len(tris) * 3, rnd):      # dense enough that the walls have no holes
        wall.add(cell(p))
    for v in tris:
        for k in (0, 3, 6):
            wall.add(cell(v[k:k + 3]))
    outside, todo = {(0, 0, 0)}, collections.deque([(0, 0, 0)])
    while todo:
        i, j, k = todo.popleft()
        for d in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            c = (i + d[0], j + d[1], k + d[2])
            if 0 <= c[0] < nx and 0 <= c[1] < ny and 0 <= c[2] < nz and c not in outside and c not in wall:
                outside.add(c)
                todo.append(c)
    cells = [(i, j, k) for i in range(nx) for j in range(ny) for k in range(nz) if (i, j, k) not in outside and (i, j, k) not in wall]
    return [((i + rnd.random()) * VOX + x0, (j + rnd.random()) * VOX + y0, (k + rnd.random()) * VOX + z0)
            for i, j, k in (rnd.choice(cells) for _ in range(n))]


def main(lh_path, sub_path, out_path):
    rnd = random.Random(7)
    lh = [tuple(v[k] + (LH_SHIFT_X if k % 3 == 0 else 0) for k in range(9)) for v in load(lh_path)]
    sub = parts(load(sub_path))
    cereb, stem, deep = sub[0], sub[1], [t for p in sub[2:] if len(p) > 700 for t in p]
    groups = {
        "cortex": surface(lh, 6000, rnd),            # left half only; the app mirrors it
        "cortexIn": inside(lh, 4500, rnd),
        "cereb": surface(cereb, 2600, rnd),
        "cerebIn": inside(cereb, 1600, rnd),
        "stem": surface(stem, 700, rnd),
        "stemIn": inside(stem, 400, rnd),
        "deep": surface(deep, 900, rnd),
    }
    # to app axes (x right, y down, z front), centred, scaled so the biggest coordinate is ~0.95
    conv = {k: [(p[0], -p[2], p[1]) for p in v] for k, v in groups.items()}
    allp = [p for v in conv.values() for p in v] + [(-p[0], p[1], p[2]) for p in conv["cortex"]]
    mid = [(min(p[i] for p in allp) + max(p[i] for p in allp)) / 2 for i in range(3)]
    mid[0] = 0.0                                     # keep the midline at x = 0
    size = max(abs(p[i] - mid[i]) for p in allp for i in range(3)) / 0.95
    out = {}
    for k, v in conv.items():
        b = bytearray()
        for p in v:
            for i in range(3):
                q = max(-127, min(127, round((p[i] - mid[i]) / size * 127)))
                b.append(q & 0xFF)
        out[k] = base64.b64encode(bytes(b)).decode()
    lines = ",\n".join('  %s: "%s"' % (k, s) for k, s in out.items())
    js = ("/* Moonstem brain points: generated by tools/bake_brain.py, do not edit by hand.\n"
          " * Derived from NIH 3D Print Exchange 3DPX-000757 and 3DPX-000761, public domain (CC0): one MRI scan from the\n"
          " * UCSF/UCSD Glass Brain project. Each value: base64 of signed bytes, 3 per point (x right, y down, z front),\n"
          " * coordinate = byte / 127. cortex* = left half (mirror for the right). */\n"
          "(function (root) {\n\"use strict\";\nconst data = {\n" + lines + "\n};\n"
          "root.MoonstemBrainPoints = data;\n"
          "if (typeof module !== \"undefined\" && module.exports) module.exports = data;\n"
          "})(typeof window !== \"undefined\" ? window : globalThis);\n")
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(js)
    print("wrote", out_path, len(js), "bytes;", {k: len(v) for k, v in groups.items()})


if __name__ == "__main__":
    out = sys.argv[3] if len(sys.argv) > 3 else "moonstem/studio/web/brain_points.js"
    main(sys.argv[1], sys.argv[2], out)
