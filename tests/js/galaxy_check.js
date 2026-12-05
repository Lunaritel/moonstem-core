// Node check for the Galaxy renderer (no browser): layout is deterministic, fast, keeps old positions,
// and the drawing code runs end to end against a fake canvas. Run: node tests/js/galaxy_check.js
"use strict";
const assert = require("assert");
const path = require("path");

// ---- a fake DOM, just enough for create()
const calls = { fills: 0, strokes: 0 };
const ctx = new Proxy({}, {
  get: (t, k) => {
    if (k === "measureText") return (s) => ({ width: String(s).length * 6 });
    if (k === "createRadialGradient") return () => ({ addColorStop() {} });
    if (k === "fill" || k === "fillText") return () => { calls.fills++; };
    if (k === "stroke" || k === "strokeText") return () => { calls.strokes++; };
    return k in t ? t[k] : () => {};
  },
  set: (t, k, v) => { t[k] = v; return true; },
});
const listeners = {};
const canvas = {
  style: {}, width: 0, height: 0, getContext: () => ctx,
  getBoundingClientRect: () => ({ left: 0, top: 0, width: 900, height: 600 }),
  addEventListener: (n, f) => { listeners[n] = f; },
};
let frames = 0, queued = [];
global.document = { hidden: false, addEventListener() {}, removeEventListener() {} };
global.requestAnimationFrame = (f) => { queued.push(f); return 1; };
global.Path2D = class { moveTo() {} lineTo() {} };
global.addEventListener = () => {}; global.removeEventListener = () => {};
const Galaxy = require(path.join(__dirname, "..", "..", "moonstem", "studio", "web", "galaxy.js"));
const flush = (n = 50) => { for (let i = 0; i < n && queued.length; i++) { const q = queued; queued = []; frames++; q.forEach((f) => f(1000 + frames * 16)); } };

// ---- data: 500 notes, 12 sections (two with sub-sections), some loose notes, stubs, bridges
function make(n) {
  const notes = [], edges = [], clusters = [];
  for (let c = 0; c < 12; c++) clusters.push({ id: "c" + c, name: "Section " + c, parent: c >= 10 ? "c" + (c - 10) : null });
  for (let i = 0; i < n; i++) {
    notes.push({ id: "n" + i, title: "Note number " + i, kind: i % 17 === 0 ? "stub" : "note", space: "habits", importance: (i % 10) / 10,
                 stub: i % 17 === 0, bridge: i % 23 === 0, cluster: i % 6 === 0 ? null : "c" + (i % 12), updated: 100 + i });
    if (i > 2) edges.push({ source: "n" + i, target: "n" + ((i * 7) % i), rel: "related", weight: 0.5, origin: i % 3 ? "auto" : "user" });
  }
  return { notes, edges, clusters };
}
const opts = { colorOf: (n) => (n.space === "habits" ? "#93dcc0" : "#fff"), sizeOf: () => 5 };
const D = make(500);

// layout: finite, deterministic, fast
let t = Date.now();
const m1 = Galaxy._model(D.notes, D.edges, D.clusters, opts);
Galaxy._layout(m1, null);
const ms = Date.now() - t;
const m2 = Galaxy._model(D.notes, D.edges, D.clusters, opts);
Galaxy._layout(m2, null);
for (let i = 0; i < m1.N; i++) { assert(Number.isFinite(m1.X[i]) && Number.isFinite(m1.Y[i])); assert.strictEqual(m1.X[i], m2.X[i]); assert.strictEqual(m1.Y[i], m2.Y[i]); }
assert(ms < 1000, "layout took " + ms + " ms");
assert(m1.rings.length >= 1, "orbit rings");
console.log("layout 500 notes: " + ms + " ms, rings " + m1.rings.length);

// keeping positions: old notes stay exactly where they were, a new note lands near its neighbour
const prev = new Map(); for (let i = 0; i < m1.N; i++) prev.set(m1.ids[i], [m1.X[i], m1.Y[i]]);
const D2 = make(501); D2.edges.push({ source: "n500", target: "n10", rel: "related", weight: 1, origin: "user" });
const m3 = Galaxy._model(D2.notes, D2.edges, D2.clusters, opts);
Galaxy._layout(m3, prev);
for (let i = 0; i < 500; i++) { assert.strictEqual(m3.X[i], m1.X[i]); assert.strictEqual(m3.Y[i], m1.Y[i]); }
const near = Math.hypot(m3.X[500] - m1.X[10], m3.Y[500] - m1.Y[10]);
assert(near < 120, "new note is near its neighbour: " + near);

// no sections at all (small memory): everything on the outer band, nothing at the hub
const small = make(8); small.clusters = []; small.notes.forEach((n) => { n.cluster = null; });
const m4 = Galaxy._model(small.notes, small.edges, [], opts); Galaxy._layout(m4, null);
for (let i = 0; i < m4.N; i++) assert(Math.hypot(m4.X[i], m4.Y[i]) > 60);

// empty
Galaxy._layout(Galaxy._model([], [], [], opts), null);

// ---- the renderer against the fake canvas
const events = [];
const g = Galaxy.create(canvas, { ...opts, onSelectNote: (id) => events.push(["note", id]), onSelectCluster: (id) => events.push(["cluster", id]), onBackground: () => events.push(["bg"]) });
g.setData(D.notes, D.edges, D.clusters, { keepPositions: false }); flush();
assert(calls.fills > 0 && calls.strokes > 0, "something was drawn");
const pos = g.getPositions(); assert.strictEqual(Object.keys(pos).length, 500);
// idle: after drawing, no frame is queued (render on demand)
assert.strictEqual(queued.length, 0, "idle = no frames");
// highlight modes
g.highlight({ lit: new Set(["n1", "n2"]), pairs: [["n3", "n1"]], selected: "n2" }); flush();
g.highlight({ show: new Set(["n4", "n5"]) }); flush();
g.highlight({ selected: "n7" }); flush(); g.highlight({}); flush();
g.fit(["n1", "n2"], true, { pad: 90, neighbors: true }); flush(200);
g.fit(null, true); flush(200); g.zoomBy(1.6); flush(200); g.centerOn("n5"); flush(200);
const info = g.setData(D2.notes, D2.edges, D2.clusters, { keepPositions: true }); flush();
assert.deepStrictEqual(info.added, ["n500"]);
g.pulse(info.added); flush(300);
// pointer: click on a note's screen position selects it; click on empty space is a background click
const { x: sx, y: sy } = g.screenOf("n3");
const ptr = (x, y) => ({ clientX: x, clientY: y, button: 0, pointerId: 1, preventDefault() {} });
listeners.pointerdown(ptr(sx, sy)); listeners.pointerup(ptr(sx, sy));
assert.deepStrictEqual(events.pop(), ["note", "n3"]);
listeners.pointerdown(ptr(1, 1)); listeners.pointermove(ptr(60, 60)); listeners.pointerup(ptr(60, 60));   // a drag turns, no click
assert.strictEqual(events.length, 0);
const before = g.getView();
listeners.wheel({ ...ptr(300, 300), deltaX: 0, deltaY: 120, deltaMode: 0, shiftKey: false, ctrlKey: false }); flush(200);   // plain wheel pans
assert(g.getView().y < before.y && g.getView().zoom === before.zoom, "wheel pans");
listeners.wheel({ ...ptr(300, 300), deltaX: 0, deltaY: -120, deltaMode: 0, shiftKey: false, ctrlKey: true }); flush(200);   // Ctrl+wheel zooms
assert(g.getView().zoom > before.zoom, "ctrl+wheel zooms");
// two-pointer pinch zooms
const z0 = g.getView().zoom;
listeners.pointerdown({ ...ptr(300, 300), pointerId: 11 }); listeners.pointerdown({ ...ptr(340, 300), pointerId: 12 });
listeners.pointermove({ ...ptr(380, 300), pointerId: 12 }); listeners.pointerup({ ...ptr(380, 300), pointerId: 12 }); listeners.pointerup({ ...ptr(300, 300), pointerId: 11 });
flush(50); assert(g.getView().zoom > z0, "pinch zooms");
listeners.dblclick(ptr(300, 300)); flush(200);
g.setPositions(pos); g.resize();

// ---- the black hole's frame rate follows how fast this computer draws
{
  const sd = Galaxy._swirlDelay;
  assert.strictEqual(sd(3, 16, 8), 66, "fast machine: ~15 frames a second");
  assert.strictEqual(sd(20, 16, 8), 160, "slower drawing: fewer frames");
  assert.strictEqual(sd(30, 16, 8), 240); assert.strictEqual(sd(44, 16, 8), 250, "never slower than 4 a second");
  assert.strictEqual(sd(60, 16, 8), 1000, "too slow: one frame a second (it keeps measuring, so it can recover)");
  assert.strictEqual(sd(0, 4, 8), 96, "nothing measured yet: a 4 GB machine starts slower"); assert.strictEqual(sd(0, 16, 2), 96, "so does a 2-core one");
  assert.strictEqual(sd(0, 0, 0), 66, "unknown machine: the usual rate until measured");
}
// ---- the 3D galaxy: drag turns and tips it, right-drag pans, zoom keeps the point under the cursor
{
  let v0 = g.getView();
  assert(Math.abs(v0.tilt - 0.95) < 1e-9 && v0.yaw === 0, "starts tilted: " + JSON.stringify(v0));
  listeners.pointerdown(ptr(300, 300)); listeners.pointermove(ptr(340, 280)); listeners.pointermove(ptr(380, 260)); listeners.pointerup(ptr(380, 260)); flush(100);
  let v1 = g.getView();
  assert(v1.yaw < 0 && v1.tilt > v0.tilt, "drag right turns it, drag up tips it towards edge-on: " + JSON.stringify(v1));
  assert.strictEqual(events.length, 0, "turning is not a click");
  listeners.pointerdown(ptr(300, 300)); listeners.pointermove(ptr(300, -3000)); listeners.pointerup(ptr(300, -3000)); flush(100);
  assert(g.getView().tilt <= 1.3 + 1e-9, "never past edge-on");
  listeners.pointerdown(ptr(300, 300)); listeners.pointermove(ptr(300, 9000)); listeners.pointerup(ptr(300, 9000)); flush(100);
  assert(g.getView().tilt >= 0, "never upside down");
  listeners.pointerdown(ptr(300, 300)); listeners.pointermove(ptr(300, 220)); listeners.pointerup(ptr(300, 220)); flush(100);
  // after turning, a click still lands on the note under it
  const s3 = g.screenOf("n3"); listeners.pointerdown(ptr(s3.x, s3.y)); listeners.pointerup(ptr(s3.x, s3.y));
  assert.deepStrictEqual(events.pop(), ["note", "n3"]);
  // right-drag (or Shift+drag) pans and doesn't turn
  g.fit(null, false); flush(5);
  v1 = g.getView();                                     // grab the hub (on the plane) and drag it: it follows the pointer
  listeners.pointerdown({ ...ptr(v1.x, v1.y), button: 2 }); listeners.pointermove(ptr(v1.x + 60, v1.y + 30)); listeners.pointerup(ptr(v1.x + 60, v1.y + 30)); flush(100);
  let v2 = g.getView();
  assert(v2.yaw === v1.yaw && v2.tilt === v1.tilt && Math.abs(v2.x - v1.x - 60) < 1 && Math.abs(v2.y - v1.y - 30) < 1, "right-drag pans with the pointer: " + JSON.stringify([v1, v2]));
  listeners.pointerdown({ ...ptr(v2.x, v2.y), shiftKey: true }); listeners.pointermove(ptr(v2.x - 20, v2.y)); listeners.pointerup(ptr(v2.x - 20, v2.y)); flush(100);
  assert(g.getView().yaw === v1.yaw && Math.abs(g.getView().x - v2.x + 20) < 1, "Shift+drag pans too");
  // a right-click without moving does nothing (no select, no background click)
  { const s = g.screenOf("n3"); listeners.pointerdown({ ...ptr(s.x, s.y), button: 2 }); listeners.pointerup({ ...ptr(s.x, s.y), button: 2 }); }
  assert.strictEqual(events.length, 0, "right-click only pans");
  // zooming at the hub keeps the hub where it is (it lies on the plane)
  v2 = g.getView();
  listeners.wheel({ ...ptr(v2.x, v2.y), deltaX: 0, deltaY: -200, deltaMode: 0, shiftKey: false, ctrlKey: true }); flush(400);
  const v3 = g.getView();
  assert(v3.zoom > v2.zoom && Math.hypot(v3.x - v2.x, v3.y - v2.y) < 1.5, "zoom keeps the point under the cursor: " + JSON.stringify([v2, v3]));
  // double-click when turned: back to the first angle
  listeners.dblclick(ptr(300, 300)); flush(400);
  const v4 = g.getView();
  assert(Math.abs(v4.tilt - 0.95) < 0.002 && Math.abs(Math.sin(v4.yaw)) < 0.002, "double-click resets the angle: " + JSON.stringify(v4));
  // a whole turn away counts as the first angle: double-click zooms again, not a reset that does nothing
  g.resetAngle(false); flush(5);
  listeners.pointerdown(ptr(100, 300)); for (let x = 100; x <= 100 + Math.round(6.283185 / 0.006); x += 50) listeners.pointermove(ptr(x, 300));
  listeners.pointermove(ptr(100 + 6.283185307 / 0.006, 300));
  { const t = performance.now(); while (performance.now() - t < 70) { /* hold still before letting go: no fling */ } }
  listeners.pointerup(ptr(100 + 6.283185307 / 0.006, 300)); flush(5);
  const zt = g.getView().zoom; listeners.dblclick(ptr(300, 300)); flush(400);
  assert(g.getView().zoom > zt * 1.5, "after a full turn, double-click zooms: " + zt + " -> " + g.getView().zoom);
  // seen from straight above it is the old flat map: a note's place on screen is just its layout position
  g.fit(null, false); flush(5);
  const gf = Galaxy.create(canvas, { ...opts, tilt: 0 }); gf.setData(D2.notes, D2.edges, D2.clusters, { keepPositions: false }); flush(5);
  const vf = gf.getView(), pf = gf.getPositions()["n7"], sf = gf.screenOf("n7");
  assert(Math.abs(sf.x - (pf.x * vf.zoom + vf.x)) < 0.6 && Math.abs(sf.y - (pf.y * vf.zoom + vf.y)) < 0.6, "flat = the 2D map");
  gf.destroy();
}

// ---- 13d shapes: the brain form (pure), then morphing in the renderer
require(path.join(__dirname, "..", "..", "moonstem", "studio", "web", "brain_points.js"));
const Shapes = require(path.join(__dirname, "..", "..", "moonstem", "studio", "web", "shapes.js"));
global.Shapes = Shapes;
{
  const N = 500, group = new Int32Array(N), stub = new Uint8Array(N), age = new Float32Array(N);
  for (let i = 0; i < N; i++) { group[i] = i % 7 === 0 ? -1 : i % 5; stub[i] = i % 17 === 0 ? 1 : 0; age[i] = i / N; }
  let t0 = Date.now();
  const a = Shapes.build("brain", { N, group, stub, age, seed: 7 }), b = Shapes.build("brain", { N, group, stub, age, seed: 7 });
  const msB = Date.now() - t0;
  assert(msB < 500, "brain took " + msB + " ms");
  assert.deepStrictEqual(Array.from(a.P), Array.from(b.P), "same input, same brain");
  assert(a.nDust >= 2000 && a.dust.length === 3 * a.nDust && a.surf.length === a.nDust);
  let inner = 0; for (const v of a.surf) if (!v) inner++;
  assert(inner > a.nDust * 0.3, "the brain is filled inside, not a shell: " + inner + " of " + a.nDust);
  assert(a.links.length > 1000 && a.links.length % 2 === 0, "a web between neighbouring points");
  for (const j of a.links) assert(j < a.nDust);
  for (const v of a.P) assert(Number.isFinite(v) && Math.abs(v) < 1.3, "point in bounds");
  // the brain fills first; past its capacity the newest notes run down the stem, top to bottom
  const big = 1200, bg = new Int32Array(big).map((_, i) => i % 5), bage = new Float32Array(big).map((_, i) => 1 - i / (big - 1));   // note i: older = lower i
  const c = Shapes.build("brain", { N: big, group: bg, stub: new Uint8Array(big), age: bage, seed: 7 });
  let lowest = -Infinity; for (let i = 0; i < c.cap; i++) lowest = Math.max(lowest, c.P[3 * i + 1]);
  for (let i = c.cap; i < big; i++) assert(Math.abs(c.P[3 * i]) < 0.32, "overflow note " + i + " is in the stem");
  for (let i = c.cap + 20; i < big; i += 20) assert(c.P[3 * i + 1] >= c.P[3 * (i - 20) + 1], "stem fills downward");
  assert(c.P[3 * (big - 1) + 1] > lowest, "past the scanned stem, notes continue below the brain");
  // each section is one region: its notes sit closer to their own centre than to the whole cortex's centre
  const centreOf = (pick) => { const c = [0, 0, 0]; let n = 0; for (let i = 0; i < N; i++) if (pick(i)) { for (let k = 0; k < 3; k++) c[k] += a.P[3 * i + k]; n++; } return c.map((v) => v / n); };
  const spread = (pick, c) => { let s = 0, n = 0; for (let i = 0; i < N; i++) if (pick(i)) { s += Math.hypot(a.P[3 * i] - c[0], a.P[3 * i + 1] - c[1], a.P[3 * i + 2] - c[2]); n++; } return s / n; };
  const cortex = (i) => !stub[i] && group[i] >= 0, all = spread(cortex, centreOf(cortex));
  let sum = 0;                                     // (the one section on the hemisphere boundary wraps round the back of both)
  for (let gI = 0; gI < 5; gI++) { const pick = (i) => cortex(i) && group[i] === gI, r = spread(pick, centreOf(pick)) / all; sum += r; assert(r < 0.9, "section " + gI + " is one region"); }
  assert(sum / 5 < 0.7, "sections are compact regions");
  assert.throws(() => Shapes.build("nope", { N: 0 }));
  console.log("brain: " + msB + " ms for 2 builds, dust " + a.nDust);

  // jellyfish: sections on the bell (wedges), placeholders and loose notes on the tentacles below it, and it pulses
  const created = new Float64Array(N).map((_, i) => 1.79e9 + i * 3600 * 7 + (i % 40 === 0 ? 86400 * 2 : 0));
  const jf = Shapes.build("jelly", { N, group, stub, age, created, seed: 7 });
  assert.deepStrictEqual(Array.from(jf.P), Array.from(Shapes.build("jelly", { N, group, stub, age, created, seed: 7 }).P));
  for (const v of jf.P) assert(Number.isFinite(v) && Math.abs(v) < 1.3);
  for (let i = 0; i < N; i++) {
    const hangs = stub[i] || group[i] < 0;
    assert.strictEqual(jf.partP[i], hangs ? 1 : 0, "note " + i + " on the right part");
    if (hangs) assert(jf.P[3 * i + 1] > 0, "tentacle notes hang below the bell");
  }
  const o1 = [0.5, -0.2, 0], o2 = [0.5, -0.2, 0];
  jf.deform(0, 0, 1, o1); jf.deform(1, 0, 1, o2);
  assert(o1[0] !== o2[0], "the bell pulses");
  assert(jf.view && jf.dust.length === 3 * jf.nDust && jf.partD.length === jf.nDust);

  // wave: x follows time, every note in its bar, the busiest bar is the tallest and is named
  const wv = Shapes.build("wave", { N, group, stub, age, created, seed: 7 });
  assert.strictEqual(wv.spin, false);
  const byTime = Array.from({ length: N }, (_, i) => i).sort((x, y) => created[x] - created[y]);
  for (let q = 1; q < N; q++) assert(wv.binOf[byTime[q]] >= wv.binOf[byTime[q - 1]], "bars follow time");
  for (let q = 1; q < N; q++) if (wv.binOf[byTime[q]] > wv.binOf[byTime[q - 1]] + 0) assert(wv.paramP[byTime[q]] > wv.paramP[byTime[q - 1]], "later bars are further right");
  const cnt = new Map(); for (const b of wv.binOf) cnt.set(b, (cnt.get(b) || 0) + 1);
  const busiest = [...cnt].sort((x, y) => y[1] - x[1])[0];
  const tallest = (b) => { let h = 0; for (let i = 0; i < N; i++) if (wv.binOf[i] === b) h = Math.max(h, Math.abs(wv.P[3 * i + 1])); return h; };
  for (const [b] of cnt) assert(tallest(b) <= tallest(busiest[0]) + 1e-6, "the busiest bar is the tallest");
  assert(wv.labels.some((l) => l.text.startsWith("busiest") && l.text.endsWith(" " + busiest[1])), "busiest bar named");
  assert(wv.labels.some((l) => /^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)/.test(l.text)), "month labels");
  assert(/ notes?$/.test(wv.bins[wv.binOf[0]].text));
  assert.strictEqual(Shapes.build("wave", { N: 0, seed: 1 }).P.length, 0, "an empty memory is fine");

  // calendar: one tower per day (taller = more notes), streaks counted right
  const today = 20800, dayS = (d) => (d * 86400 + 12 * 3600) + new Date((d * 86400 + 12 * 3600) * 1000).getTimezoneOffset() * 60;   // local noon of day d
  const cd = [today - 9, today - 8, today - 7, today - 7, today - 7, today - 1, today];   // a 3-day run, a gap, then yesterday + today
  const calIn = { N: cd.length, group: new Int32Array(cd.length), stub: new Uint8Array(cd.length), created: Float64Array.from(cd.map(dayS)), today, seed: 3 };
  const cal = Shapes.build("calendar", calIn);
  assert.deepStrictEqual(cal.streak, { best: 3, bestStart: today - 9, bestEnd: today - 7, current: 2 });
  assert.strictEqual(cal.spin, false);
  assert(cal.labels.some((l) => l.text.startsWith("longest streak 3 days") && l.text.endsWith("current 2")));
  const top = (i) => -cal.P[3 * i + 1];
  assert(Math.max(top(2), top(3), top(4)) > top(0), "the 3-note day stands taller");
  assert.strictEqual(cal.binOf[2], cal.binOf[4]); assert.notStrictEqual(cal.binOf[0], cal.binOf[1]);
  assert.strictEqual(cal.bins[cal.binOf[2]].text.endsWith("3 notes"), true);
  assert.strictEqual(Shapes.build("calendar", { N: 0, today, seed: 1 }).labels.slice(-1)[0].text, "no notes yet");
  // a note dated in the future (another computer's clock) stays on the grid, on today; notes older than a year
  // share the first cell, which says so
  const fut = Shapes.build("calendar", { ...calIn, N: 2, created: Float64Array.from([dayS(today + 30), dayS(today - 800)]) });
  const xs = Array.from(fut.dust).filter((_, q) => q % 3 === 0), xmax = Math.max(...xs);
  assert(fut.P[0] <= xmax + 0.2, "a future note stays on the grid: " + fut.P[0] + " vs " + xmax);
  assert(fut.bins[fut.binOf[0]].text.endsWith("1 note") && !fut.bins[fut.binOf[0]].text.startsWith("before"), "the future note counts on today");
  assert(fut.bins[fut.binOf[1]].text.startsWith("before "), "the first cell gathers older notes: " + fut.bins[fut.binOf[1]].text);

  // spheres: one ball per section (+ unsorted), notes of a section around its own centre, bigger sections bigger
  const sp = Shapes.build("spheres", { N, group, stub, age, names: ["Zero", "One", "Two", "Three", "Four"], seed: 7 });
  for (const v of sp.P) assert(Number.isFinite(v) && Math.abs(v) <= 1);
  assert(sp.labels.some((l) => l.text === "unsorted") && sp.labels.some((l) => l.text === "Zero"));
  const cOf = (A, pick) => { const c = [0, 0, 0]; let n = 0; for (let i = 0; i < N; i++) if (pick(i)) { for (let k = 0; k < 3; k++) c[k] += A[3 * i + k]; n++; } return c.map((v) => v / n); };
  const maxR = (A, pick, c) => { let r = 0; for (let i = 0; i < N; i++) if (pick(i)) r = Math.max(r, Math.hypot(A[3 * i] - c[0], A[3 * i + 1] - c[1], A[3 * i + 2] - c[2])); return r; };
  const in0 = (i) => !stub[i] && group[i] === 0, in1 = (i) => !stub[i] && group[i] === 1;
  const c0 = cOf(sp.P, in0), c1 = cOf(sp.P, in1), r0 = maxR(sp.P, in0, c0), r1 = maxR(sp.P, in1, c1);
  assert(Math.hypot(c0[0] - c1[0], c0[1] - c1[1], c0[2] - c1[2]) > r0 + r1, "sections are separate balls");

  // burst: the centre in the middle, then shells by number of links
  const bs = new Int32Array(N + 1), bn = [];             // a chain 0-1-2-...-9 and nothing else
  for (let i = 0; i < N; i++) { bs[i] = bn.length; if (i < 10) { if (i > 0) bn.push(i - 1); if (i < 9) bn.push(i + 1); } }
  bs[N] = bn.length;
  const bu = Shapes.build("burst", { N, group, stub, age, nbrStart: bs, nbr: Int32Array.from(bn), center: 0, seed: 7 });
  const rr = (i) => Math.hypot(bu.P[3 * i], bu.P[3 * i + 1], bu.P[3 * i + 2]);
  assert.strictEqual(rr(0), 0); assert(rr(1) < rr(2) && rr(2) < rr(3) && rr(3) < rr(50), "shells by links");
  assert.strictEqual(bu.hop[3], 3); assert.strictEqual(bu.hop[50], -1);
  assert(bu.labels[0].text.startsWith("1 link: 1"));
  const bOther = Shapes.build("burst", { N, group, stub, age, nbrStart: bs, nbr: Int32Array.from(bn), center: 5, seed: 7 });
  assert.deepStrictEqual(Array.from(bOther.dust), Array.from(bu.dust), "the rays stay put when the burst re-centres");
  const bAuto = Shapes.build("burst", { N, group, stub, age, nbrStart: bs, nbr: Int32Array.from(bn), seed: 7 });
  assert.strictEqual(bAuto.hop[bAuto.center], 0, "no selection: the best-connected note is the centre");
}
g.setShape("brain", { animate: false }); flush(5);
assert.deepStrictEqual(g.getShape(), { name: "brain", form: 1 });
const f0 = calls.fills; flush(5); g.setForm(0.4); flush(5);
assert(calls.fills > f0, "a form draws");
assert.strictEqual(g.getShape().form, 0.4);
// in a form a drag turns it instead of panning: the camera stays put
g.setForm(1); flush(20);                              // (rotation takes over past halfway)
const vForm = g.getView();
listeners.pointerdown(ptr(200, 200)); listeners.pointermove(ptr(260, 210)); listeners.pointerup(ptr(260, 210)); flush(20);
assert.strictEqual(g.getView().x, vForm.x, "drag in a form rotates, doesn't pan");
g.setShape("brain"); flush(200);                      // animated morph runs to the end
assert.strictEqual(g.getShape().form, 1);
g.setData(D.notes.slice(0, 300), D.edges, D.clusters, { keepPositions: true }); flush(5);   // new data while in a form
assert.strictEqual(g.getShape().name, "brain");
assert.deepStrictEqual(Shapes.build("brain", { N: 3, seed: 1 }).view, { y: 1.35, p: -0.12 }, "the brain has its own first angle");
for (const name of ["jelly", "wave", "calendar", "spheres", "burst"]) {                // every form draws, takes clicks, and goes back cleanly
  g.setShape(name, { animate: false }); flush(5);
  assert.strictEqual(g.getShape().name, name);
  const f1 = calls.fills; flush(3); g.highlight({ selected: "n3" }); flush(3);
  assert(calls.fills > f1, name + " draws");
}
g.setShape("burst", { animate: false }); flush(3);
g.highlight({ selected: "n40" }); flush(60);             // picking a note re-centres the burst (and the glide ends)
assert.strictEqual(queued.length, 0, "the re-centring glide finishes");
g.setShape(null, { animate: false }); flush(5);
assert.deepStrictEqual(g.getShape(), { name: null, form: 0 });
g.setForm(0.5); assert.strictEqual(g.getShape().form, 0, "slider does nothing without a form");
g.setShape("no-such-shape"); assert.strictEqual(g.getShape().name, null);
g.destroy();
console.log("galaxy check ok, frames " + frames);
