/* Moonstem Galaxy: the memory map, drawn by hand on one <canvas> (Phase 13b).
 *
 * A black hole in the middle, sections on faint orbit rings around it, notes as small dots, links as
 * hair-thin lines, all seen in 3D: a tilted disc you can turn. Plain script, one global: window.Galaxy.
 *
 *   const g = Galaxy.create(canvasElement, { colorOf(note), sizeOf(note), reduced, breathe,
 *                                            onSelectNote(id), onSelectCluster(id), onBackground(), onView(view) });
 *   g.setData(notes, edges, clusters, { keepPositions })  -> { added: [ids], changed: [ids] }
 *   g.getPositions() / g.setPositions({id: {x, y}})
 *   g.highlight({ lit: Set|null, show: Set|null, pairs: [[idA, idB]], selected: id|null })
 *   g.fit(ids|null, animate, { pad, neighbors }) · g.centerOn(id, animate) · g.zoomBy(factor)
 *   g.pulse(ids) · g.resize() · g.getView() -> { x, y, zoom, yaw, tilt } (x, y: the hub on screen) · g.destroy()
 *   g.screenOf(id) -> { x, y } (a note on screen now) · g.resetAngle(animate)  (opts.tilt: the first tilt)
 *   g.setShape(name|null, { animate })  morph every dot into a 3D form from shapes.js ("brain"), or back to the galaxy
 *   g.setForm(0..1)                     scrub between the galaxy (0) and the form (1) · g.getShape() -> { name, form }
 *
 * How it stays light: every note is a number (index 0..N-1) into plain typed arrays (X, Y, size, ...), not an
 * object; one path + one fill/stroke per colour per frame; a frame is only drawn when something changed.
 * Galaxy._model / Galaxy._layout are the pure (no DOM) parts, so node can test them.
 */
(function (root) {
"use strict";

const TAU = Math.PI * 2;
const ACCENT = "#ffffff", ADJ = "#e8e8e8", FONT = "Inter, system-ui, sans-serif";

// ---- glow (every dot): a colour made richer (more saturated, a bit brighter), a near-white core of it, and a soft
// round halo sprite per colour, drawn once into a small canvas and then stamped with drawImage (much cheaper than
// building a gradient for every dot every frame).
function hsl(hex) {
  const m1 = /^hsla?\(\s*([\d.]+)[,\s]+([\d.]+)%[,\s]+([\d.]+)%/i.exec(String(hex));   // the Studio's colours are "hsl(h, s%, l%)"
  if (m1) return [+m1[1], +m1[2] / 100, +m1[3] / 100];
  const n = parseInt(String(hex).replace("#", "").padEnd(6, "0").slice(0, 6), 16), r = (n >> 16 & 255) / 255, g = (n >> 8 & 255) / 255, b = (n & 255) / 255;
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2, d = mx - mn;
  if (!d) return [0, 0, l];
  const s = d / (1 - Math.abs(2 * l - 1));
  const h = mx === r ? ((g - b) / d + 6) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [h * 60, s, l];
}
const glowCache = new Map();
function vivid(hex) {
  const key = "v" + hex; if (glowCache.has(key)) return glowCache.get(key);
  const [h, s, l] = hsl(hex), out = s < 0.05 ? "hsl(230, 60%, 82%)" : "hsl(" + h.toFixed(0) + ", " + Math.round(Math.max(0.8, s) * 100) + "%, " + Math.round(Math.min(0.68, Math.max(0.58, l)) * 100) + "%)";
  glowCache.set(key, out); return out;
}
function core(hex) {
  const key = "c" + hex; if (glowCache.has(key)) return glowCache.get(key);
  const [h, s] = hsl(hex), out = s < 0.05 ? "hsl(230, 50%, 86%)" : "hsl(" + h.toFixed(0) + ", " + Math.round(Math.max(0.75, s) * 100) + "%, 80%)";
  glowCache.set(key, out); return out;
}
function sprite(hex) {
  const key = "s" + hex; if (glowCache.has(key)) return glowCache.get(key);
  let c = null;
  if (typeof document !== "undefined" && typeof document.createElement === "function") {
    c = document.createElement("canvas"); c.width = c.height = 64;
    const g = c.getContext && c.getContext("2d"), col = hex === "#ffffff" ? "hsl(0, 0%, 100%)" : vivid(hex);
    if (!g) { glowCache.set(key, null); return null; }   // no canvas to draw on: plain dots instead (see the caller)
    const gr = g.createRadialGradient(32, 32, 0, 32, 32, 32);
    const a = (x) => col.replace("hsl(", "hsla(").replace(")", ", " + x + ")");
    gr.addColorStop(0, a(1)); gr.addColorStop(0.15, a(0.75)); gr.addColorStop(0.4, a(0.22)); gr.addColorStop(1, a(0));
    g.fillStyle = gr; g.fillRect(0, 0, 64, 64);
  }
  glowCache.set(key, c); return c;
}
const K = 12;                 // wished spacing between notes (world units)
const HUB_R = 56;             // room kept round the hub when fitting the view (world units)
const HUB_CLEAR = 100;        // notes keep out of this radius
const BH_R = 26;              // the black hole's event horizon (world units); its disc reaches ~3.4x this
const BH_N = 1600;            // particles in its accretion disc
// How often the black hole redraws while nothing else moves (ms between frames), from how long a frame really takes
// to draw here (an average, drawMs) and, before anything is measured, the machine's memory (GB) and cores. Drawing
// should take at most ~1/8 of the time, so the map never hogs a slow computer. Past ~45 ms a frame it drops to one
// frame a second: nearly still, but it keeps measuring, so it speeds up again when the computer is free.
function swirlDelay(drawMs, memGB, cores) {
  if (!(drawMs > 0)) drawMs = (memGB && memGB <= 4) || (cores && cores <= 4) ? 12 : 4;   // a first guess
  if (drawMs > 45) return 1000;
  return Math.min(250, Math.max(66, Math.round(drawMs * 8)));
}
const TILT0 = 0.95;           // the galaxy's first tilt (radians; 0 = seen from straight above, like a flat map)
const TILT_MAX = 1.3;         // how far it can tip towards edge-on (~75 degrees)
const PERSP_G = 1.7;          // the galaxy's perspective: the eye is this many window-widths away
const KMIN = 0.04, KMAX = 14, KFIT_MAX = 1.6;
const LABEL_K = 1.0;          // note names show for every dot from this zoom (pixels per world unit) on

const smooth = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
function hash(s) { let h = 2166136261; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } return h >>> 0; }
function seeded(seed) {       // mulberry32: same seed, same numbers, every run
  return () => {
    seed |= 0; seed = (seed + 0x6D2B79F5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// ------------------------------------------------------------------------------------------ 1. data -> arrays
function buildModel(notes, edges, clusters, o) {
  o = o || {};
  const N = notes.length, nC = clusters.length, m = { N, nC, maxSize: 3 };
  m.ids = new Array(N); m.titles = new Array(N); m.idx = new Map();
  m.X = new Float64Array(N); m.Y = new Float64Array(N);
  m.size = new Float32Array(N); m.imp = new Float32Array(N); m.pri = new Float32Array(N); m.upd = new Float64Array(N); m.cre = new Float64Array(N);
  m.cl = new Int32Array(N).fill(-1); m.deg = new Int32Array(N); m.flag = new Uint8Array(N);   // flag: 1 stub, 2 bridge
  m.colIdx = new Int16Array(N); m.colors = [];
  const cIdx = new Map(clusters.map((c, i) => [c.id, i]));
  m.cIds = clusters.map((c) => c.id); m.cName = clusters.map((c) => c.name || "");
  m.cP = new Int32Array(nC).fill(-1); m.cDepth = new Int32Array(nC);
  clusters.forEach((c, i) => { if (c.parent && cIdx.has(c.parent) && cIdx.get(c.parent) !== i) m.cP[i] = cIdx.get(c.parent); });
  for (let c = 0; c < nC; c++) { let d = 0, p = m.cP[c]; while (p >= 0 && d < 8) { d++; p = m.cP[p]; } m.cDepth[c] = d; if (d >= 8) m.cP[c] = -1; }
  const colMap = new Map();
  for (let i = 0; i < N; i++) {
    const n = notes[i];
    m.ids[i] = n.id; m.titles[i] = n.title || ""; m.idx.set(n.id, i);
    m.size[i] = o.sizeOf ? o.sizeOf(n) : 4; m.imp[i] = n.importance || 0; m.upd[i] = n.updated || 0; m.cre[i] = n.created || n.updated || 0;
    m.flag[i] = (n.stub ? 1 : 0) | (n.bridge ? 2 : 0);
    if (m.size[i] > m.maxSize) m.maxSize = m.size[i];
    m.cl[i] = n.cluster && cIdx.has(n.cluster) ? cIdx.get(n.cluster) : -1;
    const col = o.colorOf ? o.colorOf(n) : "#b9bdc7";
    if (!colMap.has(col)) { colMap.set(col, m.colors.length); m.colors.push(col); }
    m.colIdx[i] = colMap.get(col);
  }
  const pairs = [], strong = [], wt = [];
  for (const e of edges) {
    const a = m.idx.get(e.source), b = m.idx.get(e.target);
    if (a === undefined || b === undefined || a === b) continue;
    pairs.push(a, b); strong.push(e.origin === "auto" ? 0 : 1); wt.push(e.weight || 0);
    m.deg[a]++; m.deg[b]++;
  }
  m.E = strong.length; m.ea = new Int32Array(m.E); m.eb = new Int32Array(m.E);
  m.estrong = Uint8Array.from(strong); m.ew = Float32Array.from(wt);
  for (let e = 0; e < m.E; e++) { m.ea[e] = pairs[2 * e]; m.eb[e] = pairs[2 * e + 1]; }
  m.nbrStart = new Int32Array(N + 1);
  for (let i = 0; i < N; i++) m.nbrStart[i + 1] = m.nbrStart[i] + m.deg[i];
  m.nbr = new Int32Array(m.nbrStart[N]);
  const fill = m.nbrStart.slice(0, N);
  for (let e = 0; e < m.E; e++) { m.nbr[fill[m.ea[e]]++] = m.eb[e]; m.nbr[fill[m.eb[e]]++] = m.ea[e]; }
  for (let i = 0; i < N; i++) m.pri[i] = m.imp[i] * 10 + Math.min(10, m.deg[i] * 2);
  // per-colour lists (plain notes), stubs and bridges
  const lists = m.colors.map(() => []), stubs = [], bridges = [];
  for (let i = 0; i < N; i++) { if (m.flag[i] & 1) stubs.push(i); else lists[m.colIdx[i]].push(i); if (m.flag[i] & 2) bridges.push(i); }
  m.colorLists = lists.map((l) => Int32Array.from(l)); m.stubList = Int32Array.from(stubs); m.bridgeList = Int32Array.from(bridges);
  // notes per cluster: its own, and with everything below it
  m.own = new Int32Array(nC); m.count = new Int32Array(nC);
  for (let i = 0; i < N; i++) {
    if (m.cl[i] < 0) continue;
    m.own[m.cl[i]]++;
    for (let c = m.cl[i], g = 0; c >= 0 && g < 9; c = m.cP[c], g++) m.count[c]++;
  }
  m.loose = 0; for (let i = 0; i < N; i++) if (m.cl[i] < 0) m.loose++;
  return m;
}

// ------------------------------------------------------------------------------------------ 2. layout
// Hub at (0,0). Top-level sections sit on concentric rings (biggest on the inner rings, spread evenly round
// each ring); a sub-section sits inside its parent; notes start around their section's centre; unclustered
// notes go on an outer band. Then a cheap force pass (grid-binned push-apart + link springs) tidies each group.
function layoutModel(m, prev) {
  const N = m.N;
  if (N) {
    let known = null, nKnown = 0;
    if (prev && prev.size) {
      known = new Uint8Array(N);
      for (let i = 0; i < N; i++) { const p = prev.get(m.ids[i]); if (p) { m.X[i] = p[0]; m.Y[i] = p[1]; known[i] = 1; nKnown++; } }
    }
    if (!nKnown) layoutFull(m); else if (nKnown < N) layoutIncremental(m, known);
  }
  computeGeo(m);
}

function placeRings(m, rc, cx, cy) {
  const tops = [];
  for (let c = 0; c < m.nC; c++) if (m.cP[c] < 0 && m.count[c] > 0) tops.push(c);
  tops.sort((a, b) => (m.count[b] - m.count[a]) || (m.cIds[a] < m.cIds[b] ? -1 : 1));
  let inner = HUB_CLEAR, p = 0, ring = 0;
  while (p < tops.length) {
    const first = rc[tops[p]], rmin = inner + first + 26;
    const list = []; let sum = 0;
    while (p < tops.length) {
      const w = 2 * rc[tops[p]] + 30;
      if (list.length && sum + w > TAU * rmin) break;
      list.push(tops[p]); sum += w; p++;
    }
    const r = Math.max(rmin, sum / TAU), off = seeded(7919 * (ring + 1))() * TAU;
    list.forEach((c, j) => { const a = off + (TAU * j) / list.length; cx[c] = Math.cos(a) * r; cy[c] = Math.sin(a) * r; });
    inner = r + first; ring++;
  }
  return inner;
}

function layoutFull(m) {
  const { N, nC, cl, cP } = m, rnd = seeded(12345);
  const rc = new Float64Array(nC), cx = new Float64Array(nC), cy = new Float64Array(nC);
  for (let c = 0; c < nC; c++) rc[c] = K * 0.8 * Math.sqrt(m.count[c]) + (cP[c] < 0 ? 22 : 14);
  const outer = placeRings(m, rc, cx, cy);
  const kids = new Int32Array(nC), order = [];
  for (let c = 0; c < nC; c++) if (cP[c] >= 0 && m.count[c] > 0) order.push(c);
  order.sort((a, b) => (m.cDepth[a] - m.cDepth[b]) || (m.count[b] - m.count[a]) || (m.cIds[a] < m.cIds[b] ? -1 : 1));
  for (const c of order) {
    const p = cP[c], j = kids[p]++, a = j * 2.39996 + (hash(m.cIds[c]) % 628) / 100;
    const d = rc[p] * 0.55;
    cx[c] = cx[p] + Math.cos(a) * d; cy[c] = cy[p] + Math.sin(a) * d;
  }
  const hx = new Float64Array(N), hy = new Float64Array(N), X = m.X, Y = m.Y;
  const loose = [];
  for (let i = 0; i < N; i++) {
    const c = cl[i];
    if (c < 0) { loose.push(i); continue; }
    const ro = K * 0.8 * Math.sqrt(m.own[c]) + 8, a = rnd() * TAU, r = ro * Math.sqrt(rnd());
    X[i] = cx[c] + Math.cos(a) * r; Y[i] = cy[c] + Math.sin(a) * r; hx[i] = cx[c]; hy[i] = cy[c];
  }
  if (loose.length) {            // outer band(s): evenly spread round the galaxy
    const R = Math.max(outer + 110, HUB_CLEAR + 60), S = K * 1.6;
    const nb = Math.max(1, Math.ceil((loose.length * S) / (TAU * R))), per = Math.ceil(loose.length / nb);
    loose.forEach((i, j) => {
      const band = j % nb, a = (TAU * Math.floor(j / nb)) / per + band * 0.6;
      X[i] = Math.cos(a) * (R + band * S); Y[i] = Math.sin(a) * (R + band * S); hx[i] = X[i]; hy[i] = Y[i];
    });
  }
  force(m, null, hx, hy, N > 3000 ? 70 : 150, 8, rnd);
}

// New notes only: each lands next to what it links to (or its section), then a short pass settles just those.
function layoutIncremental(m, known) {
  const { N, nC, cl, cP, X, Y } = m, rnd = seeded(4242);
  const sx = new Float64Array(nC), sy = new Float64Array(nC), sn = new Int32Array(nC);
  let maxR = 0;
  for (let i = 0; i < N; i++) {
    if (!known[i]) continue;
    maxR = Math.max(maxR, Math.hypot(X[i], Y[i]));
    for (let c = cl[i], g = 0; c >= 0 && g < 9; c = cP[c], g++) { sx[c] += X[i]; sy[c] += Y[i]; sn[c]++; }
  }
  const movable = new Uint8Array(N), hx = new Float64Array(N), hy = new Float64Array(N);
  let fresh = 0;
  for (let i = 0; i < N; i++) {
    if (known[i]) {
      const c = cl[i]; hx[i] = c >= 0 && sn[c] ? sx[c] / sn[c] : X[i]; hy[i] = c >= 0 && sn[c] ? sy[c] / sn[c] : Y[i];
      continue;
    }
    fresh++;
    const h = hash(m.ids[i]), ja = ((h % 1000) / 1000) * TAU, jr = 18 + ((h >>> 10) % 22);
    let x = 0, y = 0, n = 0;
    for (let p = m.nbrStart[i]; p < m.nbrStart[i + 1]; p++) { const j = m.nbr[p]; if (known[j]) { x += X[j]; y += Y[j]; n++; } }
    if (n) { x /= n; y /= n; }
    else {
      let c = cl[i]; while (c >= 0 && !sn[c]) c = cP[c];
      if (c >= 0) { x = sx[c] / sn[c]; y = sy[c] / sn[c]; }
      else { const r = maxR + 100; x = Math.cos(ja) * r; y = Math.sin(ja) * r; }
    }
    X[i] = x + Math.cos(ja) * jr; Y[i] = y + Math.sin(ja) * jr; hx[i] = X[i]; hy[i] = Y[i];
    movable[i] = 1; known[i] = 1;            // later new notes may use this one as an anchor
  }
  if (fresh) force(m, movable, hx, hy, Math.min(150, 50 + fresh * 2), 4, rnd);
}

// The force pass (the spike's, with a "movable" mask so old notes can stay put).
function force(m, movable, hx, hy, iterations, temp0, rnd) {
  const { N, E, ea, eb, cl, X, Y } = m, R = K * 3;
  const DX = new Float64Array(N), DY = new Float64Array(N), cellOf = new Int32Array(N), order = new Int32Array(N);
  const cellStart = new Int32Array(4 * N + 80);
  for (let it = 0; it < iterations; it++) {
    const temp = temp0 * (1 - it / iterations) + 0.3;
    DX.fill(0); DY.fill(0);
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < N; i++) { if (X[i] < x0) x0 = X[i]; if (X[i] > x1) x1 = X[i]; if (Y[i] < y0) y0 = Y[i]; if (Y[i] > y1) y1 = Y[i]; }
    let cell = R;
    while (((x1 - x0) / cell + 2) * ((y1 - y0) / cell + 2) > 4 * N + 16) cell *= 1.5;
    const gw = Math.floor((x1 - x0) / cell) + 1, gh = Math.floor((y1 - y0) / cell) + 1;
    cellStart.fill(0, 0, gw * gh + 1);
    for (let i = 0; i < N; i++) { cellOf[i] = Math.floor((Y[i] - y0) / cell) * gw + Math.floor((X[i] - x0) / cell); cellStart[cellOf[i] + 1]++; }
    for (let c = 0; c < gw * gh; c++) cellStart[c + 1] += cellStart[c];
    const put = cellStart.slice(0, gw * gh);
    for (let i = 0; i < N; i++) order[put[cellOf[i]]++] = i;
    for (let i = 0; i < N; i++) {                                 // push apart: only the 3x3 cells round each note
      const cx = Math.floor((X[i] - x0) / cell), cy = Math.floor((Y[i] - y0) / cell);
      for (let yy = Math.max(0, cy - 1); yy <= Math.min(gh - 1, cy + 1); yy++) {
        for (let xx = Math.max(0, cx - 1); xx <= Math.min(gw - 1, cx + 1); xx++) {
          const c = yy * gw + xx;
          for (let p = cellStart[c]; p < cellStart[c + 1]; p++) {
            const j = order[p];
            if (j <= i) continue;
            let dx = X[i] - X[j], dy = Y[i] - Y[j], d2 = dx * dx + dy * dy;
            if (d2 > R * R) continue;
            if (d2 < 0.01) { dx = rnd() - 0.5; dy = rnd() - 0.5; d2 = dx * dx + dy * dy + 0.01; }
            const f = (K * K) / d2 * 0.5;
            DX[i] += dx * f; DY[i] += dy * f; DX[j] -= dx * f; DY[j] -= dy * f;
          }
        }
      }
    }
    for (let e = 0; e < E; e++) {                                 // springs: links pull their ends together (weaker across sections)
      const a = ea[e], b = eb[e], dx = X[b] - X[a], dy = Y[b] - Y[a];
      const d = Math.sqrt(dx * dx + dy * dy) + 0.01, same = cl[a] >= 0 && cl[a] === cl[b];
      const f = (d - K) * (same ? 0.04 : 0.005) / d;
      DX[a] += dx * f; DY[a] += dy * f; DX[b] -= dx * f; DY[b] -= dy * f;
    }
    for (let i = 0; i < N; i++) {                                 // home pull + keep the hub clear
      DX[i] += (hx[i] - X[i]) * 0.02; DY[i] += (hy[i] - Y[i]) * 0.02;
      const r = Math.hypot(X[i], Y[i]) + 0.01;
      if (r < HUB_CLEAR) { DX[i] += X[i] / r * (HUB_CLEAR - r) * 0.2; DY[i] += Y[i] / r * (HUB_CLEAR - r) * 0.2; }
    }
    for (let i = 0; i < N; i++) {
      if (movable && !movable[i]) continue;
      const mag = Math.hypot(DX[i], DY[i]), s = mag > temp ? temp / mag : 1;
      X[i] += DX[i] * s; Y[i] += DY[i] * s;
    }
  }
}

// Where each section's notes are (bounding box, centre), the orbit rings, and the hit-test grid.
function computeGeo(m) {
  const { N, nC, cl, cP, X, Y } = m;
  m.bx0 = new Float64Array(nC).fill(Infinity); m.by0 = new Float64Array(nC).fill(Infinity);
  m.bx1 = new Float64Array(nC).fill(-Infinity); m.by1 = new Float64Array(nC).fill(-Infinity);
  const sx = new Float64Array(nC), sy = new Float64Array(nC), sn = new Int32Array(nC);
  const looseR = [];
  for (let i = 0; i < N; i++) {
    if (cl[i] < 0) { looseR.push(Math.hypot(X[i], Y[i])); continue; }
    for (let c = cl[i], g = 0; c >= 0 && g < 9; c = cP[c], g++) {
      if (X[i] < m.bx0[c]) m.bx0[c] = X[i]; if (X[i] > m.bx1[c]) m.bx1[c] = X[i];
      if (Y[i] < m.by0[c]) m.by0[c] = Y[i]; if (Y[i] > m.by1[c]) m.by1[c] = Y[i];
      sx[c] += X[i]; sy[c] += Y[i]; sn[c]++;
    }
  }
  const radii = [];
  for (let c = 0; c < nC; c++) if (cP[c] < 0 && sn[c]) radii.push(Math.hypot(sx[c] / sn[c], sy[c] / sn[c]));
  m.looseR = 0;
  if (looseR.length > 1 && nC) { looseR.sort((a, b) => a - b); m.looseR = looseR[looseR.length >> 1]; radii.push(m.looseR); }
  radii.sort((a, b) => a - b);
  const rings = []; let acc = 0, cnt = 0;
  for (const r of radii) {
    if (cnt && r - acc / cnt > 45) { rings.push(acc / cnt); acc = 0; cnt = 0; }
    acc += r; cnt++;
  }
  if (cnt) rings.push(acc / cnt);
  m.rings = Float64Array.from(rings);
  m.arcs = new Float64Array(rings.length * 6);      // three short bright arcs per ring: start angle, length
  rings.forEach((r, k) => { const rnd = seeded(31 * k + 5), o = rnd() * TAU; for (let j = 0; j < 3; j++) { m.arcs[k * 6 + j * 2] = o + (TAU * j) / 3 + rnd() * 0.8; m.arcs[k * 6 + j * 2 + 1] = 0.12 + rnd() * 0.2; } });
  // bounding box of everything + the hit-test grid (uniform cells, notes listed per cell: CSR layout)
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (let i = 0; i < N; i++) { if (X[i] < x0) x0 = X[i]; if (X[i] > x1) x1 = X[i]; if (Y[i] < y0) y0 = Y[i]; if (Y[i] > y1) y1 = Y[i]; }
  if (!N) { x0 = y0 = -1; x1 = y1 = 1; }
  m.x0 = x0; m.y0 = y0; m.x1 = x1; m.y1 = y1;
  let cell = 40;
  while (((x1 - x0) / cell + 2) * ((y1 - y0) / cell + 2) > 4 * N + 64) cell *= 1.5;
  const gc = Math.floor((x1 - x0) / cell) + 1, gr = Math.floor((y1 - y0) / cell) + 1;
  m.gCell = cell; m.gCols = gc; m.gRows = gr;
  const start = new Int32Array(gc * gr + 1), of = new Int32Array(N);
  for (let i = 0; i < N; i++) { of[i] = Math.floor((Y[i] - y0) / cell) * gc + Math.floor((X[i] - x0) / cell); start[of[i] + 1]++; }
  for (let c = 0; c < gc * gr; c++) start[c + 1] += start[c];
  const put = start.slice(0, gc * gr); m.gItems = new Int32Array(N);
  for (let i = 0; i < N; i++) m.gItems[put[of[i]]++] = i;
  m.gStart = start;
}

// ------------------------------------------------------------------------------------------ 3. the renderer
function create(canvas, opts) {
  opts = opts || {};
  const REDUCED = !!opts.reduced, BREATHE = !!opts.breathe && !REDUCED, SWIRL = !REDUCED;
  // The black hole at the centre: particles of a tilted disc on circular orbits; inner ones go round faster
  // (Kepler: angular speed ~ r^-1.5). Radius in horizons, start angle, speed (rad/s), brightness.
  const bh = (() => {
    let s = 4242; const rnd = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
    const r = new Float32Array(BH_N), a = new Float32Array(BH_N), w = new Float32Array(BH_N), b = new Float32Array(BH_N);
    for (let i = 0; i < BH_N; i++) {
      r[i] = 1.35 + 2.05 * Math.pow(rnd(), 1.6); a[i] = rnd() * TAU; w[i] = 0.55 * Math.pow(r[i] / 1.35, -1.5);
      b[i] = Math.pow(1 - (r[i] - 1.35) / 2.05, 1.4) * (0.55 + 0.45 * rnd());
    }
    return { r, a, w, b };
  })();
  const ctx = canvas.getContext("2d");
  let m = buildModel([], [], [], opts), stash = new Map();
  let w = 0, h = 0, dpr = 1, cam = { x: 0, y: 0, k: 0.5 }, tgt = { x: 0, y: 0, k: 0.5 }, fitted = false;
  let nst = new Uint8Array(0), est = new Uint8Array(0);       // note state: 0 normal 1 faded 2 neighbour 3 lit 4 selected; edge: 0 normal 1 faded 2 lit 3 neighbour
  let hl = { fade: false, sel: -1 }, hover = -1, lists = { neigh: [], lit: [] }, score = new Float32Array(0);
  let pv = { x: 0, y: 0 }, pointers = new Map(), pinch = null, pulseIds = [], pulseAt = 0, pending = false, last = null, hubTimer = null, drag = null, lastView = "";
  let labelBoxes = new Float64Array(0), labelCid = new Int32Array(0), nLabelBoxes = 0;
  const widthCache = new Map(), upperWidth = new Map(), boxes = makeBoxes();
  // ---- shapes (13d): the same dots morph into a 3D form. P = each note's point in the form (unit space), projected
  // every frame with the current rotation + perspective; VX/VY = where each dot is drawn (galaxy -> form blend);
  // VZ = its depth (0 far .. 1 near), which sets brightness and size. Dust = decorative points of the form.
  let shapeName = null, shape = null, form = 0, formFrom = 0, formTo = 0, formAt = 0, SR = 300, disp = false;
  let rot = { y: 1.35, p: -0.12 }, rotV = 0, spinTimer = null, rotating = false;   // starts nearly side-on: reads best as a brain
  let VX = new Float64Array(0), VY = new Float64Array(0), VZ = new Float32Array(0), stagger = new Float32Array(0);
  let DX = new Float32Array(0), DY = new Float32Array(0), DZ = new Float32Array(0), LX = new Float64Array(0), LY = new Float64Array(0);
  // The 3D galaxy: notes keep their flat layout (m.X, m.Y) plus a small height; each frame they are turned (yaw),
  // tilted and put in perspective around the point at the middle of the window (cam.x, cam.y). GX/GY are in the
  // same units as m.X, so the rest of the drawing (X * k + ox) needs no change. GS: perspective scale, GZ: depth 0-1.
  let drawMs = 0, drawn = 0;                           // average time to draw a frame (see swirlDelay), frames drawn
  const NAV = root.navigator || {}, MEM = NAV.deviceMemory || 0, CORES = NAV.hardwareConcurrency || 0;
  let gv = { yaw: 0, tilt: opts.tilt == null ? TILT0 : +opts.tilt }, gvT = { ...gv }, yawV = 0, gc = null, hzM = null;
  let GX = new Float64Array(0), GY = new Float64Array(0), GS = new Float32Array(0), GZ = new Float32Array(0), HZ = new Float32Array(0);
  let tween = null, tweenOk = false, PB = new Float32Array(0);   // gliding between two versions of one form (TWEEN_MS)
  const TWEEN_MS = 800;
  const MORPH_MS = 1100, PERSP = 3, SPIN = 0.00008;                 // spin: radians per ms (~one turn in 80 s)

  // ---- data
  function setData(notes, edges, clusters, o) {
    const keep = !!(o && o.keepPositions);
    const prev = new Map(stash); stash = new Map();
    const oldUpd = new Map();
    if (keep) for (let i = 0; i < m.N; i++) { prev.set(m.ids[i], [m.X[i], m.Y[i]]); oldUpd.set(m.ids[i], m.upd[i]); }
    m = buildModel(notes, edges, clusters, opts);
    layoutModel(m, keep ? prev : null);
    nst = new Uint8Array(m.N); est = new Uint8Array(m.E); score = new Float32Array(m.N);
    VX = new Float64Array(m.N); VY = new Float64Array(m.N); VZ = new Float32Array(m.N); stagger = new Float32Array(m.N);
    for (let i = 0; i < m.N; i++) stagger[i] = (hash(m.ids[i]) % 997) / 997;
    if (shapeName) buildShape();
    hover = -1; hl = { fade: false, sel: -1 }; lists = { neigh: [], lit: [] };
    pulseIds = []; nLabelBoxes = 0; pv = { x: 0, y: 0 };
    if (widthCache.size > 4 * m.N + 1000) widthCache.clear();
    if (upperWidth.size > 4 * m.N + 1000) upperWidth.clear();
    const added = [], changed = [];
    if (keep && oldUpd.size) for (let i = 0; i < m.N; i++) {
      if (!oldUpd.has(m.ids[i])) { added.push(m.ids[i]); changed.push(m.ids[i]); }
      else if (oldUpd.get(m.ids[i]) !== m.upd[i]) changed.push(m.ids[i]);
    }
    if (!keep || !fitted) fit(null, false);
    invalidate();
    return { added, changed };
  }

  // ---- shapes
  function buildShape() {
    const N = m.N, group = new Int32Array(N), stub = new Uint8Array(N), age = new Float32Array(N);
    for (let i = 0; i < N; i++) {
      let c = m.cl[i];
      for (let g = 0; c >= 0 && m.cP[c] >= 0 && g < 9; g++) c = m.cP[c];   // its top-level section
      group[i] = c; stub[i] = m.flag[i] & 1;
    }
    const order = Array.from({ length: N }, (_, i) => i).sort((a, b) => m.upd[b] - m.upd[a]);
    order.forEach((i, r) => { age[i] = N > 1 ? r / (N - 1) : 0; });
    const center = hl.sel >= 0 && hl.sel < N ? hl.sel : -1, old = shape && shape.name === shapeName && shape.P.length === 3 * N ? shape.P : null;
    shape = root.Shapes.build(shapeName, { N, group, stub, age, created: m.cre, names: m.cName, nbrStart: m.nbrStart, nbr: m.nbr, center, seed: 7 });
    shape.name = shapeName;
    // a rebuilt form of the same kind (the burst, re-centred on a newly picked note) glides from the old points
    tween = old && tweenOk ? { from: old, at: performance.now() } : null; tweenOk = false;
    PB = new Float32Array(3 * N);
    LX = new Float64Array(shape.labels ? shape.labels.length : 0); LY = new Float64Array(LX.length);
    DX = new Float32Array(shape.nDust); DY = new Float32Array(shape.nDust); DZ = new Float32Array(shape.nDust);
    let r = 0;                                                         // the form is about as big as the galaxy
    for (let i = 0; i < N; i++) { const d = Math.hypot(m.X[i], m.Y[i]); if (d > r) r = d; }
    SR = Math.max(160, r * 0.62);
  }
  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  // ---- the 3D galaxy camera
  const angles = (cm) => ({ F: PERSP_G * Math.max(w, h, 1) / (cm || cam).k, cy: Math.cos(gv.yaw), sy: Math.sin(gv.yaw), ct: Math.cos(gv.tilt), st: Math.sin(gv.tilt) });
  // a point of the galaxy (x, y on its plane, z its height) -> [display x, display y, perspective scale, depth]
  function g3(x, y, z, c, out) {
    const X0 = x - cam.x, Y0 = y - cam.y, xr = X0 * c.cy - Y0 * c.sy, yr = X0 * c.sy + Y0 * c.cy;
    const d = yr * c.st + z * c.ct, s = c.F / Math.max(c.F * 0.12, c.F - d);
    out[0] = cam.x + xr * s; out[1] = cam.y + (yr * c.ct - z * c.st) * s; out[2] = s; out[3] = d;
    return out;
  }
  // the reverse, for the plane: which point of the galaxy is under this pixel? (where the eye's ray meets the plane;
  // pixels above the horizon get the farthest point instead)
  function unproject(sx, sy, cm) {
    const c = angles(cm), k = cm.k, xs = (sx - w / 2) / k, ys = (sy - h / 2) / k;
    const yr = ys * c.F / Math.max(c.F * 0.05, c.F * c.ct + ys * c.st), s = c.F / (c.F - yr * c.st), xr = xs / s;
    return [cm.x + xr * c.cy + yr * c.sy, cm.y - xr * c.sy + yr * c.cy];
  }
  // move the view so the galaxy point under pixel (ax, ay) (default: the middle of the window) slides by (dx, dy)
  // pixels: the point you grab stays under your pointer. Done twice, since moving changes the perspective a bit.
  function panBy(dx, dy, ax, ay) {
    if (ax === undefined) { ax = w / 2; ay = h / 2; }
    const goal = unproject(ax, ay, cam);
    for (let it = 0; it < 2; it++) {
      const now = unproject(ax + dx, ay + dy, cam), ex = goal[0] - now[0], ey = goal[1] - now[1];
      cam.x += ex; cam.y += ey; tgt.x += ex; tgt.y += ey;
    }
  }
  function projectGalaxy() {
    const N = m.N;
    if (hzM !== m || GX.length !== N) {               // heights: fixed per note (from its id), so nothing jumps
      hzM = m; GX = new Float64Array(N); GY = new Float64Array(N); GS = new Float32Array(N); GZ = new Float32Array(N); HZ = new Float32Array(N);
      for (let i = 0; i < N; i++) HZ[i] = ((hash(m.ids[i]) % 1000) / 1000 - 0.5) * 2;
    }
    const c = (gc = angles()), o = [0, 0, 0, 0];
    for (let i = 0; i < N; i++) {
      const r = Math.hypot(m.X[i], m.Y[i]), z = HZ[i] * (8 + 38 * Math.exp(-(r * r) / (320 * 320)));   // thicker in the middle
      g3(m.X[i], m.Y[i], z, c, o);
      GX[i] = o[0]; GY[i] = o[1]; GS[i] = o[2]; GZ[i] = Math.min(1, Math.max(0, 0.5 + (o[3] / c.F) * 2.2));
    }
  }
  const turned = () => { const y = ((gv.yaw % TAU) + TAU) % TAU; return Math.min(y, TAU - y) > 0.01 || Math.abs(gv.tilt - TILT0) > 0.01; };   // (whole turns don't count)
  function resetAngle(animate) {
    gvT = { yaw: Math.round(gv.yaw / TAU) * TAU, tilt: TILT0 }; yawV = 0;   // the nearest whole turn: no long spin back
    if (animate === false || REDUCED) gv = { ...gvT };
    invalidate();
  }
  // Project the form with the current rotation (turn about the vertical axis, then tilt) and perspective, and blend
  // each note from its galaxy position. Each note starts a little later than the last (stagger), so the morph flows.
  // A shape may also animate its points (deform: the jellyfish pulses, the wave breathes), from the time t.
  function updateDisplay(now) {
    disp = !!shape && form > 0;
    if (!disp) return;
    const cy = Math.cos(rot.y), sy = Math.sin(rot.y), cp = Math.cos(rot.p), sp = Math.sin(rot.p);
    let P = shape.P;
    if (tween) {
      const e = ease(Math.min(1, ((now || performance.now()) - tween.at) / TWEEN_MS));
      for (let q = 0; q < P.length; q++) PB[q] = tween.from[q] + (shape.P[q] - tween.from[q]) * e;
      P = PB;
      if (e >= 1) tween = null;
    }
    const def = shape.deform, t = REDUCED ? 0 : (now || 0) / 1000, d3 = [0, 0, 0];
    let part = null, param = null;
    const proj = (A, j, out) => {
      let x = A[3 * j], y = A[3 * j + 1], z = A[3 * j + 2];
      if (def && part) { d3[0] = x; d3[1] = y; d3[2] = z; def(t, part[j], param[j], d3); x = d3[0]; y = d3[1]; z = d3[2]; }
      const x1 = x * cy + z * sy, z1 = -x * sy + z * cy, y2 = y * cp - z1 * sp, z2 = y * sp + z1 * cp;
      const s = PERSP / (PERSP - z2);
      out[0] = x1 * s * SR; out[1] = y2 * s * SR; out[2] = Math.min(1, Math.max(0, (z2 + 1) / 2));
    };
    const o = [0, 0, 0];
    part = shape.partP; param = shape.paramP;
    for (let i = 0; i < m.N; i++) {
      proj(P, i, o);
      const e = ease(Math.min(1, Math.max(0, (form - stagger[i] * 0.35) / 0.65)));
      VX[i] = GX[i] + (o[0] - GX[i]) * e; VY[i] = GY[i] + (o[1] - GY[i]) * e; VZ[i] = GZ[i] + (o[2] - GZ[i]) * e;
    }
    part = shape.partD; param = shape.paramD;
    for (let j = 0; j < shape.nDust; j++) { proj(shape.dust, j, o); DX[j] = o[0]; DY[j] = o[1]; DZ[j] = o[2]; }
    part = null;
    if (shape.labels) shape.labels.forEach((l, q) => { proj([l.x, l.y, l.z], 0, o); LX[q] = o[0]; LY[q] = o[1]; });
  }
  function cameraToShape(animate) {
    const t = fitBox(-SR * 1.15, -SR * 1.15, SR * 1.15, SR * 1.15, 40);
    tgt = t;
    if (!animate || REDUCED || !w) cam = { ...t };
    invalidate();
  }
  function setShape(name, o) {
    o = o || {};
    const animate = o.animate !== false && !REDUCED;
    if (name && !(root.Shapes && root.Shapes.names.includes(name))) name = null;
    if (name) {
      if (name !== shapeName || !shape) {
        shapeName = name; buildShape();
        if (shape.view) { rot = { y: shape.view.y, p: shape.view.p }; rotV = 0; }   // each form has its best first angle
      }
      formFrom = form; formTo = 1; formAt = animate ? performance.now() : 0;
      if (!animate) form = 1;
      cameraToShape(animate);
    } else if (shapeName) {
      formFrom = form; formTo = 0; formAt = animate ? performance.now() : 0;
      if (!animate) { form = 0; shapeName = null; shape = null; }
      fit(null, animate);
    }
    invalidate();
  }
  function setForm(v) {
    if (!shapeName) return;
    formAt = 0; form = formTo = Math.min(1, Math.max(0, +v || 0));
    invalidate();
  }
  const getShape = () => ({ name: shapeName, form });
  function getPositions() {
    const out = {};
    for (let i = 0; i < m.N; i++) out[m.ids[i]] = { x: m.X[i], y: m.Y[i] };
    return out;
  }
  function setPositions(obj) {
    let moved = false;
    for (const id in obj) {
      const i = m.idx.get(id), p = obj[id];
      if (i === undefined) stash.set(id, [p.x, p.y]);
      else { m.X[i] = p.x; m.Y[i] = p.y; moved = true; }
    }
    if (moved) { computeGeo(m); invalidate(); }
  }

  // ---- highlight: which notes are lit / faded / selected
  function highlight(o) {
    o = o || {};
    const lit = o.lit || null, show = o.show || null, N = m.N;
    const fade = !!(lit || show || (o.pairs && o.pairs.length));
    const sel = o.selected != null && m.idx.has(o.selected) ? m.idx.get(o.selected) : -1;
    nst.fill(fade ? 1 : 0); est.fill(fade ? 1 : 0);
    const litIdx = new Uint8Array(N), showIdx = new Uint8Array(N);
    if (lit) for (let i = 0; i < N; i++) if (lit.has(m.ids[i])) { litIdx[i] = 1; nst[i] = 3; }
    if (show) for (let i = 0; i < N; i++) if (show.has(m.ids[i])) { showIdx[i] = 1; if (!litIdx[i]) nst[i] = 0; }
    const pairKeys = new Set();
    for (const pr of o.pairs || []) {
      const a = m.idx.get(pr[0]), b = m.idx.get(pr[1]);
      if (a === undefined || b === undefined) continue;
      if (nst[a] === 1) nst[a] = 0;
      if (nst[b] === 1) nst[b] = 0;
      pairKeys.add(Math.min(a, b) * N + Math.max(a, b));
    }
    for (let e = 0; e < m.E; e++) {
      const a = m.ea[e], b = m.eb[e];
      if (litIdx[a] && litIdx[b]) est[e] = 2;
      else if (showIdx[a] && showIdx[b]) est[e] = 0;
      else if (pairKeys.has(Math.min(a, b) * N + Math.max(a, b))) est[e] = 2;
    }
    lists = { neigh: [], lit: [] };
    if (sel >= 0) {
      for (let p = m.nbrStart[sel]; p < m.nbrStart[sel + 1]; p++) { const j = m.nbr[p]; if (nst[j] !== 3) nst[j] = 2; lists.neigh.push(j); }
      for (let e = 0; e < m.E; e++) if ((m.ea[e] === sel || m.eb[e] === sel) && est[e] !== 2) est[e] = 3;
      nst[sel] = 4;
    }
    for (let i = 0; i < N; i++) if (nst[i] === 3) lists.lit.push(i);
    const moved = sel !== hl.sel;
    hl = { fade, sel };
    if (moved && shapeName === "burst" && sel >= 0 && shape && shape.center !== sel) { tweenOk = !REDUCED; buildShape(); }   // burst from the new note
    invalidate();
  }

  // ---- camera
  function fitBox(x0, y0, x1, y1, pad) {
    pad = Math.max(0, Math.min(pad, w / 4, h / 4));
    const bw = Math.max(1, x1 - x0), bh = Math.max(1, y1 - y0);
    const k = Math.min(KFIT_MAX, Math.max(KMIN, Math.min((w - 2 * pad) / bw, (h - 2 * pad) / bh)));
    return { x: (x0 + x1) / 2, y: (y0 + y1) / 2, k: w > 0 && h > 0 ? k : tgt.k };
  }
  function fit(ids, animate, o) {
    o = o || {};
    if (shapeName && formTo > 0) { if (!ids) cameraToShape(animate); return; }   // a form stays framed: it turns, so don't chase a dot
    const pad = o.pad == null ? 70 : o.pad;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity, n = 0;
    const add = (i) => { n++; if (m.X[i] < x0) x0 = m.X[i]; if (m.X[i] > x1) x1 = m.X[i]; if (m.Y[i] < y0) y0 = m.Y[i]; if (m.Y[i] > y1) y1 = m.Y[i]; };
    if (ids) {
      const seen = new Set();
      for (const id of ids) {
        const i = m.idx.get(id);
        if (i === undefined) continue;
        seen.add(i);
        if (o.neighbors) for (let p = m.nbrStart[i]; p < m.nbrStart[i + 1]; p++) seen.add(m.nbr[p]);
      }
      seen.forEach(add);
      if (!n) return;
    } else {
      for (let i = 0; i < m.N; i++) add(i);
      if (x0 > -HUB_R) x0 = -HUB_R; if (x1 < HUB_R) x1 = HUB_R; if (y0 > -HUB_R) y0 = -HUB_R; if (y1 < HUB_R) y1 = HUB_R;
    }
    const my = (y0 + y1) / 2, sq = Math.max(0.3, Math.cos(gv.tilt)) * 1.15;   // tilted, it looks shorter (and the near side bigger)
    const t = fitBox(x0, my - (my - y0) * sq, x1, my + (y1 - my) * sq, pad);
    t.y = my;
    tgt = t;
    if (!animate || REDUCED || !fitted || !w) cam = { x: t.x, y: t.y, k: t.k };
    if (!ids && w) fitted = true;
    invalidate();
  }
  function centerOn(id, animate) {
    if (shapeName && formTo > 0) return;
    const i = m.idx.get(id);
    if (i === undefined) return;
    tgt = { x: m.X[i], y: m.Y[i], k: tgt.k };
    if (animate === false || REDUCED) cam = { ...tgt };
    invalidate();
  }
  function zoomAt(f, sx, sy) {
    const k2 = Math.min(KMAX, Math.max(KMIN, tgt.k * f));
    const [px, py] = unproject(sx, sy, tgt);          // the point under the cursor stays under it
    tgt = { k: k2, x: px - (px - tgt.x) * tgt.k / k2, y: py - (py - tgt.y) * tgt.k / k2 };
    if (REDUCED) cam = { ...tgt };
    invalidate();
  }
  const zoomBy = (f) => zoomAt(f, w / 2, h / 2);
  // where the hub is on screen (the starfield follows it), the zoom and the angle
  const getView = () => { const o = g3(0, 0, 0, angles(), [0, 0, 0, 0]); return { x: w / 2 + (o[0] - cam.x) * cam.k, y: h / 2 + (o[1] - cam.y) * cam.k, zoom: cam.k, yaw: gv.yaw, tilt: gv.tilt }; };
  function screenOf(id) {                               // a note's place on screen right now
    const i = m.idx.get(id);
    if (i === undefined) return null;
    projectGalaxy(); updateDisplay(performance.now());
    const X = disp ? VX : GX, Y = disp ? VY : GY;
    return { x: w / 2 + (X[i] - cam.x) * cam.k, y: h / 2 + (Y[i] - cam.y) * cam.k };
  }
  function pulse(ids) {
    if (REDUCED || !ids || !ids.length) return;
    pulseIds = ids.map((id) => m.idx.get(id)).filter((i) => i !== undefined);
    pulseAt = performance.now(); invalidate();
  }

  // ---- hit testing: only the grid cells near the pointer are looked at
  const dotScale = (k) => Math.min(3.2, Math.max(0.5, 0.95 * Math.sqrt(k)));
  function hitNote(sx, sy) {
    if (!m.N) return -1;
    // dots are projected (3D) and move as it turns, so just look at all of them (a few thousand checks: instant)
    if (!disp) projectGalaxy();
    const k = cam.k, ox = w / 2 - cam.x * k, oy = h / 2 - cam.y * k, X = disp ? VX : GX, Y = disp ? VY : GY, Z = disp ? VZ : GZ;
    let best = -1, bz = -1, bd = Infinity;
    for (let i = 0; i < m.N; i++) {
      const dx = X[i] * k + ox - sx, dy = Y[i] * k + oy - sy, r = Math.max(7, m.size[i] * dotScale(k) * (disp ? 1 : GS[i])), d = dx * dx + dy * dy;
      if (d > r * r) continue;
      if (disp ? Z[i] > bz : d < bd) { bz = Z[i]; bd = d; best = i; }   // a form: the nearest to the viewer; the galaxy: to the pointer
    }
    return best;
  }
  function hitLabel(sx, sy) {
    for (let b = 0; b < nLabelBoxes; b++) {
      if (sx >= labelBoxes[4 * b] && sx <= labelBoxes[4 * b + 2] && sy >= labelBoxes[4 * b + 1] && sy <= labelBoxes[4 * b + 3]) return labelCid[b];
    }
    return -1;
  }

  // ---- drawing
  function labelText(s) {
    let c = widthCache.get(s);
    if (!c) {
      let t = s, tw = ctx.measureText(t).width;
      if (tw > 160) { t = t.slice(0, Math.max(3, Math.floor(t.length * 150 / tw))).trimEnd() + "…"; tw = ctx.measureText(t).width; }
      c = { t, w: tw }; widthCache.set(s, c);
    }
    return c;
  }
  function draw(now) {
    const k = cam.k, hw = w / 2, hh = h / 2, ox = hw - cam.x * k, oy = hh - cam.y * k;
    projectGalaxy(); updateDisplay(now);
    const { N, E, ea, eb } = m, X = disp ? VX : GX, Y = disp ? VY : GY, gal = 1 - form;   // gal: how much galaxy is left
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.lineCap = "round";
    const dim = hl.fade ? 0.55 : 1;

    // orbit rings: faint circles round the hub (tilted, they become ellipses), with a few short brighter arcs
    const o4 = [0, 0, 0, 0], hub = g3(0, 0, 0, gc, [0, 0, 0, 0]), hx = hub[0] * k + ox, hy = hub[1] * k + oy;
    const arcTo = (rr, a0, a1) => {                      // a ring (or part of one) in the galaxy plane, as short segments
      const n = Math.max(6, Math.ceil(Math.abs(a1 - a0) / TAU * 96));
      for (let q = 0; q <= n; q++) {
        const a = a0 + (a1 - a0) * q / n; g3(Math.cos(a) * rr, Math.sin(a) * rr, 0, gc, o4);
        const px = o4[0] * k + ox, py = o4[1] * k + oy;
        if (q) ctx.lineTo(px, py); else ctx.moveTo(px, py);
      }
    };
    const dHalf = Math.hypot(w, h) / 2, dHub = Math.hypot(hx - hw, hy - hh), flat = gv.tilt < 0.02;
    const ringOn = (rr, min) => rr * k >= min && (!flat || (rr * k > dHub - dHalf && rr * k < dHub + dHalf));   // flat: only rings through the window
    ctx.globalAlpha = gal;                               // rings and hub fade out as a form appears
    ctx.lineWidth = 1; ctx.strokeStyle = "rgba(255,255,255,0.06)"; ctx.beginPath();
    for (let r = 0; r < m.rings.length; r++) if (ringOn(m.rings[r], 2)) arcTo(m.rings[r], 0, TAU);
    ctx.stroke();
    ctx.lineWidth = 1.6; ctx.strokeStyle = "rgba(255,255,255," + (0.2 * dim).toFixed(3) + ")"; ctx.beginPath();
    for (let r = 0; r < m.rings.length; r++) {
      if (!ringOn(m.rings[r], 6)) continue;
      for (let j = 0; j < 3; j++) { const a = m.arcs[r * 6 + j * 2]; arcTo(m.rings[r], a, a + m.arcs[r * 6 + j * 2 + 1]); }
    }
    ctx.stroke();

    // the hub: a black hole (see drawBlackHole)
    if (gal > 0) drawBlackHole(hx, hy, k * hub[2], now, gal * (hl.fade ? 0.5 : 1));
    ctx.globalAlpha = 1;
    // a form's dust: tiny squares. Brighter on the surface and at the front, dim inside and at the back (depth
    // fog), so the outline and folds stand out while the inside still reads as full. Then a faint web between them.
    if (disp) {
      ctx.fillStyle = "#ffffff";
      if (form > 0.35) ctx.globalCompositeOperation = "lighter";   // dust adds up too: dense surfaces shine
      const surf = shape.surf, L = shape.links;
      if (L && L.length) {
        ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 0.6;
        for (const [lo, hi, a] of [[0, 0.55, 0.045], [0.55, 1.01, 0.1]]) {
          ctx.globalAlpha = a * form; ctx.beginPath();
          for (let q = 0; q < L.length; q += 2) {
            const i = L[q], j = L[q + 1], z = (DZ[i] + DZ[j]) / 2;
            if (z < lo || z >= hi) continue;
            ctx.moveTo(DX[i] * k + ox, DY[i] * k + oy); ctx.lineTo(DX[j] * k + ox, DY[j] * k + oy);
          }
          ctx.stroke();
        }
      }
      const dk = form > 0.35 ? 0.7 : 1;                    // added light: a little less of each, or it washes out to white
      for (const [lo, hi, a, s, onSurf] of [[0, 0.45, 0.07, 0.8, 0], [0.45, 0.72, 0.13, 0.9, 0], [0.72, 1.01, 0.22, 1, 0],
                                            [0, 0.45, 0.22, 1, 1], [0.45, 0.72, 0.48, 1.25, 1], [0.72, 1.01, 0.85, 1.6, 1]]) {
        ctx.globalAlpha = a * form * dk; ctx.beginPath();
        for (let j = 0; j < DX.length; j++) {
          if (DZ[j] < lo || DZ[j] >= hi) continue;
          if (surf && surf[j] !== onSurf) continue;
          if (!surf && !onSurf) continue;
          const px = DX[j] * k + ox, py = DY[j] * k + oy;
          if (px < -2 || px > w + 2 || py < -2 || py > h + 2) continue;
          ctx.rect(px - s / 2, py - s / 2, s, s);
        }
        ctx.fill();
      }
      ctx.globalAlpha = 1; ctx.globalCompositeOperation = "source-over";
    }

    // links: five paths (one per style), each stroked once
    const P = [new Path2D(), new Path2D(), new Path2D(), new Path2D(), new Path2D()];   // faded, automatic, deliberate, neighbour, lit
    const longL = disp ? (0.45 * SR * k) ** 2 * form : Infinity;   // in a form, long links that cross it fade back
    for (let e = 0; e < E; e++) {
      const a = ea[e], b = eb[e], ax = X[a] * k + ox, ay = Y[a] * k + oy, bx = X[b] * k + ox, by = Y[b] * k + oy;
      if ((ax < 0 && bx < 0) || (ax > w && bx > w) || (ay < 0 && by < 0) || (ay > h && by > h)) continue;
      const s = est[e], far = s === 0 && (ax - bx) ** 2 + (ay - by) ** 2 > longL;
      const p = s === 1 || far ? P[0] : s === 2 ? P[4] : s === 3 ? P[3] : m.estrong[e] ? P[2] : P[1];
      p.moveTo(ax, ay); p.lineTo(bx, by);
    }
    const ea0 = Math.min(0.3, 0.09 + 0.04 * Math.max(0, Math.log2(k / 0.3)));
    const linkA = 1 - 0.45 * form;                       // links stay visible in a form: they are what makes it a network
    const style = (path, color, alpha, lw) => { ctx.strokeStyle = color; ctx.globalAlpha = alpha * (alpha >= 0.75 ? 1 : linkA); ctx.lineWidth = lw; ctx.stroke(path); };
    style(P[0], "#ffffff", 0.035 + 0.03 * form, 0.5);
    style(P[1], "#ffffff", ea0, 0.6);
    style(P[2], "#ffffff", Math.min(0.6, ea0 * 2.4), 1);
    style(P[3], ADJ, 0.75, 1.1);
    style(P[4], ACCENT, 0.9, 1.5);
    ctx.globalAlpha = 1;

    // fan-out from the selected note: hub -> note, note -> its neighbours
    const sel = hl.sel;
    if (sel >= 0) {
      const sx = X[sel] * k + ox, sy = Y[sel] * k + oy;
      ctx.lineWidth = 1; ctx.beginPath();
      if (gal > 0.5) { ctx.strokeStyle = "rgba(255,255,255,0.32)"; ctx.moveTo(hx, hy); ctx.lineTo(sx, sy); ctx.stroke(); }
      ctx.strokeStyle = "rgba(255,255,255,0.55)"; ctx.beginPath();
      for (const j of lists.neigh) { ctx.moveTo(sx, sy); ctx.lineTo(X[j] * k + ox, Y[j] * k + oy); }
      ctx.stroke();
    }

    // dots: their size (depth makes far ones smaller)
    const sc = dotScale(k);
    const rad = (i) => Math.max(0.8, m.size[i] * 0.5 * sc * (disp ? 0.65 + 0.6 * VZ[i] : Math.min(1.8, GS[i])));
    // Every dot glows (the galaxy and the forms alike): a soft halo with a bright core, in a richer version of its
    // colour, and light ADDS up ("lighter" blending), so dense places shine. No outline rings or hollow dots:
    // bridges and recalled notes just glow more, placeholders glow faint and pale. Far dots are dimmer.
    {
      ctx.globalCompositeOperation = "lighter";
      const litSet = new Set(lists.lit), bridgeSet = new Set(m.bridgeList);
      for (let i = 0; i < N; i++) {
        const px = X[i] * k + ox, py = Y[i] * k + oy;
        if (px < -40 || px > w + 40 || py < -40 || py > h + 40) continue;
        const stub = m.flag[i] & 1, lit = nst[i] === 2 || litSet.has(i), bridge = !stub && bridgeSet.has(i);
        const r = Math.max(0.9, rad(i)), depth = disp ? 0.3 + 0.7 * VZ[i] : 0.5 + 0.5 * GZ[i], dim = nst[i] === 1 ? 0.2 : 1;
        const color = lit ? "#ffffff" : stub ? "#cfd6ff" : m.colors[m.colIdx[i]];
        const R = r * (lit ? 6 : bridge ? 4.6 : stub ? 2.4 : 3.6);
        const spr = sprite(color);
        ctx.globalAlpha = depth * dim * (stub ? 0.4 : lit ? 1 : 0.75);
        if (spr) ctx.drawImage(spr, px - R, py - R, 2 * R, 2 * R);
        else { ctx.fillStyle = vivid(color); ctx.beginPath(); ctx.arc(px, py, R * 0.5, 0, TAU); ctx.fill(); }
        if (!stub) {                                    // the bright core
          ctx.globalAlpha = depth * dim * 0.7; ctx.fillStyle = lit ? "#ffffff" : core(color);
          ctx.beginPath(); ctx.arc(px, py, r * 0.55, 0, TAU); ctx.fill();
        }
      }
      ctx.globalCompositeOperation = "source-over";
    }
    // the selected note: solid white with a ring
    const special = (list, fill, halo) => {
      for (let q = 0; q < list.length; q++) {
        const i = list[q], px = X[i] * k + ox, py = Y[i] * k + oy;
        if (px < -40 || px > w + 40 || py < -40 || py > h + 40) continue;
        const r = Math.max(1.8, rad(i));
        if (halo) {
          ctx.globalAlpha = 0.12; ctx.fillStyle = fill; ctx.beginPath(); ctx.arc(px, py, r * 2.4 + 3, 0, TAU); ctx.fill();
          ctx.globalAlpha = 0.45; ctx.strokeStyle = fill; ctx.lineWidth = 1; ctx.beginPath(); ctx.arc(px, py, r * 2.4 + 3, 0, TAU); ctx.stroke();
        }
        ctx.globalAlpha = 1; ctx.fillStyle = fill; ctx.beginPath(); ctx.arc(px, py, r, 0, TAU); ctx.fill();
      }
    };
    if (sel >= 0) {                                      // (neighbours and recalled notes already glow white, above)
      special([sel], "#ffffff", false);
      const px = X[sel] * k + ox, py = Y[sel] * k + oy;
      ctx.globalAlpha = 0.9; ctx.strokeStyle = "#fff"; ctx.lineWidth = 1.4; ctx.beginPath(); ctx.arc(px, py, rad(sel) + 4, 0, TAU); ctx.stroke();
    }
    if (hover >= 0) {
      const px = X[hover] * k + ox, py = Y[hover] * k + oy;
      ctx.globalAlpha = 0.9; ctx.strokeStyle = "#fff"; ctx.lineWidth = 1.2; ctx.beginPath(); ctx.arc(px, py, rad(hover) + 3.5, 0, TAU); ctx.stroke();
    }
    // newly arrived notes: a white ring that grows and fades over 1.4 s
    if (pulseIds.length) {
      const t = (now - pulseAt) / 1400;
      if (t >= 1) pulseIds = [];
      else {
        ctx.strokeStyle = ACCENT; ctx.lineWidth = 2; ctx.globalAlpha = 1 - t; ctx.beginPath();
        for (const i of pulseIds) {
          const px = X[i] * k + ox, py = Y[i] * k + oy;
          if (px < -30 || px > w + 30 || py < -30 || py > h + 30) continue;
          const r = rad(i) + 4 + t * 12; ctx.moveTo(px + r, py); ctx.arc(px, py, r, 0, TAU);
        }
        ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;
    drawLabels(k, ox, oy, rad, X, Y);
  }

  // The black hole, in black and white. Order matters, back to front: a soft halo; the far half of its disc; the far
  // half's light bent up over the top of the hole (gravitational lensing, the "Interstellar" look); the black event
  // horizon; a thin photon ring; the near half's light bent under it; the near half of the disc, passing in front.
  // Light adds up ("lighter"). Seen from straight above, the bent light shrinks to a thin ring round the hole.
  function drawBlackHole(hx, hy, k, now, alpha) {
    const R = Math.max(7, BH_R * k), ext = R * 4.4;
    if (hx < -ext || hx > w + ext || hy < -ext || hy > h + ext) return;
    // its disc tips ~25 degrees more than the galaxy (it needn't line up), so at the usual angle it is nearly
    // edge-on: that is when the bent light makes the famous shape
    const tl = Math.min(1.47, gv.tilt + 0.45), t = SWIRL ? (now || 0) / 1000 : 0, ct = Math.cos(tl), st = Math.sin(tl), edge = st > 0.03;
    const lens = 0.2 + 0.8 * st;                         // the bent light shows more the closer to edge-on
    const halo = ctx.createRadialGradient(hx, hy, R * 0.9, hx, hy, ext);
    halo.addColorStop(0, "rgba(255,255,255,0.16)"); halo.addColorStop(0.35, "rgba(255,255,255,0.05)"); halo.addColorStop(1, "rgba(255,255,255,0)");
    ctx.globalAlpha = alpha; ctx.fillStyle = halo; ctx.beginPath(); ctx.arc(hx, hy, ext, 0, TAU); ctx.fill();
    ctx.globalCompositeOperation = "lighter"; ctx.fillStyle = "#ffffff";
    // Each particle orbits in the galaxy's plane (angle th, turned with the galaxy by its yaw), so the disc tilts
    // with it. Its light: where it is (back or front half), or bent round the hole: the far half's light over the
    // top, a ring hugging the hole, and fainter, the near half's under it.
    const pts = (pass) => {
      for (const [lo, hi, a] of [[0, 0.3, 0.3], [0.3, 0.6, 0.55], [0.6, 2, 0.95]]) {      // three brightness bands, one fill each
        ctx.globalAlpha = alpha * a; ctx.beginPath();
        for (let i = 0; i < BH_N; i++) {
          const al = bh.a[i] + bh.w[i] * t + gv.yaw, sn = Math.sin(al), cs = Math.cos(al), front = edge && sn > 0, u = (bh.r[i] - 1.35) / 2.05;
          let bright = bh.b[i] * (0.8 - 0.3 * cs), x, y;          // the side coming towards us looks brighter
          if (pass === "back" || pass === "front") {
            if (front !== (pass === "front")) continue;
            x = hx + cs * bh.r[i] * R; y = hy + sn * bh.r[i] * R * ct;
          } else {
            if (front !== (pass === "under")) continue;
            const rho = (pass === "over" ? 1.1 + 0.32 * u * st : 1.05 + 0.14 * u) * R;
            x = hx + cs * rho; y = hy + sn * rho * 0.92;
            bright *= (pass === "over" ? 0.85 : 0.35) * lens;
          }
          if (bright < lo || bright >= hi) continue;
          const s = (0.7 + 1.5 * bright) * Math.min(1.8, Math.max(0.7, R / 16));
          ctx.rect(x - s / 2, y - s / 2, s, s);
        }
        ctx.fill();
      }
    };
    pts("back"); pts("over");
    ctx.globalCompositeOperation = "source-over";
    ctx.globalAlpha = alpha; ctx.fillStyle = "#000000"; ctx.beginPath(); ctx.arc(hx, hy, R, 0, TAU); ctx.fill();   // the event horizon
    ctx.globalCompositeOperation = "lighter"; ctx.fillStyle = "#ffffff"; ctx.strokeStyle = "#ffffff";
    ctx.globalAlpha = alpha * 0.7; ctx.lineWidth = Math.max(0.8, R / 18); ctx.beginPath(); ctx.arc(hx, hy, R * 1.04, 0, TAU); ctx.stroke();   // photon ring
    pts("under"); pts("front");
    ctx.globalCompositeOperation = "source-over"; ctx.globalAlpha = 1;
  }

  // Labels: section names (fade with zoom), then note names for the selected note and its neighbours, recalled notes,
  // the hovered note, and every visible note once zoomed in. Greedy collision culling: the more important a name,
  // the earlier it is placed; a name is skipped when it would overlap a box already placed. Dots count as boxes too.
  function drawLabels(k, ox, oy, rad, X, Y) {
    const { N, nC } = m, o4 = [0, 0, 0, 0];
    nLabelBoxes = 0;
    if (labelBoxes.length < 4 * (nC + 1)) { labelBoxes = new Float64Array(4 * (nC + 1)); labelCid = new Int32Array(nC + 1); }
    boxes.clear();
    ctx.textBaseline = "alphabetic"; ctx.textAlign = "center";
    const many = !hl.fade && k >= LABEL_K;
    if (many || lists.lit.length || hl.sel >= 0 || hover >= 0) {      // every visible dot is an obstacle for names
      for (let i = 0; i < N; i++) {
        const px = X[i] * k + ox, py = Y[i] * k + oy;
        if (px < -40 || px > w + 40 || py < -40 || py > h + 40) continue;
        const r = rad(i); boxes.add(px - r - 2, py - r - 2, px + r + 2, py + r + 2);
      }
    }
    // sections, biggest first
    const la = (hl.fade ? 0.35 : 0.9) * (1 - 0.6 * smooth(3, 7, k));
    ctx.font = "600 11px " + FONT;
    const tops = [];
    for (let c = 0; c < nC; c++) if (m.cP[c] < 0 && m.count[c] > 0) tops.push(c);
    tops.sort((a, b) => m.count[b] - m.count[a]);
    for (const c of (form > 0.2 ? [] : tops)) {         // section names belong to the galaxy layout
      const text = m.cName[c].toUpperCase();
      let tw = upperWidth.get(text);
      if (tw === undefined) { tw = ctx.measureText(text).width; upperWidth.set(text, tw); }
      g3((m.bx0[c] + m.bx1[c]) / 2, m.by0[c], 0, gc, o4);
      const cx = o4[0] * k + ox, cy = o4[1] * k + oy - 12;
      const x1 = cx - tw / 2 - 4, x2 = cx + tw / 2 + 4, y1 = cy - 13, y2 = cy + 3;
      if (x2 < 0 || x1 > w || y2 < 0 || y1 > h) continue;
      if (boxes.hits(x1, y1, x2, y2)) continue;
      boxes.add(x1, y1, x2, y2);
      labelBoxes[4 * nLabelBoxes] = x1; labelBoxes[4 * nLabelBoxes + 1] = y1; labelBoxes[4 * nLabelBoxes + 2] = x2; labelBoxes[4 * nLabelBoxes + 3] = y2;
      labelCid[nLabelBoxes++] = c;
      ctx.globalAlpha = la; ctx.fillStyle = "#a6a6a6"; ctx.fillText(text, cx, cy);
    }
    if (disp && form > 0.6) {                            // a form's own captions (the wave's months, its busiest day)
      ctx.font = "500 11px " + FONT; ctx.textAlign = "center"; ctx.fillStyle = "#8c8c8c"; ctx.globalAlpha = (form - 0.6) / 0.4;
      if (shape.labels) shape.labels.forEach((l, q) => ctx.fillText(l.text, LX[q] * k + ox, LY[q] * k + oy));
      const sel = hl.sel;
      if (shape.binOf && sel >= 0) {                     // the wave: light up the selected note's bar and name it
        const b = shape.binOf[sel]; let top = Infinity, bot = -Infinity, cx = 0, n = 0;
        for (let i = 0; i < N; i++) if (shape.binOf[i] === b) { top = Math.min(top, Y[i]); bot = Math.max(bot, Y[i]); cx += X[i]; n++; }
        cx = (cx / n) * k + ox;
        ctx.globalAlpha = 0.5; ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1; ctx.beginPath();
        ctx.moveTo(cx, top * k + oy - 6); ctx.lineTo(cx, bot * k + oy + 6); ctx.stroke();
        ctx.globalAlpha = 1; ctx.fillStyle = "#ffffff"; ctx.fillText(shape.bins[b].text, cx, top * k + oy - 14);
      }
      ctx.globalAlpha = 1;
    }
    if (m.looseR && nC && form <= 0.2) {
      g3(0, -m.looseR, 0, gc, o4);
      const text = "NOT IN A SECTION YET", tw = ctx.measureText(text).width, cx = o4[0] * k + ox, cy = o4[1] * k + oy - 10;
      if (cx > -100 && cx < w + 100 && cy > -20 && cy < h + 20 && !boxes.hits(cx - tw / 2, cy - 13, cx + tw / 2, cy + 3)) {
        boxes.add(cx - tw / 2, cy - 13, cx + tw / 2, cy + 3); ctx.globalAlpha = la * 0.8; ctx.fillStyle = "#777777"; ctx.fillText(text, cx, cy);
      }
    }
    // notes
    ctx.font = "500 12px " + FONT;
    const cand = [];
    for (let i = 0; i < N; i++) {
      const s = nst[i], forced = s >= 2 || i === hover;
      if (!forced && !(many && s === 0)) continue;
      const px = X[i] * k + ox, py = Y[i] * k + oy;
      if (px < -60 || px > w + 60 || py < -20 || py > h + 30) continue;
      score[i] = m.pri[i] + (i === hl.sel ? 2000 : 0) + (i === hover ? 1500 : 0) + (s === 3 ? 500 : 0) + (s === 2 ? 200 : 0);
      cand.push(i);
    }
    cand.sort((a, b) => score[b] - score[a]);
    for (const i of cand) {
      const px = X[i] * k + ox, py = Y[i] * k + oy, lab = labelText(m.titles[i]), r = rad(i);
      const top = py + r + 4, x1 = px - lab.w / 2 - 3, x2 = px + lab.w / 2 + 3, y1 = top, y2 = top + 16;
      const must = i === hl.sel || i === hover;
      if (!must && boxes.hits(x1, y1, x2, y2)) continue;
      boxes.add(x1, y1, x2, y2);
      const bright = nst[i] >= 2 || i === hover;
      ctx.globalAlpha = 1; ctx.lineWidth = 3; ctx.strokeStyle = "rgba(0,0,0,0.9)"; ctx.lineJoin = "round";
      ctx.strokeText(lab.t, px, top + 12);
      ctx.fillStyle = bright ? "#ffffff" : "#bdbdbd"; ctx.fillText(lab.t, px, top + 12);
    }
    ctx.globalAlpha = 1;
  }

  // ---- render on demand: a frame is only scheduled when something changed
  function invalidate() {
    if (pending || document.hidden) return;
    pending = true; requestAnimationFrame(frame);
  }
  function frame(ts) {
    pending = false;
    if (document.hidden) return;
    const dt = last === null ? 16 : Math.min(50, ts - last); last = ts;
    let gliding = false;
    if (pv.x || pv.y) {                                  // fling: speed fades by friction
      const keep = Math.pow(0.9, dt / 16.7);
      panBy(pv.x * dt, pv.y * dt); tgt = { ...cam };
      pv = { x: pv.x * keep, y: pv.y * keep };
      if (Math.hypot(pv.x, pv.y) < 0.02) pv = { x: 0, y: 0 };
      gliding = pv.x !== 0 || pv.y !== 0;
    }
    let morphing = false;                                // a morph in progress: form eases towards formTo
    if (formAt) {
      const t = Math.min(1, (ts - formAt) / MORPH_MS);
      form = formFrom + (formTo - formFrom) * ease(t);
      if (t >= 1) { formAt = 0; form = formTo; if (formTo === 0) { shapeName = null; shape = null; } }
      morphing = formAt !== 0;
    }
    if (shape && form > 0 && !rotating) {               // a form turns slowly by itself; a fling adds speed that fades
      rot.y += (REDUCED || shape.spin === false ? 0 : SPIN) * dt + rotV * dt;
      rotV *= Math.pow(0.92, dt / 16.7);
      if (Math.abs(rotV) < 0.00002) rotV = 0;
    }
    let turning = false;                                 // the galaxy's angle: a fling's spin fading, or easing to a set angle
    if (!rotating && (!shape || form === 0)) {
      if (yawV) { gv.yaw += yawV * dt; gvT.yaw = gv.yaw; yawV *= Math.pow(0.92, dt / 16.7); if (Math.abs(yawV) < 0.00002) yawV = 0; }
      const b = REDUCED ? 1 : 1 - Math.exp(-dt / 120);
      gv.yaw += (gvT.yaw - gv.yaw) * b; gv.tilt += (gvT.tilt - gv.tilt) * b;
      if (Math.abs(gvT.yaw - gv.yaw) < 0.001 && Math.abs(gvT.tilt - gv.tilt) < 0.001) gv = { ...gvT };
      turning = yawV !== 0 || gv.yaw !== gvT.yaw || gv.tilt !== gvT.tilt;
    }
    const a = REDUCED ? 1 : 1 - Math.exp(-dt / 100);
    cam.x += (tgt.x - cam.x) * a; cam.y += (tgt.y - cam.y) * a; cam.k *= Math.pow(tgt.k / cam.k, a);
    const moving = Math.abs(tgt.x - cam.x) * cam.k > 0.15 || Math.abs(tgt.y - cam.y) * cam.k > 0.15 || Math.abs(Math.log(tgt.k / cam.k)) > 0.002;
    if (!moving) cam = { ...tgt };
    const t0 = performance.now();
    draw(ts);
    const took = performance.now() - t0;
    if (++drawn > 3) drawMs = drawMs ? drawMs * 0.9 + took * 0.1 : took;   // a running average, after the slow first frames (setting up)
    const v = getView(), key = v.x.toFixed(1) + "," + v.y.toFixed(1) + "," + v.zoom.toFixed(4);
    if (key !== lastView) { lastView = key; if (opts.onView) opts.onView(v); }
    if (moving || gliding || pulseIds.length || morphing || rotV || tween || turning) invalidate();
    else if (shape && form > 0 && !REDUCED && (shape.spin !== false || shape.deform)) {   // a moving form: ~30 frames a second, not 60
      if (!spinTimer) spinTimer = setTimeout(() => { spinTimer = null; invalidate(); }, 33);
    } else {
      last = null;
      // the black hole's disc turns: as often as this computer can easily afford (swirlDelay), only while it is on
      // screen and the window is visible
      const every = swirlDelay(drawMs, MEM, CORES);
      if ((SWIRL || BREATHE) && form === 0 && !document.hidden && !hubTimer && hubVisible()) hubTimer = setTimeout(() => { hubTimer = null; invalidate(); }, every);
    }
  }
  const hubVisible = () => { const v = getView(); return v.x > -100 && v.x < w + 100 && v.y > -100 && v.y < h + 100; };

  function resize() {
    const r = canvas.getBoundingClientRect(), nw = Math.round(r.width), nh = Math.round(r.height);
    if (!nw || !nh) return;
    const refit = !w;
    dpr = Math.min(2, root.devicePixelRatio || 1);
    w = nw; h = nh;
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    if (refit && m.N && !fitted) fit(null, false);
    invalidate();
  }

  // ---- pointer: drag = turn and tip the galaxy (or a form), right-drag / Shift+drag = pan (with a little fling),
  // two fingers = pinch, wheel / two-finger scroll = pan, Ctrl+wheel (a trackpad pinch) = zoom at the cursor,
  // click = select, double-click = back to the first angle (when turned), otherwise zoom in
  const local = (e) => { const r = canvas.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
  let samples = [];
  const pair = () => { const [a, b] = [...pointers.values()]; return { d: Math.hypot(a.x - b.x, a.y - b.y) || 1, x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }; };
  function onDown(e) {
    if (e.button !== undefined && e.button !== 0 && e.button !== 2) return;
    const p = local(e);
    pv = { x: 0, y: 0 }; yawV = 0; tgt = { ...cam };
    pointers.set(e.pointerId, { x: p.x, y: p.y });
    if (pointers.size === 1) { drag = { id: e.pointerId, x: p.x, y: p.y, sx: p.x, sy: p.y, moved: false, pan: e.button === 2 || !!e.shiftKey, right: e.button === 2 }; samples = []; }
    else if (pointers.size === 2) { pinch = pair(); if (drag) drag.moved = true; }
    if (canvas.setPointerCapture) { try { canvas.setPointerCapture(e.pointerId); } catch (err) { /* synthetic event */ } }
  }
  function onMove(e) {
    const p = local(e);
    if (pointers.has(e.pointerId)) pointers.set(e.pointerId, { x: p.x, y: p.y });
    if (pinch && pointers.size >= 2) {                   // pinch: pan with the midpoint, zoom with the spread
      const q = pair();
      panBy(q.x - pinch.x, q.y - pinch.y, pinch.x, pinch.y); tgt = { ...cam };
      zoomAt(q.d / pinch.d, q.x, q.y); cam = { ...tgt };
      pinch = q; canvas.style.cursor = "grabbing"; return;
    }
    if (drag) {
      if (e.pointerId !== drag.id) return;
      if (!drag.moved && Math.hypot(p.x - drag.sx, p.y - drag.sy) > 4) { drag.moved = true; canvas.style.cursor = "grabbing"; }
      if (drag.moved && shape && form > 0.5) {          // a form: dragging turns it (left-right) and tilts it (up-down)
        rotating = true; rotV = 0;
        rot.y += (p.x - drag.x) * 0.008; rot.p = Math.min(1.25, Math.max(-1.25, rot.p + (p.y - drag.y) * 0.006));
        samples.push({ t: performance.now(), x: p.x, y: p.y }); if (samples.length > 8) samples.shift();
        drag.x = p.x; drag.y = p.y; invalidate();
      } else if (drag.moved && !drag.pan && !shape) {    // the galaxy: dragging turns it (left-right) and tips it (up-down)
        rotating = true; yawV = 0;
        gv.yaw -= (p.x - drag.x) * 0.006; gv.tilt = Math.min(TILT_MAX, Math.max(0, gv.tilt - (p.y - drag.y) * 0.005)); gvT = { ...gv };
        samples.push({ t: performance.now(), x: p.x, y: p.y }); if (samples.length > 8) samples.shift();
        drag.x = p.x; drag.y = p.y; invalidate();
      } else if (drag.moved) {                           // right-drag or Shift+drag: move the map
        panBy(p.x - drag.x, p.y - drag.y, drag.x, drag.y); tgt = { ...cam };
        samples.push({ t: performance.now(), x: p.x, y: p.y }); if (samples.length > 8) samples.shift();
        drag.x = p.x; drag.y = p.y; invalidate();
      }
      return;
    }
    const i = hitNote(p.x, p.y);
    const onLabel = i < 0 && hitLabel(p.x, p.y) >= 0;
    if (i !== hover) { hover = i; invalidate(); }
    canvas.style.cursor = i >= 0 || onLabel ? "pointer" : "grab";
  }
  function onUp(e) {
    pointers.delete(e.pointerId);
    if (pointers.size < 2) pinch = null;
    const d = drag;
    if (!d || e.pointerId !== d.id) return;
    drag = null;
    canvas.style.cursor = "grab";
    if (d.moved && rotating) {                           // let go while turning: it keeps turning, slowing down
      rotating = false;
      const now = performance.now(), recent = samples.filter((q) => now - q.t < 100);
      if (!REDUCED && recent.length >= 2 && now - recent[recent.length - 1].t <= 50) {
        const a = recent[0], b = recent[recent.length - 1], v = (b.x - a.x) / Math.max(8, b.t - a.t);
        if (shape && form > 0.5) rotV = Math.max(-0.01, Math.min(0.01, v * 0.008));
        else yawV = Math.max(-0.01, Math.min(0.01, -v * 0.006));
      }
      invalidate();
      return;
    }
    if (d.moved) {                                       // a drag that ends while still moving glides on, then stops by friction
      const now = performance.now(), recent = samples.filter((q) => now - q.t < 100);
      if (!REDUCED && pointers.size === 0 && recent.length >= 2 && now - recent[recent.length - 1].t <= 50) {
        const a = recent[0], b = recent[recent.length - 1], dt = Math.max(8, b.t - a.t);
        const v = { x: (b.x - a.x) / dt, y: (b.y - a.y) / dt };
        if (Math.hypot(v.x, v.y) >= 0.3) { pv = v; invalidate(); }
      }
      return;
    }
    if (d.right) return;                                 // a right-click only pans: it doesn't select
    const p = local(e), i = hitNote(p.x, p.y);
    if (i >= 0) { if (opts.onSelectNote) opts.onSelectNote(m.ids[i]); return; }
    const c = hitLabel(p.x, p.y);
    if (c >= 0 && c < m.nC) { if (opts.onSelectCluster) opts.onSelectCluster(m.cIds[c]); return; }
    if (opts.onBackground) opts.onBackground();
  }
  function onCancel(e) { pointers.delete(e.pointerId); if (pointers.size < 2) pinch = null; if (drag && drag.id === e.pointerId) { drag = null; rotating = false; } }
  function onLeave() { if (hover >= 0) { hover = -1; invalidate(); } }
  function onWheel(e) {
    e.preventDefault();
    const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? h : 1, p = local(e);
    pv = { x: 0, y: 0 };
    if (e.ctrlKey || e.metaKey) { zoomAt(Math.exp(-(e.deltaY * unit) * 0.005), p.x, p.y); return; }   // trackpad pinch arrives as Ctrl+wheel
    const dx = (e.shiftKey && !e.deltaX ? e.deltaY : e.deltaX) * unit, dy = (e.shiftKey && !e.deltaX ? 0 : e.deltaY) * unit;
    panBy(-dx, -dy);                                     // scroll moves the page
    invalidate();
  }
  function onDbl(e) {                                   // turned away: back to the first angle; otherwise zoom in
    if (!shape && turned()) { resetAngle(true); return; }
    const p = local(e); zoomAt(2.2, p.x, p.y);
  }
  const onMenu = (e) => { if (e.preventDefault) e.preventDefault(); };   // right-drag pans: no menu
  function onVisible() { if (!document.hidden) { last = null; invalidate(); } }
  // the pixel ratio can change without a resize (window dragged to another screen, browser zoom): watch for it
  let mq = null;
  function watchDpr() {
    if (!root.matchMedia) return;
    if (mq) mq.removeEventListener("change", onDpr);
    mq = root.matchMedia("(resolution: " + (root.devicePixelRatio || 1) + "dppx)");
    mq.addEventListener("change", onDpr);
  }
  function onDpr() { watchDpr(); resize(); }

  canvas.style.touchAction = "none"; canvas.style.cursor = "grab";
  canvas.addEventListener("pointerdown", onDown); canvas.addEventListener("pointermove", onMove);
  canvas.addEventListener("pointerup", onUp); canvas.addEventListener("pointercancel", onCancel);
  canvas.addEventListener("pointerleave", onLeave); canvas.addEventListener("dblclick", onDbl);
  canvas.addEventListener("wheel", onWheel, { passive: false }); canvas.addEventListener("contextmenu", onMenu);
  document.addEventListener("visibilitychange", onVisible);
  root.addEventListener("resize", resize); watchDpr();
  let ro = null;
  if (root.ResizeObserver) { ro = new root.ResizeObserver(resize); ro.observe(canvas); }
  resize();

  return {
    setData, getPositions, setPositions, highlight, fit, centerOn, zoomBy, pulse, resize, getView, setShape, setForm, getShape,
    screenOf, resetAngle,
    stats: () => ({ notes: m.N, links: m.E, sections: m.nC, rings: m.rings.length }),
    destroy() {
      document.removeEventListener("visibilitychange", onVisible); root.removeEventListener("resize", resize);
      if (ro) ro.disconnect(); clearTimeout(hubTimer); clearTimeout(spinTimer); if (mq) mq.removeEventListener("change", onDpr);
    },
  };
}

// A grid of 64 px cells holding boxes as plain numbers, so a new box is only compared with the boxes near it.
function makeBoxes() {
  const S = 64, cells = new Map();
  let B = new Float32Array(2048), n = 0;
  const key = (gx, gy) => (gx + 64) * 4096 + (gy + 64);
  const cl = (v) => Math.max(-60, Math.min(60, v));
  return {
    clear() { cells.forEach((a) => { a.length = 0; }); n = 0; },
    add(x1, y1, x2, y2) {
      if (n * 4 + 4 > B.length) { const nb = new Float32Array(B.length * 2); nb.set(B); B = nb; }
      const id = n++; B[id * 4] = x1; B[id * 4 + 1] = y1; B[id * 4 + 2] = x2; B[id * 4 + 3] = y2;
      for (let gx = cl(Math.floor(x1 / S)); gx <= cl(Math.floor(x2 / S)); gx++) for (let gy = cl(Math.floor(y1 / S)); gy <= cl(Math.floor(y2 / S)); gy++) {
        const k = key(gx, gy); let c = cells.get(k); if (!c) cells.set(k, (c = [])); c.push(id);
      }
    },
    hits(x1, y1, x2, y2) {
      for (let gx = cl(Math.floor(x1 / S)); gx <= cl(Math.floor(x2 / S)); gx++) for (let gy = cl(Math.floor(y1 / S)); gy <= cl(Math.floor(y2 / S)); gy++) {
        const c = cells.get(key(gx, gy));
        if (!c) continue;
        for (let q = 0; q < c.length; q++) { const o = c[q] * 4; if (x1 < B[o + 2] && x2 > B[o] && y1 < B[o + 3] && y2 > B[o + 1]) return true; }
      }
      return false;
    },
  };
}

const api = { create, _model: buildModel, _layout: layoutModel, _swirlDelay: swirlDelay };
root.Galaxy = api;
if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
