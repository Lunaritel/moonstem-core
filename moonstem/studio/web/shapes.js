/* Moonstem Shapes: 3D forms the memory map can morph into (Phase 13d). Pure functions, no DOM.
 *
 *   Shapes.build(name, input) -> { P: Float32Array(3*N), dust: Float32Array(3*D), nDust: D, surf?: Uint8Array(D)
 *                                  (1 = dust on the surface), links?: Uint32Array (pairs of dust indices: a faint web) }
 *     input = { N, group: Int32Array (top-level section index per note, -1 = none), stub: Uint8Array (1 = placeholder),
 *               age: Float32Array (0 newest .. 1 oldest), seed }
 *   Shapes.names  -> the shapes this file can build
 *   Optional extras a shape can return: view {y, p} (starting rotation), spin false (stay still), labels
 *   [{x, y, z, text}], deform(t, part, param, out) with partP/paramP (notes) and partD/paramD (dust) to animate
 *   points, binOf + bins (the wave: which bar each note is in, and each bar's caption).
 *     input also: created: Float64Array (seconds; the wave's and calendar's time axis), names (section names by
 *     group index; spheres), nbrStart + nbr (each note's neighbours; burst), center (the burst's note), today
 *     (a day number, for tests)
 *
 * Every note gets one point (P), in a unit space: x right, y DOWN (screen), z toward the viewer, the whole form
 * about 2 units tall. "Dust" points are extra, purely decorative particles that make the form readable even with
 * few notes. The renderer rotates and projects these points (perspective) and morphs each note between its
 * galaxy position and its point here.
 *
 * Brain: points from a real MRI scan (brain_points.js): the cortex on the surface and inside, the cerebellum, the
 * stem. Each big section gets one region (a wedge, like a lobe), newest notes outermost; notes in no section and
 * placeholders go to the cerebellum. The brain holds the oldest 500 notes: past that, newer notes fill the stem
 * from the top down and then continue below it.
 */
(function (root) {
"use strict";

function seeded(seed) {       // mulberry32: same seed, same numbers, every run
  return () => {
    seed |= 0; seed = (seed + 0x6D2B79F5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// ------------------------------------------------------------------------------------------ brain
// The brain comes from a real MRI scan (brain_points.js, baked by tools/bake_brain.py from public-domain meshes):
// points on and inside the cortex (left half, mirrored), the cerebellum, the brain stem and the deep structures.
// Notes take some of those points; the rest are drawn as dust. Being filled inside, not just a shell, plus a
// faint web between neighbouring points, is what makes it read as a living network rather than a smooth object.
const BRAIN_CAP = 500, STEM_CAP = 400, DUST_MAX = 11500;
let decoded = null;
function brainData() {
  if (decoded) return decoded;
  const B = root.MoonstemBrainPoints;
  if (!B) throw new Error("brain points not loaded (brain_points.js)");
  const dec = (s, mirror) => {
    const b = typeof atob === "function" ? atob(s) : Buffer.from(s, "base64").toString("binary"), n = b.length / 3;
    const out = new Float32Array(3 * n * (mirror ? 2 : 1));
    for (let i = 0; i < 3 * n; i++) { let q = b.charCodeAt(i); if (q > 127) q -= 256; out[i] = q / 127; }
    if (mirror) for (let i = 0; i < n; i++) { out[3 * (n + i)] = -out[3 * i]; out[3 * (n + i) + 1] = out[3 * i + 1]; out[3 * (n + i) + 2] = out[3 * i + 2]; }
    return out;
  };
  const pool = (parts) => {                         // [[Float32Array, surface 0/1], ...] -> { p, surf, n }
    let n = 0; for (const [a] of parts) n += a.length / 3;
    const p = new Float32Array(3 * n), surf = new Uint8Array(n); let o = 0;
    for (const [a, s] of parts) { p.set(a, 3 * o); surf.fill(s, o, o + a.length / 3); o += a.length / 3; }
    return { p, surf, n };
  };
  decoded = {
    cerebrum: pool([[dec(B.cortex, true), 1], [dec(B.cortexIn, true), 0], [dec(B.deep), 0]]),
    cereb: pool([[dec(B.cereb), 1], [dec(B.cerebIn), 0]]),
    stem: pool([[dec(B.stem), 1], [dec(B.stemIn), 0]]),
  };
  // the stem's points from top to bottom, and where it ends (notes past the scan continue below)
  const S = decoded.stem, order = Array.from({ length: S.n }, (_, i) => i).sort((a, b) => S.p[3 * a + 1] - S.p[3 * b + 1]);
  let bx = 0, bz = 0, by = -Infinity; const tail = order.slice(Math.floor(S.n * 0.92));
  for (const i of tail) { bx += S.p[3 * i]; bz += S.p[3 * i + 2]; by = Math.max(by, S.p[3 * i + 1]); }
  decoded.stemOrder = order; decoded.stemEnd = [bx / tail.length, by, bz / tail.length];
  return decoded;
}
function shuffle(arr, rnd) { for (let i = arr.length - 1; i > 0; i--) { const j = Math.floor(rnd() * (i + 1)); const t = arr[i]; arr[i] = arr[j]; arr[j] = t; } return arr; }

function brain(input) {
  const N = input.N, rnd = seeded((input.seed >>> 0) || 1), B = brainData();
  const P = new Float32Array(3 * N), age = input.age || new Float32Array(N);
  const put = (i, A, j) => { P[3 * i] = A[3 * j]; P[3 * i + 1] = A[3 * j + 1]; P[3 * i + 2] = A[3 * j + 2]; };
  // The brain holds the oldest BRAIN_CAP notes; newer ones run down the stem from the top, so it grows as memory does.
  const byAge = Array.from({ length: N }, (_, i) => i).sort((a, b) => (age[b] - age[a]) || (a - b));   // oldest first
  const overflow = byAge.slice(BRAIN_CAP), cortex = [], small = [];
  for (const i of byAge.slice(0, BRAIN_CAP)) {
    if (!(input.stub && input.stub[i]) && input.group && input.group[i] >= 0) cortex.push(i);
    else small.push(i);                                             // placeholders and notes in no section
  }
  const usedC = new Uint8Array(B.cerebrum.n), usedL = new Uint8Array(B.cereb.n), usedS = new Uint8Array(B.stem.n);
  // Cerebrum: candidate points sorted by half, then angle round the side (front -> top -> back -> bottom), so
  // consecutive points form wedges, like lobes; each section (biggest first) fills one wedge. Inside a wedge the
  // newest notes take the outermost points and older ones sit deeper.
  const C = B.cerebrum, cand = shuffle(Array.from({ length: C.n }, (_, i) => i), rnd).slice(0, cortex.length);
  const key = (j) => (C.p[3 * j] < 0 ? 0 : 10) + Math.atan2(C.p[3 * j + 1] + 0.1, C.p[3 * j + 2]) + Math.PI;
  const radius = (j) => Math.hypot(Math.abs(C.p[3 * j]) - 0.33, C.p[3 * j + 1] + 0.1, C.p[3 * j + 2] * 0.7);
  cand.sort((a, b) => key(a) - key(b));
  const sizeOf = new Map();
  for (const i of cortex) sizeOf.set(input.group[i], (sizeOf.get(input.group[i]) || 0) + 1);
  cortex.sort((a, b) => (sizeOf.get(input.group[b]) - sizeOf.get(input.group[a])) || (input.group[a] - input.group[b]) || (a - b));
  for (let s = 0; s < cortex.length;) {
    let e = s; while (e < cortex.length && input.group[cortex[e]] === input.group[cortex[s]]) e++;
    const notes = cortex.slice(s, e).sort((a, b) => (age[a] - age[b]) || (a - b));           // newest first
    const pts = cand.slice(s, e).sort((a, b) => radius(b) - radius(a));                     // outermost first
    notes.forEach((i, q) => { put(i, C.p, pts[q]); usedC[pts[q]] = 1; });
    s = e;
  }
  const L = B.cereb, lc = shuffle(Array.from({ length: L.n }, (_, i) => i), rnd);
  small.forEach((i, q) => { const j = lc[q % L.n]; put(i, L.p, j); usedL[j] = 1; });
  // Past the brain: down the scanned stem from the top, then on below it (a tapering cord) once that is full.
  const S = B.stem, end = B.stemEnd;
  overflow.forEach((i, k) => {
    if (k < STEM_CAP) { const j = B.stemOrder[Math.floor((k / STEM_CAP) * S.n)]; put(i, S.p, j); usedS[j] = 1; return; }
    const t = (k - STEM_CAP) / 300, a = rnd() * Math.PI * 2, r = 0.05 * Math.max(0.35, 1 - t * 0.15) * Math.sqrt(rnd());
    P[3 * i] = end[0] + Math.cos(a) * r; P[3 * i + 1] = end[1] + 0.02 + t * 0.12; P[3 * i + 2] = end[2] - 0.03 * t + Math.sin(a) * r;
  });
  // Dust: the points no note took (a share of each part, so the inside stays filled), surface ones flagged.
  const free = [];
  for (const [A, used] of [[C, usedC], [L, usedL], [S, usedS]]) for (let j = 0; j < A.n; j++) if (!used[j]) free.push([A, j]);
  shuffle(free, rnd);                                               // ~2/3 surface (outline + folds), ~1/3 inside (fullness)
  const want = Math.max(3000, DUST_MAX - N), onS = free.filter(([A, j]) => A.surf[j]), inS = free.filter(([A, j]) => !A.surf[j]);
  const keep = onS.slice(0, Math.round(want * 0.66)).concat(inS.slice(0, Math.round(want * 0.34)));
  const D = keep.length, dust = new Float32Array(3 * D), surf = new Uint8Array(D);
  keep.forEach(([A, j], q) => { dust[3 * q] = A.p[3 * j]; dust[3 * q + 1] = A.p[3 * j + 1]; dust[3 * q + 2] = A.p[3 * j + 2]; surf[q] = A.surf[j]; });
  return { P, dust, nDust: D, surf, links: web(dust, D, rnd), cap: BRAIN_CAP, view: { y: 1.35, p: -0.12 } };   // side-on reads best
}

// A faint web: about a third of the dust points join their nearest neighbour (if it is close). Neighbours are
// found with a grid: points are put in cubes of side R, and only the 27 cubes around a point are searched.
function web(A, n, rnd) {
  const R = 0.075, grid = new Map(), cellOf = (v) => Math.floor(v / R) + 64;
  const keyOf = (x, y, z) => (x * 256 + y) * 256 + z;
  for (let i = 0; i < n; i++) {
    const k = keyOf(cellOf(A[3 * i]), cellOf(A[3 * i + 1]), cellOf(A[3 * i + 2]));
    let list = grid.get(k); if (!list) grid.set(k, (list = [])); list.push(i);
  }
  const out = [];
  for (let i = 0; i < n; i++) {
    if (rnd() > 0.34) continue;
    const cx = cellOf(A[3 * i]), cy = cellOf(A[3 * i + 1]), cz = cellOf(A[3 * i + 2]);
    let best = -1, bd = R * R;
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
      const list = grid.get(keyOf(cx + dx, cy + dy, cz + dz)); if (!list) continue;
      for (const j of list) {
        if (j === i) continue;
        const ex = A[3 * j] - A[3 * i], ey = A[3 * j + 1] - A[3 * i + 1], ez = A[3 * j + 2] - A[3 * i + 2], d = ex * ex + ey * ey + ez * ez;
        if (d < bd && d > 0.0004) { bd = d; best = j; }
      }
    }
    if (best >= 0) out.push(i, best);
  }
  return Uint32Array.from(out);
}


// ------------------------------------------------------------------------------------------ jellyfish
// A bell (a dome with a scalloped rim, and a thinner inner layer), 24 tentacles hanging from the rim and 4 frilly
// oral arms from the middle. Sections get wedges of the bell; notes in no section and placeholders hang on the
// tentacles. It pulses: deform() squeezes the bell (fast in, slow out) and sways the tentacles. Every point
// carries a part (0 bell, 1 tentacle, 2 arm) and a parameter (where on that part) so deform() knows how to move it.
const JR = 0.6, JTOP = -0.62, PHI = 1.6, NT = 24;
const sstep = (a, b, t) => { const x = Math.min(1, Math.max(0, (t - a) / (b - a))); return x * x * (3 - 2 * x); };
function bellPoint(th, ph, inner) {
  const r = JR * (1 + 0.045 * Math.cos(16 * th) * sstep(1.1, PHI, ph)) * (inner ? 0.84 : 1);
  return [r * Math.sin(ph) * Math.cos(th), JTOP + JR * (1 - Math.cos(ph)) * 0.95 + (inner ? 0.05 : 0), r * Math.sin(ph) * Math.sin(th)];
}
const capPhi = (u) => Math.acos(1 - u * (1 - Math.cos(PHI)));     // uniform over the dome's area
function tentaclePoint(k, t, len) {
  const th = (k / NT) * Math.PI * 2 + 0.06 * Math.sin(t * 7 + k), r = JR * (1.0 - 0.18 * t), rim = bellPoint(th, PHI, false);
  return [r * Math.cos(th), rim[1] + t * len, r * Math.sin(th)];
}
function armPoint(a, t, rnd) {
  const th = (a / 4) * Math.PI * 2 + t * 1.2, frill = 0.05 + 0.13 * Math.abs(Math.sin(t * 9 + a)) * (0.6 + 0.4 * rnd());
  const off = (rnd() - 0.5) * frill;
  return [Math.cos(th) * (0.06 + off), -0.08 + t * 0.85, Math.sin(th) * (0.06 + off)];
}
function jelly(input) {
  const N = input.N, rnd = seeded((input.seed >>> 0) || 1), age = input.age || new Float32Array(N);
  const P = new Float32Array(3 * N), partP = new Uint8Array(N), paramP = new Float32Array(N);
  const bell = [], hang = [];
  for (let i = 0; i < N; i++) ((input.stub && input.stub[i]) || !input.group || input.group[i] < 0 ? hang : bell).push(i);
  // bell: candidates sorted by angle round the rim -> one wedge per section (biggest first); newest nearest the rim
  const cand = [];
  for (let q = 0; q < bell.length; q++) cand.push([rnd() * Math.PI * 2, capPhi(0.08 + 0.92 * rnd())]);
  cand.sort((a, b) => a[0] - b[0]);
  const sizeOf = new Map();
  for (const i of bell) sizeOf.set(input.group[i], (sizeOf.get(input.group[i]) || 0) + 1);
  bell.sort((a, b) => (sizeOf.get(input.group[b]) - sizeOf.get(input.group[a])) || (input.group[a] - input.group[b]) || (a - b));
  for (let s = 0; s < bell.length;) {
    let e = s; while (e < bell.length && input.group[bell[e]] === input.group[bell[s]]) e++;
    const notes = bell.slice(s, e).sort((a, b) => (age[a] - age[b]) || (a - b)), pts = cand.slice(s, e).sort((a, b) => b[1] - a[1]);
    notes.forEach((i, q) => { const p = bellPoint(pts[q][0], pts[q][1], false); P.set(p, 3 * i); paramP[i] = pts[q][1] / PHI; });
    s = e;
  }
  const lens = Array.from({ length: NT }, () => 0.85 + 0.35 * rnd());
  hang.forEach((i, q) => {                                         // spread along the tentacles, top first
    const k = q % NT, t = 0.08 + 0.85 * ((Math.floor(q / NT) + 0.5) / Math.ceil(hang.length / NT || 1));
    P.set(tentaclePoint(k, t, lens[k]), 3 * i); partP[i] = 1; paramP[i] = k + Math.min(0.999, t);
  });
  // dust
  const pts = [], part = [], param = [], surf = [];
  const add = (p, pa, pr, s) => { pts.push(p[0], p[1], p[2]); part.push(pa); param.push(pr); surf.push(s); };
  for (let q = 0; q < 3200; q++) { const ph = capPhi(rnd()); add(bellPoint(rnd() * Math.PI * 2, ph, false), 0, ph / PHI, 1); }
  for (let q = 0; q < 1300; q++) { const ph = capPhi(0.15 + 0.85 * rnd()); add(bellPoint(rnd() * Math.PI * 2, ph, true), 0, ph / PHI, 0); }
  for (let q = 0; q < 500; q++) {                                 // a soft glow inside the bell
    const ph = capPhi(rnd()), p = bellPoint(rnd() * Math.PI * 2, ph, false), f = 0.2 + 0.6 * rnd();
    add([p[0] * f, JTOP + (p[1] - JTOP) * f + 0.08, p[2] * f], 0, (ph / PHI) * f, 0);
  }
  for (let k = 0; k < NT; k++) for (let q = 0; q < 70; q++) { const t = q / 70; add(tentaclePoint(k, t, lens[k]), 1, k + t, 1); }
  for (let a = 0; a < 4; a++) for (let q = 0; q < 220; q++) { const t = rnd(); add(armPoint(a, t, rnd), 2, a + t * 0.999, 1); }
  const D = surf.length, dust = Float32Array.from(pts);
  return { P, dust, nDust: D, surf: Uint8Array.from(surf), links: web(dust, D, rnd), partP, paramP,
           partD: Uint8Array.from(part), paramD: Float32Array.from(param), deform: jellyDeform, view: { y: 0.4, p: -0.42 } };
}
function jellyDeform(t, part, param, o) {
  const ph = (t / 3.4) % 1, c = ph < 0.3 ? sstep(0, 0.3, ph) : 1 - sstep(0.3, 1, ph);   // contraction: fast in, slow out
  o[1] -= 0.035 * c;                                               // the whole animal bobs up as it pushes
  if (part === 0) { const s = 1 - 0.14 * c * param; o[0] *= s; o[2] *= s; o[1] += 0.03 * c * param; return; }
  const k = Math.floor(param), tt = param - k, amp = part === 1 ? 0.07 : 0.04;
  const s = 1 - 0.12 * c * (1 - tt); o[0] *= s; o[2] *= s;
  o[0] += amp * tt * Math.sin(t * 1.1 + tt * 4 + k * 1.3);
  o[2] += amp * tt * Math.cos(t * 0.9 + tt * 3.5 + k * 1.7);
}

// ------------------------------------------------------------------------------------------ audio wave
// Time runs left to right; each bar is a stretch of days, as tall as the number of notes made then, mirrored above
// and below the line like an audio waveform (log height, so an import day doesn't flatten the rest). Every note is a dot in its bar. Month names along the bottom, the
// busiest stretch named above its bar. It faces the viewer and doesn't spin; the bars breathe a little.
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function wave(input) {
  const N = input.N, rnd = seeded((input.seed >>> 0) || 1), cre = input.created || new Float64Array(N);
  // a local calendar day as a whole number: the same date in UTC, so no time zone can shift it to a neighbouring day
  const DAY = 86400000, dayOf = (s) => { const d = new Date(s * 1000); return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / DAY; };
  let d0 = Infinity, d1 = -Infinity;
  for (let i = 0; i < N; i++) if (cre[i] > 0) { const d = dayOf(cre[i]); if (d < d0) d0 = d; if (d > d1) d1 = d; }
  if (!Number.isFinite(d0)) { d0 = d1 = dayOf(Date.now() / 1000); }
  const span = d1 - d0 + 1, per = Math.ceil(span / Math.min(120, span)), B = Math.ceil(span / per);
  const binOf = new Int32Array(N), count = new Int32Array(B), members = Array.from({ length: B }, () => []);
  for (let i = 0; i < N; i++) { const b = cre[i] > 0 ? Math.min(B - 1, Math.floor((dayOf(cre[i]) - d0) / per)) : B - 1; binOf[i] = b; count[b]++; members[b].push(i); }
  let maxc = 1, best = 0; for (let b = 0; b < B; b++) if (count[b] > maxc) { maxc = count[b]; best = b; }
  const bw = 1.9 / B, X = (b) => -0.95 + bw * (b + 0.5), H = (b) => (count[b] ? 0.04 + 0.56 * (Math.log1p(count[b]) / Math.log1p(maxc)) : 0);   // log: one huge day (an import) doesn't flatten the rest
  const P = new Float32Array(3 * N), partP = new Uint8Array(N).fill(3), paramP = new Float32Array(N);
  for (let b = 0; b < B; b++) {
    const list = members[b].sort((x, y) => (cre[x] - cre[y]) || (x - y)), n = list.length, h = H(b);
    list.forEach((i, j) => {
      P[3 * i] = X(b) + (rnd() - 0.5) * bw * 0.5; P[3 * i + 1] = ((j + 0.5) / n * 2 - 1) * h; P[3 * i + 2] = (rnd() - 0.5) * 0.08;
      paramP[i] = X(b);
    });
  }
  const pts = [], param = [], surf = [];
  const add = (x, y, z, s) => { pts.push(x, y, z); param.push(x); surf.push(s); };
  for (let q = 0; q < 700; q++) add(-0.97 + 1.94 * (q / 699), 0, 0, 1);                    // the centre line
  for (let b = 0; b < B; b++) {
    const h = H(b);
    for (let q = 0, n = Math.round(12 + 60 * h); q < n; q++) add(X(b) + (rnd() - 0.5) * bw * 0.8, (rnd() * 2 - 1) * h, (rnd() - 0.5) * 0.1, 0);
    for (const sgn of [-1, 1]) for (let q = 0; q < 5; q++) add(X(b) + (q / 4 - 0.5) * bw, sgn * h, 0, 1);   // the outline
  }
  const day = (d) => new Date(d * DAY);
  const labels = [];
  let lastM = -1;
  for (let b = 0; b < B; b++) {
    const dt = day(d0 + b * per), mo = dt.getUTCFullYear() * 12 + dt.getUTCMonth();
    if (mo !== lastM) { labels.push({ x: X(b), y: 0.72, z: 0, text: MONTHS[dt.getUTCMonth()] + (lastM < 0 || dt.getUTCMonth() === 0 ? " " + dt.getUTCFullYear() : "") }); lastM = mo; }
  }
  const name = (b) => { const dt = day(d0 + b * per); return (per === 7 ? "week of " : per > 1 ? "from " : "") + MONTHS[dt.getUTCMonth()] + " " + dt.getUTCDate(); };
  if (count[best]) labels.push({ x: Math.max(-0.45, X(best)), y: -H(best) - 0.09, z: 0, text: "busiest: " + name(best) + " · " + count[best] });   // kept clear of the View panel
  const D = surf.length, bins = Array.from({ length: B }, (_, b) => ({ text: name(b) + " · " + count[b] + (count[b] === 1 ? " note" : " notes") }));
  return { P, dust: Float32Array.from(pts), nDust: D, surf: Uint8Array.from(surf), partP, paramP, partD: new Uint8Array(D).fill(3),
           paramD: Float32Array.from(param), deform: waveDeform, view: { y: 0, p: 0 }, spin: false, labels, binOf, bins };
}
function waveDeform(t, part, param, o) { o[1] *= 1 + 0.07 * Math.sin(t * 2.2 + param * 9); }


// ------------------------------------------------------------------------------------------ calendar
// A 3D heatmap: weeks left to right, weekdays front to back, on a floor seen from above; each day's notes stand
// as a tower (log height). Month and weekday names, and the longest and current streak of days with new notes.
const WEEKDAYS = ["Mon", "", "Wed", "", "Fri", "", ""];
const DAYMS = 86400000;
const localDay = (s) => { const d = new Date(s * 1000); return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / DAYMS; };
const dayName = (d) => { const t = new Date(d * DAYMS); return MONTHS[t.getUTCMonth()] + " " + t.getUTCDate(); };
function streaks(days, today) {                 // days: Set of day numbers with notes
  let best = 0, bestEnd = 0, run = 0, prev = null;
  for (const d of [...days].sort((a, b) => a - b)) {
    run = prev !== null && d === prev + 1 ? run + 1 : 1; prev = d;
    if (run > best) { best = run; bestEnd = d; }
  }
  let cur = 0, d = days.has(today) ? today : today - 1;   // today may not have a note yet
  while (days.has(d)) { cur++; d--; }
  return { best, bestStart: bestEnd - best + 1, bestEnd, current: cur };
}
function calendar(input) {
  const N = input.N, rnd = seeded((input.seed >>> 0) || 1), cre = input.created || new Float64Array(N);
  const today = input.today != null ? input.today : localDay(Date.now() / 1000);
  const dow = (d) => (new Date(d * DAYMS).getUTCDay() + 6) % 7;            // 0 = Monday
  let first = today;
  for (let i = 0; i < N; i++) if (cre[i] > 0) first = Math.min(first, localDay(cre[i]));
  const lastMon = today - dow(today), firstMon = Math.max(first - dow(first), lastMon - 52 * 7);   // at most a year
  const W = (lastMon - firstMon) / 7 + 1, cs = Math.min(1.9 / W, 0.24), x0 = -(W * cs) / 2, z0 = -3.5 * cs;
  const cellX = (c) => x0 + (c + 0.5) * cs, cellZ = (r) => z0 + (r + 0.5) * cs;
  const binOf = new Int32Array(N).fill(-1), count = new Map(), members = new Map(), days = new Set();
  let older = false;
  for (let i = 0; i < N; i++) {
    let d = cre[i] > 0 ? Math.min(today, localDay(cre[i])) : today;   // (a future date, from another clock: today)
    days.add(d);
    if (d < firstMon) { d = firstMon; older = true; }            // older than a year: the first cell
    binOf[i] = d - firstMon;
    count.set(d, (count.get(d) || 0) + 1);
    if (!members.has(d)) members.set(d, []); members.get(d).push(i);
  }
  let maxc = 1; for (const v of count.values()) maxc = Math.max(maxc, v);
  const H = (n) => (n ? 0.05 + 0.55 * Math.log1p(n) / Math.log1p(maxc) : 0);
  const P = new Float32Array(3 * N);
  for (const [d, list] of members) {
    const c = (d - firstMon - dow(d)) / 7, r = dow(d), h = H(list.length);
    list.sort((a, b) => (cre[a] - cre[b]) || (a - b)).forEach((i, j) => {
      P[3 * i] = cellX(c) + (rnd() - 0.5) * cs * 0.45; P[3 * i + 2] = cellZ(r) + (rnd() - 0.5) * cs * 0.45;
      P[3 * i + 1] = -h * (j + 0.5) / list.length;               // up is negative y
    });
  }
  const pts = [], surf = [];
  const add = (x, y, z, s) => { pts.push(x, y, z); surf.push(s); };
  for (let c = 0; c < W; c++) for (let r = 0; r < 7; r++) {
    const d = firstMon + c * 7 + r; if (d > today) continue;
    const n = count.get(d) || 0, k = n ? 4 : 3;
    for (let a = 0; a < k; a++) for (let b = 0; b < k; b++) add(cellX(c) + ((a + 0.5) / k - 0.5) * cs * 0.8, 0, cellZ(r) + ((b + 0.5) / k - 0.5) * cs * 0.8, n ? 1 : 0);
    if (n) for (const [dx, dz] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) {        // the tower's four edges
      const h = H(n);
      for (let q = 0, m = Math.max(2, Math.round(h * 40)); q < m; q++) add(cellX(c) + dx * cs * 0.3, -h * (q / m), cellZ(r) + dz * cs * 0.3, 1);
    }
  }
  const labels = [];
  let lastM = -1;
  for (let c = 0; c < W; c++) {
    const t = new Date((firstMon + c * 7) * DAYMS), mo = t.getUTCMonth();
    if (mo !== lastM) { labels.push({ x: cellX(c), y: 0, z: z0 - cs * 0.9, text: MONTHS[mo] }); lastM = mo; }
  }
  WEEKDAYS.forEach((t, r) => { if (t) labels.push({ x: x0 - cs * 0.9, y: 0, z: cellZ(r), text: t }); });
  const s = streaks(days, today);
  labels.push({ x: 0, y: 0, z: z0 + 7 * cs + cs * 1.4, text: s.best
    ? "longest streak " + s.best + (s.best === 1 ? " day" : " days") + (s.best > 1 ? " (" + dayName(s.bestStart) + " – " + dayName(s.bestEnd) + ")" : "") + "  ·  current " + s.current
    : "no notes yet" });
  const bins = {};
  for (const [d, n] of count) bins[d - firstMon] = { text: (d === firstMon && older ? "before " : "") + dayName(d) + " · " + n + (n === 1 ? " note" : " notes") };
  const D = surf.length;
  return { P, dust: Float32Array.from(pts), nDust: D, surf: Uint8Array.from(surf), view: { y: -0.38, p: -0.5 }, spin: false,
           labels, binOf, bins, streak: s };
}

// ------------------------------------------------------------------------------------------ spheres
// One ball per section, sized by its number of notes (radius ~ cube root, so volume ~ notes), placed on a spiral
// without overlapping; notes on each ball's surface (older ones a little inside). Unsorted notes get their own ball.
function fib(n, k) {                              // the k-th of n evenly spread directions (a Fibonacci sphere)
  const y = 1 - (2 * (k + 0.5)) / n, r = Math.sqrt(Math.max(0, 1 - y * y)), a = k * 2.399963229728653;
  return [Math.cos(a) * r, y, Math.sin(a) * r];
}
function spheres(input) {
  const N = input.N, rnd = seeded((input.seed >>> 0) || 1), age = input.age || new Float32Array(N), names = input.names || [];
  const groups = new Map();
  for (let i = 0; i < N; i++) {
    const g = (input.stub && input.stub[i]) || !input.group || input.group[i] < 0 ? -1 : input.group[i];
    if (!groups.has(g)) groups.set(g, []); groups.get(g).push(i);
  }
  const list = [...groups].sort((a, b) => (b[1].length - a[1].length) || (a[0] - b[0]));
  const placed = [];                               // [x, y, r]
  for (const [, notes] of list) {
    const r = 0.06 + 0.07 * Math.cbrt(notes.length);
    if (!placed.length) { placed.push([0, 0, r]); continue; }
    for (let k = 1; ; k++) {                       // walk out along a golden-angle spiral until it fits
      const a = k * 2.399963229728653, d = 0.05 * Math.sqrt(k) * 3, x = Math.cos(a) * d, y = Math.sin(a) * d * 0.8;
      if (placed.every(([px, py, pr]) => Math.hypot(px - x, py - y) > pr + r + 0.03)) { placed.push([x, y, r]); break; }
    }
  }
  let ext = 0.001; for (const [x, y, r] of placed) ext = Math.max(ext, Math.abs(x) + r, Math.abs(y) + r);
  const sc = 0.9 / ext;
  const P = new Float32Array(3 * N), pts = [], surf = [], labels = [];
  list.forEach(([g, notes], s) => {
    const [cx, cy, r0] = placed[s].map((v) => v * sc), z = (rnd() - 0.5) * 0.25;
    notes.sort((a, b) => (age[a] - age[b]) || (a - b)).forEach((i, k) => {
      const d = fib(notes.length, k), rr = r0 * (1 - 0.15 * age[i]);
      P[3 * i] = cx + d[0] * rr; P[3 * i + 1] = cy + d[1] * rr; P[3 * i + 2] = z + d[2] * rr;
    });
    const n = Math.min(700, 80 + Math.round(2400 * r0 * r0));
    for (let k = 0; k < n; k++) { const d = fib(n, k); pts.push(cx + d[0] * r0, cy + d[1] * r0, z + d[2] * r0); surf.push(1); }
    for (let k = 0; k < n / 3; k++) { const d = fib(n, (k * 7) % n), f = Math.cbrt(rnd()) * 0.9; pts.push(cx + d[0] * r0 * f, cy + d[1] * r0 * f, z + d[2] * r0 * f); surf.push(0); }
    if (s < 14) {
      const name = g < 0 ? "unsorted" : String(names[g] || "section");
      labels.push({ x: cx, y: cy + r0 + 0.07, z, text: name.length > 20 ? name.slice(0, 19) + "…" : name });
    }
  });
  const D = surf.length, dust = Float32Array.from(pts);
  return { P, dust, nDust: D, surf: Uint8Array.from(surf), links: web(dust, D, rnd), labels, view: { y: 0, p: -0.12 } };
}

// ------------------------------------------------------------------------------------------ burst
// Everything seen from one note: it sits in the middle; notes linked to it on the first shell, notes two links away
// on the second, and so on; each note sits out along the direction of the note that leads to it, so links read as
// branches. Notes not linked at all float on the outside. Rays of dust shoot out, and a pulse travels outward.
const SHELL = [0, 0.3, 0.54, 0.74, 0.88];
function burst(input) {
  const N = input.N, rnd = seeded((input.seed >>> 0) || 1), start = input.nbrStart, nbr = input.nbr;
  let c = input.center != null && input.center >= 0 && input.center < N ? input.center : -1;
  if (c < 0 && N) { c = 0; if (start) for (let i = 1; i < N; i++) if (start[i + 1] - start[i] > start[c + 1] - start[c]) c = i; }
  const hop = new Int32Array(N).fill(-1), parent = new Int32Array(N).fill(-1), dir = new Float32Array(3 * N), P = new Float32Array(3 * N);
  const partP = new Uint8Array(N).fill(4), paramP = new Float32Array(N);
  if (N) {
    hop[c] = 0; const queue = [c];
    for (let q = 0; q < queue.length; q++) {
      const i = queue[q];
      if (start) for (let p = start[i]; p < start[i + 1]; p++) { const j = nbr[p]; if (hop[j] < 0) { hop[j] = hop[i] + 1; parent[j] = i; queue.push(j); } }
    }
    const first = queue.filter((i) => hop[i] === 1);
    first.forEach((i, k) => dir.set(fib(first.length, k), 3 * i));
    for (const i of queue) {
      if (hop[i] < 2) continue;
      const p = parent[i], f = 0.75 + 0.2 * Math.min(3, hop[i] - 2);   // fans out wider further out
      const v = [dir[3 * p] + (rnd() - 0.5) * f, dir[3 * p + 1] + (rnd() - 0.5) * f, dir[3 * p + 2] + (rnd() - 0.5) * f];
      const l = Math.hypot(v[0], v[1], v[2]) || 1; dir.set([v[0] / l, v[1] / l, v[2] / l], 3 * i);
    }
    const loose = []; for (let i = 0; i < N; i++) if (hop[i] < 0) loose.push(i);
    loose.forEach((i, k) => dir.set(fib(loose.length, k), 3 * i));
    for (let i = 0; i < N; i++) {
      const r = hop[i] < 0 ? 0.97 : SHELL[Math.min(4, hop[i])] * (hop[i] > 0 ? 0.94 + 0.12 * rnd() : 1);
      P[3 * i] = dir[3 * i] * r; P[3 * i + 1] = dir[3 * i + 1] * r; P[3 * i + 2] = dir[3 * i + 2] * r; paramP[i] = r;
    }
  }
  const pts = [], surf = [], param = [];
  const ray = seeded(9173);                        // rays: their own random numbers, so they stay put whatever the centre
  for (let k = 0; k < 160; k++) {
    const d = fib(160, k), len = 0.55 + 0.45 * ray();
    for (let q = 0; q < 26; q++) { const t = 0.04 + len * Math.pow(q / 25, 1.3); pts.push(d[0] * t, d[1] * t, d[2] * t); surf.push(q < 8 ? 1 : 0); param.push(t); }
  }
  for (const r of SHELL.slice(1)) for (let k = 0; k < 260; k++) { const d = fib(260, k); pts.push(d[0] * r, d[1] * r, d[2] * r); surf.push(0); param.push(r); }
  const counts = [0, 0, 0, 0]; for (let i = 0; i < N; i++) { if (hop[i] === 1) counts[0]++; else if (hop[i] === 2) counts[1]++; else if (hop[i] >= 3) counts[2]++; else if (hop[i] < 0) counts[3]++; }
  const D = surf.length;
  return { P, dust: Float32Array.from(pts), nDust: D, surf: Uint8Array.from(surf), partP, paramP, partD: new Uint8Array(D).fill(4),
           paramD: Float32Array.from(param), deform: burstDeform, view: { y: 0.3, p: -0.2 }, center: c, hop,
           labels: [{ x: 0, y: 1.08, z: 0, text: "1 link: " + counts[0] + "  ·  2 links: " + counts[1] + "  ·  3+: " + counts[2] + "  ·  not linked: " + counts[3] }] };
}
function burstDeform(t, part, r, o) { const s = 1 + 0.035 * Math.sin(t * 1.6 - r * 7); o[0] *= s; o[1] *= s; o[2] *= s; }   // a pulse running outward

const builders = { brain, jelly, wave, calendar, spheres, burst };
function build(name, input) {
  const f = builders[name];
  if (!f) throw new Error("unknown shape: " + name);
  return f(input);
}

const api = { build, names: Object.keys(builders) };
root.Shapes = api;
if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
