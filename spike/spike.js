/* Moonstem renderer spike: a small canvas-2D galaxy vs the Cytoscape map, same data, same positions.
 *
 * URL: ?r=canvas|cy   &d=real|5000   &bench=1
 * Order of events: load data -> compute layout once -> build the renderer -> (bench) run the script.
 */
"use strict";

// ---------------------------------------------------------------- 0. setup
const Q = new URLSearchParams(location.search);
const RENDERER = Q.get("r") === "cy" ? "cy" : "canvas";
const DATASET = Q.get("d") === "5000" ? "5000" : "real";
const BENCH = Q.get("bench") === "1";
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;

// Count every requestAnimationFrame callback that runs, whoever asked for it (us or Cytoscape).
// This must be installed BEFORE Cytoscape loads. We use the count to see how busy the page is when idle.
let rafCallbacks = 0;
const realRAF = window.requestAnimationFrame.bind(window);
window.requestAnimationFrame = (fn) => realRAF((ts) => { rafCallbacks++; fn(ts); });

const stage = document.getElementById("stage");
const tip = document.getElementById("tip");
const overlay = document.getElementById("overlay");
const BENCH_RESULT = { renderer: RENDERER, dataset: DATASET, done: false };
window.BENCH = BENCH_RESULT;

function loadScript(src) {
  return new Promise((ok, fail) => {
    const s = document.createElement("script");
    s.src = src; s.onload = ok; s.onerror = () => fail(new Error("cannot load " + src));
    document.head.appendChild(s);
  });
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const afterPaint = () => new Promise((r) => requestAnimationFrame(() => r()));

// ---------------------------------------------------------------- 1. data -> flat arrays
// Notes become numbers 0..N-1 so the hot loops use typed arrays, not objects.
function prepare(data) {
  const N = data.notes.length;
  const index = new Map(data.notes.map((n, i) => [n.id, i]));
  const clusterIds = data.clusters.map((c) => c.id);
  const cIndex = new Map(clusterIds.map((id, i) => [id, i]));
  const cluster = new Int32Array(N);           // which cluster each note is in; -1 = none
  const degree = new Int32Array(N);
  data.notes.forEach((n, i) => { cluster[i] = cIndex.has(n.cluster) ? cIndex.get(n.cluster) : -1; });
  const pairs = [];
  for (const e of data.edges) {
    const a = index.get(e.source), b = index.get(e.target);
    if (a === undefined || b === undefined || a === b) continue;
    pairs.push(a, b); degree[a]++; degree[b]++;
  }
  const edges = Int32Array.from(pairs);        // [a0,b0,a1,b1,...]
  // adjacency in "compressed" form: neighbours of i are nbr[start[i] .. start[i+1])
  const start = new Int32Array(N + 1);
  for (let i = 0; i < N; i++) start[i + 1] = start[i] + degree[i];
  const nbr = new Int32Array(edges.length), fill = start.slice(0, N);
  for (let e = 0; e < edges.length; e += 2) { nbr[fill[edges[e]]++] = edges[e + 1]; nbr[fill[edges[e + 1]]++] = edges[e]; }
  return { N, notes: data.notes, clusters: data.clusters, cluster, degree, edges, start, nbr, nClusters: clusterIds.length };
}

// ---------------------------------------------------------------- 2. layout (computed once, in JS)
// A cheap force layout. Three forces: notes push each other apart (only NEARBY ones, found with a grid, so it is
// fast), links pull their two ends together like springs, and each cluster pulls its notes to its own home spot.
// Clusters have home spots on a spiral around the centre, which gives the galaxy shape.
function seededRandom(seed) {                  // mulberry32: same seed, same numbers, every run
  return () => {
    seed |= 0; seed = (seed + 0x6D2B79F5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function computeLayout(g, iterations = 300) {
  const { N, edges, cluster, nClusters } = g, rnd = seededRandom(12345);
  const K = 12, R = K * 3;                     // K = wished spacing between notes; R = how far a push reaches
  const X = new Float64Array(N), Y = new Float64Array(N), DX = new Float64Array(N), DY = new Float64Array(N);

  // home spot per cluster on a spiral (golden angle); the last slot is for notes without a cluster
  const homeX = new Float64Array(nClusters + 1), homeY = new Float64Array(nClusters + 1);
  const count = new Int32Array(nClusters + 1);
  for (let i = 0; i < N; i++) count[cluster[i] < 0 ? nClusters : cluster[i]]++;
  for (let c = 0; c <= nClusters; c++) {
    const a = c * 2.39996, r = 220 + 95 * Math.sqrt(c);
    homeX[c] = Math.cos(a) * r; homeY[c] = Math.sin(a) * r;
  }
  for (let i = 0; i < N; i++) {                // start: a random blob around the cluster's home
    const c = cluster[i] < 0 ? nClusters : cluster[i], spread = K * 0.9 * Math.sqrt(count[c]) + 10;
    X[i] = homeX[c] + (rnd() - 0.5) * spread * 2; Y[i] = homeY[c] + (rnd() - 0.5) * spread * 2;
  }

  const cellOf = new Int32Array(N), order = new Int32Array(N);   // grid scratch space, reused each iteration

  for (let it = 0; it < iterations; it++) {
    const temp = 8 * (1 - it / iterations) + 0.3;      // biggest allowed move per step; shrinks ("cooling")
    DX.fill(0); DY.fill(0);

    // --- pushes: bin the notes into grid cells of size R, compare each note only with its 3x3 cells
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < N; i++) { x0 = Math.min(x0, X[i]); x1 = Math.max(x1, X[i]); y0 = Math.min(y0, Y[i]); y1 = Math.max(y1, Y[i]); }
    let cell = R;
    while (((x1 - x0) / cell + 2) * ((y1 - y0) / cell + 2) > 4 * N + 16) cell *= 1.5;   // keep the grid small
    const gw = Math.floor((x1 - x0) / cell) + 1, gh = Math.floor((y1 - y0) / cell) + 1;
    const cellStart = new Int32Array(gw * gh + 1);
    for (let i = 0; i < N; i++) {
      cellOf[i] = Math.floor((Y[i] - y0) / cell) * gw + Math.floor((X[i] - x0) / cell);
      cellStart[cellOf[i] + 1]++;
    }
    for (let c = 0; c < gw * gh; c++) cellStart[c + 1] += cellStart[c];
    const put = cellStart.slice(0, gw * gh);
    for (let i = 0; i < N; i++) order[put[cellOf[i]]++] = i;       // order[] lists notes cell by cell

    for (let i = 0; i < N; i++) {
      const cx = Math.floor((X[i] - x0) / cell), cy = Math.floor((Y[i] - y0) / cell);
      for (let yy = Math.max(0, cy - 1); yy <= Math.min(gh - 1, cy + 1); yy++) {
        for (let xx = Math.max(0, cx - 1); xx <= Math.min(gw - 1, cx + 1); xx++) {
          const c = yy * gw + xx;
          for (let p = cellStart[c]; p < cellStart[c + 1]; p++) {
            const j = order[p];
            if (j <= i) continue;                                  // handle each pair once
            let dx = X[i] - X[j], dy = Y[i] - Y[j], d2 = dx * dx + dy * dy;
            if (d2 > R * R) continue;
            if (d2 < 0.01) { dx = rnd() - 0.5; dy = rnd() - 0.5; d2 = dx * dx + dy * dy + 0.01; }
            const f = (K * K) / d2 * 0.5;                          // stronger when closer
            DX[i] += dx * f; DY[i] += dy * f; DX[j] -= dx * f; DY[j] -= dy * f;
          }
        }
      }
    }
    // --- springs along links: pull together when farther apart than K
    for (let e = 0; e < edges.length; e += 2) {
      const a = edges[e], b = edges[e + 1], dx = X[b] - X[a], dy = Y[b] - Y[a];
      const d = Math.sqrt(dx * dx + dy * dy) + 0.01, f = (d - K) * 0.04 / d;
      DX[a] += dx * f; DY[a] += dy * f; DX[b] -= dx * f; DY[b] -= dy * f;
    }
    // --- cluster home pull, and keep the middle clear for the hub
    for (let i = 0; i < N; i++) {
      const c = cluster[i] < 0 ? nClusters : cluster[i];
      DX[i] += (homeX[c] - X[i]) * 0.02; DY[i] += (homeY[c] - Y[i]) * 0.02;
      const r = Math.hypot(X[i], Y[i]) + 0.01;
      if (r < 140) { DX[i] += X[i] / r * (140 - r) * 0.2; DY[i] += Y[i] / r * (140 - r) * 0.2; }
    }
    // --- move, but never more than `temp`
    for (let i = 0; i < N; i++) {
      const m = Math.hypot(DX[i], DY[i]);
      const s = m > temp ? temp / m : 1;
      X[i] += DX[i] * s; Y[i] += DY[i] * s;
    }
  }
  return { X, Y };
}

// ---------------------------------------------------------------- 3. shared bits: colours, camera maths
const hue = (c) => (c * 137.508) % 360;                        // golden-angle hues: neighbours look different
const clusterColor = (c) => c < 0 ? "hsl(220,10%,60%)" : `hsl(${hue(c).toFixed(0)},62%,68%)`;

// the "camera" is {x, y, k}: the world point at the screen centre and the zoom (pixels per world unit)
function fitCamera(g, L, w, h) {
  let x0 = -1, y0 = -1, x1 = 1, y1 = 1;
  if (g.N) {
    x0 = y0 = Infinity; x1 = y1 = -Infinity;
    for (let i = 0; i < g.N; i++) { x0 = Math.min(x0, L.X[i]); x1 = Math.max(x1, L.X[i]); y0 = Math.min(y0, L.Y[i]); y1 = Math.max(y1, L.Y[i]); }
  }
  const k = Math.min(w / (x1 - x0 + 80), h / (y1 - y0 + 80));
  return { x: (x0 + x1) / 2, y: (y0 + y1) / 2, k };
}
function clusterCentres(g, L) {                                // average spot of each cluster, for the labels
  const sx = new Float64Array(g.nClusters), sy = new Float64Array(g.nClusters), n = new Int32Array(g.nClusters);
  for (let i = 0; i < g.N; i++) { const c = g.cluster[i]; if (c >= 0) { sx[c] += L.X[i]; sy[c] += L.Y[i]; n[c]++; } }
  return g.clusters.map((c, i) => ({ name: c.name, x: n[i] ? sx[i] / n[i] : 0, y: n[i] ? sy[i] / n[i] : 0, n: n[i] }));
}
const HUB_R = 60;                                              // world size of the glowing hub at (0,0)
const dotRadius = (g, i, rel) => (1.1 + 0.45 * Math.sqrt(g.degree[i])) * Math.min(3, Math.max(0.8, Math.pow(rel, 0.35)));
const smooth = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };

// ---------------------------------------------------------------- 4. the canvas renderer
function createCanvasRenderer(g, L) {
  const cv = document.createElement("canvas");
  stage.appendChild(cv);
  const ctx = cv.getContext("2d");
  let w = 0, h = 0, dpr = 1;
  const centres = clusterCentres(g, L);
  let cam = { x: 0, y: 0, k: 1 }, tgt = { ...cam }, fitK = 1;     // cam = what we draw, tgt = where the camera is heading

  // Edges grouped by colour so each colour is ONE path and ONE stroke call (much cheaper than one per edge).
  const edgeBuckets = Array.from({ length: g.nClusters + 1 }, () => []);
  for (let e = 0; e < g.edges.length; e += 2) edgeBuckets[g.cluster[g.edges[e]] + 1].push(e);
  const buckets = edgeBuckets.map((b) => Int32Array.from(b));
  const dotBuckets = Array.from({ length: g.nClusters + 1 }, () => []);
  for (let i = 0; i < g.N; i++) dotBuckets[g.cluster[i] + 1].push(i);

  // Uniform grid over the world so "which dot is under the mouse?" only looks at a few dots.
  const CELL = 40;
  let gx0 = Infinity, gy0 = Infinity, gx1 = -Infinity, gy1 = -Infinity;
  for (let i = 0; i < g.N; i++) { gx0 = Math.min(gx0, L.X[i]); gx1 = Math.max(gx1, L.X[i]); gy0 = Math.min(gy0, L.Y[i]); gy1 = Math.max(gy1, L.Y[i]); }
  const gcols = Math.floor((gx1 - gx0) / CELL) + 1, grid = new Map();
  for (let i = 0; i < g.N; i++) {
    const key = Math.floor((L.Y[i] - gy0) / CELL) * gcols + Math.floor((L.X[i] - gx0) / CELL);
    if (!grid.has(key)) grid.set(key, []);
    grid.get(key).push(i);
  }
  function hitTest(sx, sy) {                       // screen px -> nearest dot index within ~8px, or -1
    const wx = cam.x + (sx - w / 2) / cam.k, wy = cam.y + (sy - h / 2) / cam.k, reach = 8 / cam.k;
    let best = -1, bestD = reach * reach;
    const c0 = Math.floor((wx - reach - gx0) / CELL), c1 = Math.floor((wx + reach - gx0) / CELL);
    const r0 = Math.floor((wy - reach - gy0) / CELL), r1 = Math.floor((wy + reach - gy0) / CELL);
    for (let r = r0; r <= r1; r++) for (let c = c0; c <= c1; c++) {
      const list = grid.get(r * gcols + c);
      if (!list) continue;
      for (const i of list) { const d = (L.X[i] - wx) ** 2 + (L.Y[i] - wy) ** 2; if (d < bestD) { bestD = d; best = i; } }
    }
    return best;
  }

  // ---- drawing
  const TAU = Math.PI * 2;
  let hover = -1;
  function draw() {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#05060a"; ctx.fillRect(0, 0, w, h);
    const k = cam.k, rel = k / fitK, hw = w / 2, hh = h / 2;
    const SX = (x) => (x - cam.x) * k + hw, SY = (y) => (y - cam.y) * k + hh;   // world -> screen pixels

    // glowing hub (radial gradient): bright core fading to nothing
    const hx = SX(0), hy = SY(0), hr = HUB_R * k;
    if (hx > -hr && hx < w + hr && hy > -hr && hy < h + hr) {
      const gr = ctx.createRadialGradient(hx, hy, 0, hx, hy, hr);
      gr.addColorStop(0, "rgba(255,244,214,1)"); gr.addColorStop(0.18, "rgba(255,214,130,0.85)");
      gr.addColorStop(0.5, "rgba(255,170,70,0.25)"); gr.addColorStop(1, "rgba(255,150,60,0)");
      ctx.fillStyle = gr; ctx.beginPath(); ctx.arc(hx, hy, hr, 0, TAU); ctx.fill();
    }

    // edges: one path per colour, hair thin, a bit stronger when zoomed in; skip the ones fully off screen
    ctx.lineWidth = 0.6;
    ctx.globalAlpha = Math.min(0.35, Math.max(0.08, 0.13 + 0.05 * Math.log2(Math.max(rel, 0.01))));
    for (let c = 0; c < buckets.length; c++) {
      const list = buckets[c]; if (!list.length) continue;
      ctx.strokeStyle = clusterColor(c - 1); ctx.beginPath();
      for (let q = 0; q < list.length; q++) {
        const a = g.edges[list[q]], b = g.edges[list[q] + 1];
        const ax = SX(L.X[a]), ay = SY(L.Y[a]), bx = SX(L.X[b]), by = SY(L.Y[b]);
        if ((ax < 0 && bx < 0) || (ax > w && bx > w) || (ay < 0 && by < 0) || (ay > h && by > h)) continue;
        ctx.moveTo(ax, ay); ctx.lineTo(bx, by);
      }
      ctx.stroke();
    }

    // dots: one path per colour; tiny ones are squares (cheaper than circles)
    ctx.globalAlpha = 0.95;
    for (let c = 0; c < dotBuckets.length; c++) {
      const list = dotBuckets[c]; if (!list.length) continue;
      ctx.fillStyle = clusterColor(c - 1); ctx.beginPath();
      for (let q = 0; q < list.length; q++) {
        const i = list[q], sx = SX(L.X[i]), sy = SY(L.Y[i]);
        if (sx < -6 || sx > w + 6 || sy < -6 || sy > h + 6) continue;
        const r = dotRadius(g, i, rel);
        if (r < 1.3) ctx.rect(sx - r, sy - r, r * 2, r * 2);
        else { ctx.moveTo(sx + r, sy); ctx.arc(sx, sy, r, 0, TAU); }
      }
      ctx.fill();
    }

    // hover: a fan of lines to its neighbours + a ring
    if (hover >= 0) {
      const hx2 = SX(L.X[hover]), hy2 = SY(L.Y[hover]);
      ctx.globalAlpha = 0.7; ctx.strokeStyle = "#fff"; ctx.lineWidth = 1; ctx.beginPath();
      for (let p = g.start[hover]; p < g.start[hover + 1]; p++) { ctx.moveTo(hx2, hy2); ctx.lineTo(SX(L.X[g.nbr[p]]), SY(L.Y[g.nbr[p]])); }
      ctx.stroke(); ctx.globalAlpha = 1; ctx.beginPath(); ctx.arc(hx2, hy2, dotRadius(g, hover, rel) + 3, 0, TAU); ctx.stroke();
    }

    // cluster labels only: fade in as we leave the far view, fade out when deep inside
    const la = smooth(0.5, 1, rel) * (1 - smooth(4, 9, rel));
    if (la > 0.01) {
      ctx.globalAlpha = la * 0.9; ctx.fillStyle = "#dfe6f5"; ctx.font = "600 12px system-ui, sans-serif"; ctx.textAlign = "center";
      for (const c of centres) {
        const sx = SX(c.x), sy = SY(c.y);
        if (c.n && sx > -80 && sx < w + 80 && sy > -20 && sy < h + 20) ctx.fillText(c.name, sx, sy);
      }
    }
    ctx.globalAlpha = 1;
  }

  // ---- render on demand: a frame is only scheduled when something changed
  let pending = false, lastTs = null, frames = 0;
  function invalidate() {
    if (pending || document.hidden) return;        // already scheduled, or the window is hidden
    pending = true; requestAnimationFrame(frame);
  }
  function frame(ts) {
    pending = false; frames++;
    const dt = lastTs === null ? 16 : Math.min(50, ts - lastTs); lastTs = ts;
    // ease the camera toward its target (instant if the user asked for reduced motion)
    const a = REDUCED ? 1 : 1 - Math.exp(-dt / 90);
    cam.x += (tgt.x - cam.x) * a; cam.y += (tgt.y - cam.y) * a; cam.k *= Math.pow(tgt.k / cam.k, a);
    const moving = Math.abs(tgt.x - cam.x) * cam.k > 0.2 || Math.abs(tgt.y - cam.y) * cam.k > 0.2 || Math.abs(Math.log(tgt.k / cam.k)) > 0.002;
    if (!moving) cam = { ...tgt };
    draw();
    if (moving) invalidate(); else lastTs = null;  // nothing left to animate: go fully idle
  }

  function resize() {
    dpr = window.devicePixelRatio || 1; w = innerWidth; h = innerHeight;
    cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); cv.style.width = w + "px"; cv.style.height = h + "px";
    invalidate();
  }
  addEventListener("resize", resize);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { lastTs = null; invalidate(); } });

  // ---- mouse: drag = pan, wheel = zoom at the cursor, move = hover
  let drag = null;
  cv.addEventListener("pointerdown", (e) => { drag = { x: e.clientX, y: e.clientY }; cv.setPointerCapture(e.pointerId); tip.style.display = "none"; });
  cv.addEventListener("pointerup", () => { drag = null; });
  cv.addEventListener("pointermove", (e) => {
    if (drag) {
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y; drag.x = e.clientX; drag.y = e.clientY;
      tgt.x -= dx / cam.k; tgt.y -= dy / cam.k; cam.x = tgt.x; cam.y = tgt.y; invalidate(); return;
    }
    const i = hitTest(e.clientX, e.clientY);
    if (i !== hover) { hover = i; invalidate(); }
    if (i >= 0) { tip.textContent = g.notes[i].title; tip.style.display = "block"; tip.style.left = e.clientX + 12 + "px"; tip.style.top = e.clientY + 12 + "px"; }
    else tip.style.display = "none";
  });
  cv.addEventListener("pointerleave", () => { if (hover >= 0) { hover = -1; invalidate(); } tip.style.display = "none"; });
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    const k2 = Math.min(fitK * 60, Math.max(fitK * 0.4, tgt.k * Math.exp(-e.deltaY * 0.0015)));
    const mx = e.clientX - w / 2, my = e.clientY - h / 2;                      // keep the world point under the cursor still
    const px = tgt.x + mx / tgt.k, py = tgt.y + my / tgt.k;
    tgt.k = k2; tgt.x = px - mx / k2; tgt.y = py - my / k2; invalidate();
  }, { passive: false });

  resize();
  cam = fitCamera(g, L, w, h); fitK = cam.k; tgt = { ...cam };

  return {
    fitCam: () => fitCamera(g, L, w, h),
    firstDraw() { draw(); },
    setCamera(c) { cam = { ...c }; tgt = { ...c }; draw(); },    // used by the bench: jump straight there and draw now
    framesDrawn: () => frames,
  };
}

// ---------------------------------------------------------------- 5. the Cytoscape renderer
async function createCytoscapeRenderer(g, L) {
  await loadScript("../moonstem/studio/web/vendor/cytoscape.min.js");
  const centres = clusterCentres(g, L);
  const els = [];
  for (let i = 0; i < g.N; i++) els.push({ group: "nodes", data: { id: "n" + i, i, color: clusterColor(g.cluster[i]), size: 2 * dotRadius(g, i, 1) }, position: { x: L.X[i], y: L.Y[i] } });
  for (let e = 0, q = 0; e < g.edges.length; e += 2, q++) els.push({ group: "edges", data: { id: "e" + q, source: "n" + g.edges[e], target: "n" + g.edges[e + 1], color: clusterColor(g.cluster[g.edges[e]]) } });
  centres.forEach((c, i) => { if (c.n) els.push({ group: "nodes", classes: "label", data: { id: "L" + i, name: c.name }, position: { x: c.x, y: c.y } }); });
  els.push({ group: "nodes", classes: "hub", data: { id: "hub" }, position: { x: 0, y: 0 } });

  const cy = cytoscape({
    container: stage, elements: els, layout: { name: "preset" }, minZoom: 0.01, maxZoom: 200,
    style: [
      { selector: "node", style: { width: "data(size)", height: "data(size)", "background-color": "data(color)", "background-opacity": 0.95, label: "" } },
      { selector: "edge", style: { width: 0.6, "line-color": "data(color)", opacity: 0.16, "curve-style": "haystack" } },   // haystack = the cheapest straight line
      { selector: "node.label", style: { width: 1, height: 1, "background-opacity": 0, label: "data(name)", color: "#dfe6f5", "font-size": 12, "font-weight": 600, events: "no" } },
      { selector: "node.hub", style: { width: HUB_R * 0.6, height: HUB_R * 0.6, "background-color": "#ffd890", "underlay-color": "#ffaa46", "underlay-opacity": 0.35, "underlay-padding": 14, events: "no" } },
      { selector: "node.hover", style: { "border-width": 2, "border-color": "#fff" } },
    ],
  });
  stage.style.background = "#05060a";
  cy.on("mouseover", "node[i]", (e) => { e.target.addClass("hover"); tip.textContent = g.notes[e.target.data("i")].title; tip.style.display = "block"; });
  cy.on("mouseout", "node[i]", (e) => { e.target.removeClass("hover"); tip.style.display = "none"; });
  cy.on("mousemove", (e) => { const o = e.originalEvent; tip.style.left = o.clientX + 12 + "px"; tip.style.top = o.clientY + 12 + "px"; });

  const apply = (c) => { cy.viewport({ zoom: c.k, pan: { x: cy.width() / 2 - c.x * c.k, y: cy.height() / 2 - c.y * c.k } }); };
  let renders = 0; cy.on("render", () => renders++);
  const fitCam = () => fitCamera(g, L, cy.width(), cy.height());
  apply(fitCam());
  return { fitCam, firstDraw() { apply(fitCam()); }, setCamera: apply, framesDrawn: () => renders };
}

// ---------------------------------------------------------------- 6. the benchmark
// The same 6 second camera script for both renderers: fit view -> dive x6 into the biggest cluster -> back out.
function benchCamera(fit, target, t) {
  const ease = (x) => x * x * (3 - 2 * x);
  let u = 0;                                                  // 0 = fit view, 1 = fully dived in
  if (t >= 1 && t < 3.5) u = ease((t - 1) / 2.5);
  else if (t >= 3.5 && t < 4) u = 1;
  else if (t >= 4 && t < 6) u = 1 - ease((t - 4) / 2);
  const k = fit.k * Math.pow(6, u);                           // zoom is multiplied, so interpolate its logarithm
  return { x: fit.x + (target.x - fit.x) * u, y: fit.y + (target.y - fit.y) * u, k };
}

async function runBench(renderer, g, L) {
  const fit = renderer.fitCam();
  const centres = clusterCentres(g, L).filter((c) => c.n).sort((a, b) => b.n - a.n);
  const target = centres.length ? centres[0] : { x: 0, y: 0 };
  await sleep(500);                                            // let the first paint settle
  const dts = []; let t0 = null, last = null;
  await new Promise((done) => {
    function step(ts) {
      if (t0 === null) t0 = ts;
      const t = (ts - t0) / 1000;
      if (last !== null) dts.push(ts - last);
      last = ts;
      if (t >= 6) return done();
      renderer.setCamera(benchCamera(fit, target, t));         // canvas: draws now. cy: cy draws in its own frame
      requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  });
  await afterPaint();
  // idle test: touch nothing for 3 s and count how many animation-frame callbacks still run
  await sleep(200);
  const before = rafCallbacks;
  await sleep(3000);
  const idleFrames = rafCallbacks - before;

  dts.sort((a, b) => a - b);
  const sum = dts.reduce((a, b) => a + b, 0);
  Object.assign(BENCH_RESULT, {
    frames: dts.length, fpsAvg: +(1000 * dts.length / sum).toFixed(1),
    p95FrameMs: +dts[Math.floor(dts.length * 0.95)].toFixed(1), maxFrameMs: +dts[dts.length - 1].toFixed(1),
    idleFrames, heapMB: performance.memory ? +(performance.memory.usedJSHeapSize / 1048576).toFixed(1) : null,
  });
}

// ---------------------------------------------------------------- 7. main
function show() {
  overlay.textContent = Object.entries(BENCH_RESULT).map(([k, v]) => `${k.padEnd(12)} ${v}`).join("\n");
}

(async function main() {
  try {
    await loadScript(`data-${DATASET}.js`);                    // made by make_data.py; defines window.SPIKE_DATA
    const g = prepare(window.SPIKE_DATA);
    Object.assign(BENCH_RESULT, { nodes: g.N, edges: g.edges.length / 2 });

    let t = performance.now();
    const L = computeLayout(g);
    BENCH_RESULT.layoutMs = Math.round(performance.now() - t);

    t = performance.now();                                     // firstDrawMs: build the renderer + first picture on screen
    const renderer = RENDERER === "cy" ? await createCytoscapeRenderer(g, L) : createCanvasRenderer(g, L);
    renderer.firstDraw();
    await afterPaint();
    BENCH_RESULT.firstDrawMs = Math.round(performance.now() - t);
    show();

    if (BENCH) {
      overlay.textContent += "\n\nbenchmark running (about 10 s)...";
      await runBench(renderer, g, L);
    }
    BENCH_RESULT.done = true;
    show();
  } catch (err) {
    BENCH_RESULT.error = String(err); BENCH_RESULT.done = true; show();
  }
})();
