/* Moonstem Studio: the memory map.
   Data comes from Python through pywebview's bridge (window.pywebview.api), or from a snapshot
   baked into the page (window.__MOONSTEM_SNAPSHOT__) for screenshots and plain browsers. */
"use strict";

const SNAP = window.__MOONSTEM_SNAPSHOT__ || null;
const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const STAR = {
  school: "#93aaff", hobbies: "#f2a7c6", habits: "#93dcc0", projects: "#d4d8ef", writing: "#ffc79a", unsorted: "#a9adbb",
  character: "#ff9fc8", place: "#8fe6c6", group: "#c3a6ff", object: "#ffc79a", creature: "#ff8f8f",
  event: "#8fb3ff", rule: "#f0e68c", note: "#b9bdc7",
};
// Each link gets a small, fixed bend (from its id, so it never jumps between redraws).
const CURVE_LIMIT = 1500;
function bendFor(key) {
  let h = 0;
  for (let i = 0; i < key.length; i++) h = (h * 31 + key.charCodeAt(i)) | 0;
  const t = ((h >>> 0) % 1000) / 1000;                     // 0..1
  return (t < 0.5 ? -1 : 1) * (8 + 22 * Math.abs(t - 0.5) * 2);
}
const starColor = (n) => STAR[n.space || ""] || STAR[n.kind || ""] || STAR.unsorted;
const COLORS = { node: "#c3c8e0", nodeHot: "#ffffff", stub: "#7a7f92", edge: "#5d6378", edgeStrong: "#9aa1b8",
                 accent: "#f3d27a", cluster1: "#12141c", cluster2: "#1a1d27", label: "#c4c8d6",
                 faint: "#8f94a6", ground: "#08090e", text: "#f5f6fa", adjacent: "#aab5ff", section: "#7d8296" };

// ------------------------------------------------------------------------------- data access
const api = SNAP ? {
  overview: async () => SNAP.overview,
  graph: async (u) => SNAP.graphs[u] || { notes: [], edges: [], clusters: [], stats: {}, stamp: "" },
  note: async (id) => SNAP.notes[id],
  recall: async (q) => (SNAP.recall && SNAP.recall.query === q ? SNAP.recall : { query: q, hits: [], context: "", tokens: 0, budget: 1500 }),
  stamp: async (u) => (SNAP.graphs[u] || {}).stamp || "",
  rename_cluster: async (id, name) => ({ id, name }),
  create_world: async () => ({ error: "Not available in a snapshot" }),
} : {
  overview: () => window.pywebview.api.overview(),
  graph: (u) => window.pywebview.api.graph(u),
  note: (id) => window.pywebview.api.note(id),
  recall: (q, u) => window.pywebview.api.recall(q, u, 1500),
  stamp: (u) => window.pywebview.api.stamp(u),
  rename_cluster: (id, name) => window.pywebview.api.rename_cluster(id, name),
  create_world: (name, description) => window.pywebview.api.create_world(name, description),
};

const state = { universe: "real", overview: null, graph: null, selected: null, recall: null,
                filter: null, focusCluster: null, positions: {} };
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n) => Number(n || 0).toLocaleString("en-US");

function universeLabel(name) {
  if (name === "real") return "Main";
  return name.split("-").map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(" ");
}
function when(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000), now = new Date();
  const days = Math.floor((new Date(now.toDateString()) - new Date(d.toDateString())) / 864e5);
  if (days === 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 7) return `${days} days ago`;
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" });
}
function ago(ts) {
  if (!ts) return "never";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return when(ts);
}

// ------------------------------------------------------------------------------- the canvas
cytoscape.use(cytoscapeFcose);   // fCoSE: force layout that keeps nested sections from overlapping
// Zoom-dependent sizes are style functions that read VIEW, so a zoom only re-evaluates them
// (cy.style().update()) instead of adding new style rules each time, which piled up before.
const VIEW = { z: 1, layout: false };
const markScale = () => 1.6 * Math.sqrt(VIEW.z) / VIEW.z;   // dots and links shrink only partly when you zoom out
const perZoom = (px) => () => (VIEW.layout ? px : px / VIEW.z);   // labels: one on-screen size (map size during layout)
const cy = cytoscape({
  container: $("cy"),
  minZoom: 0.15,
  maxZoom: 3.5,
  boxSelectionEnabled: false,
  userZoomingEnabled: false,          // the wheel moves the page; Ctrl+wheel / pinch zooms (see below)
  autoungrabify: true,                // dragging anywhere, even on a note, moves the whole page
  style: [
    { selector: "node.note", style: {
      "width": (n) => n.data("size") * markScale(), "height": (n) => n.data("size") * markScale(), "background-color": "data(color)",
      "background-opacity": 0.92, "underlay-color": "data(color)", "underlay-opacity": 0.16, "underlay-shape": "ellipse",
      "underlay-padding": () => 2 * markScale(),
      "label": "", "color": COLORS.label, "font-family": "Inter, system-ui, sans-serif",
      "font-size": perZoom(12), "font-weight": 500, "text-valign": "bottom", "text-margin-y": perZoom(5),
      "text-wrap": "ellipsis", "text-max-width": perZoom(160),
      "text-outline-width": perZoom(3), "text-outline-color": COLORS.ground, "text-outline-opacity": 1,
      "transition-property": "background-color, opacity, border-width",   // never size: it changes on every zoom step
      "transition-duration": REDUCED ? 0 : 220,
    } },
    { selector: "node.note.labelled, node.note.hover, node.note.selected", style: { "label": "data(label)" } },
    { selector: "node.stub", style: { "background-opacity": 0, "border-width": 1.5, "border-color": COLORS.stub, "color": COLORS.faint } },
    { selector: "node.bridge", style: { "outline-width": 1.5, "outline-color": COLORS.text, "outline-offset": 3 } },
    { selector: "node.hub", style: {
      "width": 1, "height": 1, "background-opacity": 0, "border-width": 0, "events": "no",
      "label": "", "color": COLORS.section, "font-family": "Inter, system-ui, sans-serif", "font-size": 13,
      "font-weight": 600, "text-valign": "center", "text-halign": "center", "text-transform": "uppercase",
      "z-index": 0, "transition-property": "opacity", "transition-duration": REDUCED ? 0 : 220,
    } },
    { selector: "node.seclabel", style: {
      "width": 1, "height": 1, "background-opacity": 0, "border-width": 0, "events": "no", "label": "data(label)",
      "color": COLORS.section, "font-family": "Inter, system-ui, sans-serif", "font-size": perZoom(11), "font-weight": 600,
      "text-transform": "uppercase", "text-valign": "top", "text-halign": "center", "z-index": 1,
      "transition-property": "opacity", "transition-duration": REDUCED ? 0 : 220,
    } },
    { selector: "node.seclabel.faded", style: { "opacity": 0.3 } },
    { selector: "node.seclabel.muted", style: { "label": "" } },
    { selector: "node.note.pulse", style: { "border-width": 3, "border-color": COLORS.accent } },
    { selector: "edge", style: {
      "width": (e) => (0.6 + (e.data("weight") || 0)) * 0.7 * markScale(), "line-color": "data(color)", "curve-style": "straight",
      "opacity": 0.32, "transition-property": "line-color, opacity, width", "transition-duration": REDUCED ? 0 : 220,
    } },
    { selector: "edge.curved", style: {          // gentle arcs, like threads (only on smaller maps: curves cost more to draw)
      "curve-style": "unbundled-bezier", "control-point-distances": "data(bend)", "control-point-weights": 0.5 } },
    { selector: "edge.strong", style: { "opacity": 0.55, "width": (e) => (1.1 + 1.3 * (e.data("weight") || 0)) * 0.7 * markScale() } },
    { selector: "node.note.hover", style: { "color": COLORS.text, "background-color": COLORS.nodeHot, "z-index": 20 } },
    { selector: "node.note.selected", style: { "border-width": 2, "border-color": COLORS.text, "background-color": COLORS.nodeHot, "color": COLORS.text, "z-index": 30 } },
    { selector: "node.note.neighbor", style: { "color": COLORS.text, "background-color": COLORS.adjacent } },
    { selector: "edge.neighbor", style: { "line-color": COLORS.adjacent } },
    { selector: ".faded", style: { "opacity": 0.14 } },
    { selector: "node.hub.faded", style: { "opacity": 0.35 } },
    { selector: "edge.tether, edge.tether.faded, edge.tether.lit", style: { "opacity": 0, "events": "no", "width": 0.1 } },   // last: always invisible
    { selector: "node.note.lit", style: { "background-color": COLORS.accent, "underlay-color": COLORS.accent, "underlay-opacity": 0.35,
      "color": COLORS.text, "opacity": 1, "z-index": 25 } },
    { selector: "node.note.hover, node.note.selected", style: { "underlay-opacity": 0.32 } },
    { selector: "edge.lit", style: { "line-color": COLORS.accent, "opacity": 0.9, "width": () => 1.6 * markScale(), "z-index": 24 } },
  ],
});

// Dots scale with the map, like stars in a star chart: zoomed out they become a fine point cloud,
// zoomed in they grow. Labels keep one on-screen size at every zoom (like a map). Which labels show is decided
// by greedy collision culling: notes in priority order (selected, recalled, important, well
// connected) each get their label only if it doesn't overlap a label already placed.
const measure = document.createElement("canvas").getContext("2d");
const textWidth = (t) => { measure.font = '500 12px Inter, system-ui, sans-serif'; return measure.measureText(t).width; };

function updateLabels() {
  restyleForZoom();
  placeSectionLabels();
  placeLabels();
}

// Measured label widths are kept, so each label's text is measured once, not on every zoom.
const widthCache = new Map();
function labelWidth(t, upper) {
  const k = (upper ? "U" : "") + t;
  let w = widthCache.get(k);
  if (w === undefined) { w = textWidth(upper ? t.toUpperCase() : t); widthCache.set(k, w); }
  return w;
}
// A grid of 64 px cells: a new label is only checked against the boxes in the cells it touches,
// not against every box placed so far.
function boxGrid() {
  const cells = new Map(), S = 64;
  const each = (b, f) => {
    for (let gx = Math.floor(b.x1 / S); gx <= Math.floor(b.x2 / S); gx++)
      for (let gy = Math.floor(b.y1 / S); gy <= Math.floor(b.y2 / S); gy++) if (f(gx + "," + gy)) return true;
    return false;
  };
  return {
    add: (b) => { each(b, (k) => { let c = cells.get(k); if (!c) cells.set(k, (c = [])); c.push(b); }); },
    hits: (a, id) => each(a, (k) => (cells.get(k) || []).some((b) => b.owner !== id && a.x1 < b.x2 && a.x2 > b.x1 && a.y1 < b.y2 && a.y2 > b.y1)),
  };
}

function placeLabels() {
  const nodes = cy.nodes(".note");
  const pri = (n) => (n.hasClass("selected") ? 1000 : 0) + (n.hasClass("lit") ? 500 : 0) + (n.hasClass("neighbor") ? 200 : 0)
                     + n.data("importance") * 10 + Math.min(10, n.data("degree") * 2);
  const vw = cy.width(), vh = cy.height(), M = 40, z = cy.zoom();
  const grid = boxGrid();
  // every dot on screen is an obstacle too, so a label never sits on top of another note; off-screen
  // notes are skipped (nobody sees their labels)
  const items = [];
  nodes.forEach((n) => {
    const p = n.renderedPosition();
    if (p.x < -M || p.x > vw + M || p.y < -M || p.y > vh + M) { items.push({ n, off: true }); return; }
    const r = n.renderedWidth() / 2;
    grid.add({ x1: p.x - r - 2, x2: p.x + r + 2, y1: p.y - r - 2, y2: p.y + r + 2, owner: n.id() });
    items.push({ n, p, r, pri: pri(n) });
  });
  const shown = boxGrid(), geo = sectionGeometry();
  cy.nodes(".seclabel").filter((l) => geo.get(l.data("cid")))
    .sort((a, b) => geo.get(b.data("cid")).count - geo.get(a.data("cid")).count)
    .forEach((l) => {
      const p = l.renderedPosition(), w = labelWidth(l.data("label"), true) * 0.95 + 8;
      const box = { x1: p.x - w / 2, x2: p.x + w / 2, y1: p.y - 16, y2: p.y + 2, owner: l.id() };
      const clash = shown.hits(box, l.id());
      l.toggleClass("muted", clash);
      if (!clash) { shown.add(box); grid.add(box); }
    });
  items.sort((a, b) => (b.pri || 0) - (a.pri || 0));
  cy.batch(() => {
    for (const it of items) {
      const n = it.n;
      let keep = n.hasClass("selected");
      if (!it.off && !keep && (z >= LABEL_ZOOM || n.hasClass("lit"))) {
        // only the selected note always shows; zoomed far out, only recalled notes keep a name (the sections name the rest)
        const w = Math.min(160, labelWidth(n.data("label"))) + 6, top = it.p.y + it.r + 4;
        const box = { x1: it.p.x - w / 2, x2: it.p.x + w / 2, y1: top, y2: top + 16, owner: n.id() };
        keep = !grid.hits(box, n.id());
        if (keep) grid.add(box);
      }
      if (n.hasClass("labelled") !== keep) { n.toggleClass("labelled", keep); n.toggleClass("unlabelled", !keep); }
    }
  });
}
function restyleForZoom() {
  VIEW.z = cy.zoom();
  cy.style().update();
}
// While a zoom is moving, nothing is restyled: the map just scales, which is the cheapest frame there is.
// Dot sizes, label sizes and which labels show catch up once it has been still for a moment.
let labelTimer = null;
cy.on("zoom", () => {
  clearTimeout(labelTimer);
  labelTimer = setTimeout(updateLabels, 140);
});

const LABEL_ZOOM = 0.45;
function noteSize(n) {                                 // map units: about 3-8.5 px at 100% zoom
  if (n.stub) return 3;
  return +(3 + n.importance * 2.5 + Math.min(3, Math.sqrt(n.degree) * 1.1)).toFixed(1);
}

// Every element has a stable id, so a refresh can change just what changed (no full redraw).
function buildElements(g) {
  const els = [];
  const clusterIds = new Set(g.clusters.map((c) => c.id));
  for (const c of g.clusters) {                          // a section: an invisible hub, its name floating faintly
    els.push({ group: "nodes", classes: `hub${c.parent && clusterIds.has(c.parent) ? "" : " top"}`,
               data: { id: `h:${c.id}`, label: c.name, cid: c.id } });
    if (c.parent && clusterIds.has(c.parent))
      els.push({ group: "edges", classes: "tether", data: { color: "#000000", id: `t:h:${c.id}`, source: `h:${c.id}`, target: `h:${c.parent}` } });
  }
  for (const c of g.clusters) {
    if (!(c.parent && clusterIds.has(c.parent)))
      els.push({ group: "nodes", classes: "seclabel", data: { id: `l:${c.id}`, label: c.name, cid: c.id } });
  }
  const loose = g.clusters.length ? g.notes.filter((n) => !n.cluster || !clusterIds.has(n.cluster)) : [];
  if (loose.length > 1) {
    els.push({ group: "nodes", classes: "hub", data: { id: "h:__loose", label: "", cid: "__loose" } });
    els.push({ group: "nodes", classes: "seclabel", data: { id: "l:__loose", label: "Not in a section yet", cid: "__loose" } });
  }
  for (const n of g.notes) {
    els.push({ group: "nodes", classes: ["note", n.stub && "stub", n.bridge && "bridge"].filter(Boolean).join(" "),
               data: { id: n.id, label: n.title, size: noteSize(n), space: n.space, kind: n.kind, importance: n.importance,
                       color: n.stub ? COLORS.stub : starColor(n),
                       degree: n.degree, cluster: n.cluster || null, updated: n.updated },
               position: state.positions[n.id] ? { ...state.positions[n.id] } : undefined });
    const home = n.cluster && clusterIds.has(n.cluster) ? n.cluster : (loose.length > 1 ? "__loose" : null);
    if (home)                                             // the pull that keeps a section together, instead of a box
      els.push({ group: "edges", classes: "tether", data: { color: "#000000", id: `t:${n.id}`, source: n.id, target: `h:${home}` } });
  }
  const seen = {};
  const tint = {};                                        // each link takes its source note's colour, faintly
  for (const n of g.notes) tint[n.id] = n.stub ? COLORS.stub : starColor(n);
  const curved = g.edges.length <= CURVE_LIMIT;           // arcs look like threads, but cost more to draw
  for (const e of g.edges) {
    const key = `e:${e.source}>${e.target}:${e.rel}`;
    seen[key] = (seen[key] || 0) + 1;
    const cls = [e.origin === "auto" ? "" : "strong", curved ? "curved" : ""].filter(Boolean).join(" ");
    els.push({ group: "edges", classes: cls,
               data: { id: seen[key] > 1 ? `${key}#${seen[key]}` : key, source: e.source, target: e.target, weight: e.weight, rel: e.rel,
                       bend: bendFor(key), color: tint[e.source] || COLORS.edge } });
  }
  return els;
}

// the notes of a section (and of its sub-sections)
function clusterNotes(cid) {
  if (cid === "__loose") {
    const known = new Set(state.graph.clusters.map((k) => k.id));
    return cy.nodes(".note").filter((n) => !known.has(n.data("cluster")));
  }
  const ids = new Set([cid, ...state.graph.clusters.filter((k) => k.parent === cid).map((k) => k.id)]);
  return cy.nodes(".note").filter((n) => ids.has(n.data("cluster")));
}

// each section's name sits just above its group of notes. Where each group is only changes when notes
// move or are added, so its bounding box is worked out once and kept until then.
let SECTION_GEO = null;
cy.on("add remove position", () => { SECTION_GEO = null; });
function sectionGeometry() {
  if (SECTION_GEO) return SECTION_GEO;
  SECTION_GEO = new Map();
  cy.nodes(".seclabel").forEach((l) => {
    const group = clusterNotes(l.data("cid"));
    SECTION_GEO.set(l.data("cid"), group.length ? { bb: group.boundingBox({ includeLabels: false }), count: group.length } : null);
  });
  return SECTION_GEO;
}
function placeSectionLabels() {
  const z = cy.zoom(), geo = sectionGeometry();
  cy.batch(() => {
    cy.nodes(".seclabel").forEach((l) => {
      const g = geo.get(l.data("cid"));
      if (!g) { l.style("display", "none"); return; }
      l.style("display", "element");
      l.position({ x: (g.bb.x1 + g.bb.x2) / 2, y: g.bb.y1 - 10 / z });
    });
  });
  SECTION_GEO = geo;          // moving the labels themselves doesn't change the groups
}

function runLayout(keep) {
  const notes = cy.nodes(".note");
  if (!notes.length) return;
  // lay out with every label showing, so the layout reserves room for them; extras hide afterwards
  VIEW.layout = true;
  cy.style().update();
  notes.addClass("labelled");
  const layout = cy.elements().not(".seclabel").layout({
    name: "fcose", quality: "proof", randomize: !keep, animate: keep && !REDUCED, animationDuration: 500,
    fit: !keep, padding: 56, nodeDimensionsIncludeLabels: true, uniformNodeDimensions: false,
    packComponents: true, nodeRepulsion: (n) => (n.hasClass("hub") ? 1500 : 3800),
    idealEdgeLength: (e) => (e.hasClass("tether") ? 34 : 48), edgeElasticity: (e) => (e.hasClass("tether") ? 0.8 : 0.45),
    gravity: 0.5, gravityRange: 2.4, numIter: 2600,
    tile: true, tilingPaddingVertical: 10, tilingPaddingHorizontal: 12, nodeSeparation: 36, componentSpacing: 70,
  });
  layout.one("layoutstop", () => {
    cy.nodes(".note, .hub").forEach((n) => { state.positions[n.id()] = { ...n.position() }; });
    notes.removeClass("labelled");
    VIEW.layout = false;
    if (!keep) fitAll(false);
    updateLabels();
  });
  layout.run();
}

function fitAll(animate = true) {
  const target = state.focusCluster ? clusterNotes(state.focusCluster) : cy.nodes(".note");
  if (!target.length) return;
  if (animate && !REDUCED) cy.animate({ fit: { eles: target, padding: 70 }, duration: 380, easing: "ease-out-cubic" });
  else cy.fit(target, 70);
}

// ------------------------------------------------------------------------------- loading
async function loadGraph(keepPositions) {
  const g = await api.graph(state.universe);
  const newIds = g.notes.filter((n) => !state.positions[n.id]).map((n) => n.id);
  state.graph = g;
  // place new notes next to something they link to, so the map grows instead of reshuffling
  if (keepPositions && newIds.length) {
    for (const id of newIds) {
      const e = g.edges.find((x) => (x.source === id && state.positions[x.target]) || (x.target === id && state.positions[x.source]));
      const anchor = e ? state.positions[e.source === id ? e.target : e.source] : null;
      if (anchor) state.positions[id] = { x: anchor.x + (Math.random() - 0.5) * 60, y: anchor.y + (Math.random() - 0.5) * 60 };
    }
  }
  const els = buildElements(g);
  if (!keepPositions || !cy.nodes(".note").length) {
    cy.batch(() => { cy.elements().remove(); cy.add(els); });
    runLayout(false);
  } else {
    const changed = applyDiff(els);
    const unplaced = cy.nodes(".note, .hub").filter((n) => !state.positions[n.id()]);
    if (unplaced.length > 3) runLayout(true);             // lots of new notes: settle them gently
    else {
      unplaced.forEach((n) => {                          // a few: drop each next to its section or a linked note
        const near = n.hasClass("hub") ? cy.nodes(".note").filter((x) => x.data("cluster") === n.data("cid")) :
          n.neighborhood("node").filter((x) => state.positions[x.id()]);
        const c = near.length ? near.boundingBox() : cy.extent();
        const pos = { x: (c.x1 + c.x2) / 2 + (Math.random() - 0.5) * 40, y: (c.y1 + c.y2) / 2 + (Math.random() - 0.5) * 40 };
        n.position(pos);
        state.positions[n.id()] = pos;
      });
      updateLabels();
    }
    pulse(changed);
  }
  renderEmpty();
  renderSidebar();
  renderMeta();
  applyHighlights();
  if (state.selected && !g.notes.some((n) => n.id === state.selected.id)) state.selected = null;
}

// Change only what differs from what's on screen. Returns the notes that are new or changed.
function applyDiff(els) {
  const want = new Map(els.map((e) => [e.data.id, e]));
  const changed = [], added = [];
  // leaving is quicker than arriving: gone notes fade out in 150 ms, then go
  const gone = cy.elements().filter((el) => !want.has(el.id()));
  if (REDUCED) gone.remove();
  else gone.animate({ style: { opacity: 0 } }, { duration: 150, easing: "ease-out-cubic", complete: () => gone.remove() });
  cy.batch(() => {
    for (const e of els) {
      const el = cy.getElementById(e.data.id);
      if (!el.length) {
        added.push(cy.add(e));
        if (e.group === "nodes" && e.classes.includes("note")) changed.push(e.data.id);
        continue;
      }
      if (e.group === "nodes") {
        const before = el.data("updated");
        el.data(e.data);
        el.classes(e.classes);
        if (e.classes.includes("note") && before !== e.data.updated) changed.push(e.data.id);
      } else {
        el.data({ weight: e.data.weight, rel: e.data.rel });
        el.classes(e.classes);
      }
    }
  });
  // new things fade in (ease-out, 240 ms) instead of popping into place
  const fresh = cy.collection(added).not(".tether, .hub");
  if (fresh.length && !REDUCED) {
    fresh.style("opacity", 0);
    fresh.animate({ style: { opacity: 1 } }, { duration: 240, easing: "ease-out-cubic", complete: () => fresh.removeStyle("opacity") });
  }
  return cy.collection(changed.map((id) => cy.getElementById(id)));
}

// a short gold ring on just the notes that changed
function pulse(nodes) {
  if (!nodes.length || REDUCED) return;
  nodes.addClass("pulse");
  setTimeout(() => nodes.removeClass("pulse"), 1400);
}

async function switchUniverse(name) {
  state.universe = name;
  state.positions = {};
  state.selected = null;
  state.filter = null;
  state.focusCluster = null;
  $("switcher-name").textContent = universeLabel(name);
  $("switcher-kind").textContent = name === "real" ? "Universe" : "Fictional world";
  closeMenu();
  await loadGraph(false);
  if ($("ask-input").value.trim()) await runRecall($("ask-input").value.trim());
  else renderPanel();
}

// ------------------------------------------------------------------------------- highlights
function applyHighlights() {
  setTimeout(placeLabels, 0);
  cy.batch(() => {
    cy.elements().removeClass("faded lit selected neighbor hover");
    const r = state.recall;
    if (r && r.query) {
      const lit = new Set(r.hits.map((h) => h.id));
      const titleToId = new Map(state.graph.notes.map((n) => [n.title, n.id]));
      cy.elements().addClass("faded");
      for (const h of r.hits) {
        const node = cy.getElementById(h.id);
        node.removeClass("faded").addClass("lit");
        for (const w of h.why) {                         // "via <title>": light the link the energy used
          if (!w.startsWith("via ")) continue;
          const src = titleToId.get(w.slice(4));
          if (!src) continue;
          cy.getElementById(src).removeClass("faded");
          cy.edges().filter((e) => (e.source().id() === src && e.target().id() === h.id) ||
                                   (e.target().id() === src && e.source().id() === h.id))
            .removeClass("faded").addClass("lit");
        }
      }
      cy.edges().filter((e) => lit.has(e.source().id()) && lit.has(e.target().id())).removeClass("faded").addClass("lit");
      return;
    }
    if (state.filter) {
      const keep = cy.nodes(".note").filter((n) => (state.filter.type === "space" ? n.data("space") === state.filter.value : n.data("kind") === state.filter.value));
      cy.elements().addClass("faded");
      keep.removeClass("faded");
      keep.connectedEdges().filter((e) => keep.contains(e.source()) && keep.contains(e.target())).removeClass("faded");
    }
    if (state.selected) {
      const node = cy.getElementById(state.selected.id);
      node.addClass("selected").removeClass("faded");
      node.neighborhood().not(".hub, .tether, .seclabel").removeClass("faded").addClass("neighbor");
    }
  });
}

// ------------------------------------------------------------------------------- sidebar + meta
// the map sidebar: which blocks are folded (remembered), the section search, "Show all"
const SIDE_TOP = 8;
const SIDE = { query: "", all: false };
function applyFolds() {
  for (const name of ["sections", "spaces"]) {
    const open = recalled(`moonstem.fold.${name}`) !== "closed";
    document.querySelector(`[data-fold="${name}"]`).setAttribute("aria-expanded", String(open));
    $(`${name}-body`).hidden = !open;
  }
}
document.addEventListener("click", (e) => {
  const head = e.target.closest("[data-fold]");
  if (head) {
    const name = head.dataset.fold, open = head.getAttribute("aria-expanded") !== "true";
    remember(`moonstem.fold.${name}`, open ? "open" : "closed");
    applyFolds();
    return;
  }
  if (e.target.closest("[data-show-all]")) { SIDE.all = !SIDE.all; renderSidebar(); }
});
$("section-search").addEventListener("input", (e) => { SIDE.query = e.target.value; renderSidebar(); });
$("section-search").addEventListener("keydown", (e) => { if (e.key === "Escape") { e.target.value = ""; SIDE.query = ""; renderSidebar(); } });

function renderSidebar() {
  applyFolds();
  const g = state.graph;
  const sec = $("sections");
  if (!g.clusters.length) {
    const need = g.stats.min_notes_for_clusters || 30, have = g.stats.notes || 0;
    sec.innerHTML = `<div class="forming">
      <p>Sections form on their own once a universe has ${need} notes, and re-sort as it grows.</p>
      <div class="meter" role="meter" aria-valuemin="0" aria-valuemax="${need}" aria-valuenow="${have}"><i style="width:${Math.min(100, (have / need) * 100)}%"></i></div>
      <div class="meter-label"><span>${fmt(have)} notes</span><span>${fmt(need)} needed</span></div></div>`;
  } else {
    // biggest first; a search narrows them (by section name or the notes inside); top 8 until "Show all"
    const kids = (pid) => g.clusters.filter((c) => c.parent === pid);
    const q = (SIDE.query || "").trim().toLowerCase();
    const titles = (cid) => g.notes.filter((n) => n.cluster === cid || kids(cid).some((k) => k.id === n.cluster)).map((n) => n.title.toLowerCase());
    const matches = (c) => !q || c.name.toLowerCase().includes(q) || titles(c.id).some((t) => t.includes(q));
    const tops = g.clusters.filter((c) => !c.parent).sort((a, b) => b.size - a.size).filter(matches);
    const shown = q || SIDE.all ? tops : tops.slice(0, SIDE_TOP);
    const row = (c, child) => `<li><button class="section-row${child ? " child" : ""}" data-cluster="${esc(c.id)}" aria-pressed="${state.focusCluster === c.id}">
        <span class="name">${esc(c.name)}</span><span class="count">${fmt(c.size)}</span></button></li>`;
    const more = !q && tops.length > SIDE_TOP
      ? `<button type="button" class="text-button show-all" data-show-all>${SIDE.all ? "Show fewer" : `Show all ${fmt(tops.length)}`}</button>` : "";
    sec.innerHTML = (shown.length ? `<ul class="section-list">${shown.map((c) => row(c) + kids(c.id).map((k) => row(k, true)).join("")).join("")}</ul>`
      : `<p class="muted-note">No section matches “${esc(SIDE.query)}”.</p>`) + more;
  }
  $("sections-count").textContent = g.clusters.filter((c) => !c.parent).length || "";
  $("section-search").hidden = g.clusters.filter((c) => !c.parent).length <= SIDE_TOP;
  // spaces in real life; kinds in a fictional world (worlds have no spaces)
  const isReal = state.universe === "real";
  $("spaces-title").textContent = isReal ? "Spaces" : "Kinds";
  const counts = {};
  for (const n of g.notes) {
    if (n.stub) continue;
    const key = isReal ? (n.space || "unsorted") : n.kind;
    counts[key] = (counts[key] || 0) + 1;
  }
  const keys = isReal ? ["school", "hobbies", "habits", "projects", "writing", ...Object.keys(counts).filter((k) => !["school", "hobbies", "habits", "projects", "writing"].includes(k))]
                      : Object.keys(counts).sort((a, b) => counts[b] - counts[a]);
  $("spaces").innerHTML = keys.length ? keys.map((k) => {
    const active = state.filter && state.filter.value === k;
    return `<li><button class="space-row" data-filter="${esc(k)}" aria-pressed="${active}">
      <span class="name"><i class="star-dot" style="--c:${STAR[k] || STAR.unsorted}"></i>${esc(k.charAt(0).toUpperCase() + k.slice(1))}</span><span class="count">${counts[k] ? fmt(counts[k]) : "—"}</span></button></li>`;
  }).join("") : `<li class="muted-note">No notes in this world yet.</li>`;
}

function renderMeta() {
  const s = state.graph.stats;
  const latest = Math.max(0, ...state.graph.notes.map((n) => n.updated || 0));
  $("topbar-meta").innerHTML = `<b>${fmt(s.notes)}</b> notes · <b>${fmt(s.links)}</b> links · updated ${ago(latest)}`;
}

function renderEmpty() {
  const el = $("canvas-empty");
  if (state.graph.notes.length) { el.hidden = true; return; }
  el.hidden = false;
  el.innerHTML = state.universe === "real"
    ? `<div><strong>Nothing remembered yet</strong>Notes appear here as Claude or OpenCode saves them.</div>`
    : `<div><strong>${esc(universeLabel(state.universe))} is empty</strong>Lore you save for this world will appear here.</div>`;
}

// ------------------------------------------------------------------------------- panel views
const panel = $("panel");
function show(html) {
  panel.innerHTML = `<div class="panel-inner enter">${html}</div>`;
  panel.scrollTop = 0;
}

function renderPanel() {
  if (state.recall && state.recall.query) return renderRecall();
  if (state.selected && state.selected.type === "cluster") return renderCluster(state.selected.id);
  if (state.selected) return renderNote(state.selected.id);
  renderOverview();
}

// panel blocks that fold open/shut (remembered), and the button that hides the whole panel on the map
const foldOpen = (name) => (recalled(`moonstem.box.${name}`) === "closed" ? "" : " open");
document.addEventListener("toggle", (e) => {
  const box = e.target.closest && e.target.closest("[data-fold-box]");
  if (box) remember(`moonstem.box.${box.dataset.foldBox}`, box.open ? "open" : "closed");
}, true);
function applyPanelHidden() {
  const hidden = recalled("moonstem.panel") === "hidden";
  document.body.classList.toggle("panel-hidden", hidden);
  const b = $("panel-toggle");
  b.setAttribute("aria-pressed", String(hidden));
  b.setAttribute("aria-label", hidden ? "Show the side panel" : "Hide the side panel");
  b.title = b.getAttribute("aria-label");
  cy.resize();
}
$("panel-toggle").addEventListener("click", () => {
  remember("moonstem.panel", recalled("moonstem.panel") === "hidden" ? "shown" : "hidden");
  applyPanelHidden();
});

function renderOverview() {
  const g = state.graph, s = g.stats;
  const u = (state.overview.universes || []).find((x) => x.name === state.universe) || {};
  const recent = g.notes.filter((n) => !n.stub).sort((a, b) => b.updated - a.updated).slice(0, 6);
  show(`
    <div><h2>${esc(universeLabel(state.universe))}</h2>
      <p class="meta">${esc(state.universe === "real" ? "Everything that isn't a story world" : (u.description || "A fictional world"))}</p></div>
    <div class="stat-grid">
      <div class="stat"><div class="value">${fmt(s.notes)}</div><div class="label">Notes</div></div>
      <div class="stat"><div class="value">${fmt(s.links)}</div><div class="label">Links</div></div>
      <div class="stat"><div class="value">${s.clusters ? fmt(s.top_clusters) : "—"}</div><div class="label">Sections</div></div>
      <div class="stat"><div class="value">${s.clusters ? fmt(s.bridges) : "—"}</div><div class="label">Bridges</div></div>
    </div>
    <details class="fold-box" data-fold-box="recent"${foldOpen("recent")}><summary><h3>Recently changed</h3></summary>
      ${recent.length ? `<ul class="rows">${recent.map((n) => `<li><button class="row-button" data-note="${esc(n.id)}">
        <span class="row-title">${esc(n.title)}</span><span class="row-sub">${esc(n.space ? n.space.charAt(0).toUpperCase() + n.space.slice(1) : (state.universe === "real" ? "Unsorted" : n.kind))}</span>
        <span class="row-value">${when(n.updated)}</span></button></li>`).join("")}</ul>` : `<p class="muted-note">Nothing yet.</p>`}</details>
    <details class="fold-box" data-fold-box="sees"${foldOpen("sees")}><summary><h3>See what the AI sees</h3></summary>
      <p class="muted-note">Ask anything in the bar above. The notes your AI would recall light up in moonlight, with the links the search travelled along, and the exact memory block it would receive.</p></details>`);
}

async function renderNote(id) {
  const n = await api.note(id);
  if (!n) return renderOverview();
  const kws = [...(n.keywords || [])];
  show(`
    <div><h2>${esc(n.title)}</h2>
      <p class="meta">${esc(n.space || universeLabel(n.universe))}<span class="sep">·</span>${esc(n.kind)}<span class="sep">·</span>updated ${when(n.updated)}</p></div>
    ${n.body ? `<p class="body-text">${esc(n.body)}</p>` : `<p class="summary">${n.kind === "stub" ? "A placeholder: something a note links to with [[" + esc(n.title) + "]] that hasn't been written yet." : esc(n.summary)}</p>`}
    ${(n.tags.length || kws.length) ? `<div class="chips">${n.tags.map((t) => `<span class="chip">#${esc(t)}</span>`).join("")}${kws.map((k) => `<span class="chip">${esc(k)}</span>`).join("")}</div>` : ""}
    <div><h3>Links</h3>
      ${n.links.length ? `<ul class="rows">${n.links.map((l) => `<li><button class="row-button" data-note="${esc(l.id)}">
        <span class="row-title">${esc(l.title)}</span>
        <span class="row-sub">${l.dir === "out" ? "" : "from "}${esc(l.rel.replace(/_/g, " "))} · ${l.origin === "auto" ? "automatic" : l.origin === "wikilink" ? "[[link]]" : "deliberate"}</span>
        <span class="row-value">${l.weight.toFixed(2)}</span></button></li>`).join("")}</ul>` : `<p class="muted-note">No links yet. Similar notes link up automatically as they're saved.</p>`}</div>
    ${n.clusters.length ? `<div><h3>Sections</h3>${n.clusters.map((c) => `<div class="strength">
        <span class="row-title">${esc(c.name)}${c.primary ? "" : ""}</span>
        <span class="bar"><i style="width:${Math.round(c.strength * 100)}%"></i></span>
        <span class="pct">${Math.round(c.strength * 100)}%</span></div>`).join("")}</div>` : ""}
    <div><h3>History</h3><p class="muted-note">Saved ${when(n.created)}${n.version > 1 ? `, edited ${n.version - 1} time${n.version > 2 ? "s" : ""}` : ""}${n.source ? ` · from ${esc(n.source)}` : ""} · recalled ${fmt(n.hits)} time${n.hits === 1 ? "" : "s"}</p></div>`);
}

function renderCluster(cid) {
  const c = state.graph.clusters.find((x) => x.id === cid);
  if (!c) return renderOverview();
  const members = state.graph.notes.filter((n) => n.cluster === cid || state.graph.clusters.some((k) => k.parent === cid && k.id === n.cluster));
  const spaces = Object.entries(c.spaces || {});
  show(`
    <div><h2>${esc(c.name)}</h2><p class="meta">${c.level === 1 ? "Section" : "Sub-section"}<span class="sep">·</span>${fmt(c.size)} notes</p></div>
    <div class="chips">${c.signature.map((w) => `<span class="chip">${esc(w)}</span>`).join("")}</div>
    <div><h3>Name it</h3>
      <p class="muted-note">Named automatically from its most telling words. A name you give survives every re-sort.</p>
      <form class="rename" data-rename="${esc(c.id)}"><input name="name" value="${esc(c.name)}" aria-label="Section name"><button class="button-primary" type="submit">Save</button></form></div>
    ${spaces.length > 1 ? `<div><h3>Spaces</h3>${spaces.map(([k, v]) => `<div class="strength"><span class="row-title">${esc(k)}</span>
        <span class="bar"><i style="width:${Math.round((v / c.size) * 100)}%"></i></span><span class="pct">${fmt(v)}</span></div>`).join("")}</div>` : ""}
    <div><h3>Notes</h3><ul class="rows">${members.slice(0, 12).map((n) => `<li><button class="row-button" data-note="${esc(n.id)}">
      <span class="row-title">${esc(n.title)}</span><span class="row-sub">${n.bridge ? "bridge to another section" : esc(n.space || n.kind)}</span>
      <span class="row-value">${when(n.updated)}</span></button></li>`).join("")}</ul>
      ${members.length > 12 ? `<p class="muted-note">and ${fmt(members.length - 12)} more</p>` : ""}</div>`);
}

function renderRecall() {
  const r = state.recall;
  if (!r.hits.length) {
    show(`<div><h2>No memories about this</h2>
      <p class="meta">${esc(r.query)}</p></div>
      <p class="summary">Nothing in ${esc(universeLabel(state.universe))} is close enough. The AI would be told the memory doesn't know, so it can ask you and save the answer.</p>`);
    return;
  }
  const top = Math.max(...r.hits.map((h) => h.score));
  const pct = Math.min(100, (r.tokens / r.budget) * 100);
  const loose = r.relevance < 0.25;
  show(`
    <div class="recall-head"><h2>What the AI would get</h2></div>
    <p class="meta">${fmt(r.hits.length)} notes recalled in ${fmt(r.ms || 0)} ms${loose ? "<span class=\"sep\">·</span>loose matches only" : ""}</p>
    <div class="tokens"><div class="meter"><i style="width:${pct}%"></i></div>
      <div class="tokens-line"><span><b>${fmt(r.tokens)}</b> tokens</span><span>of a ${fmt(r.budget)} budget</span></div></div>
    <div><h3>Recalled, best first</h3>${r.hits.map((h) => `<button class="row-button hit" data-note="${esc(h.id)}">
      <span class="row-title">${esc(h.title)}</span><span class="score"><i style="width:${Math.max(6, (h.score / top) * 100)}%"></i></span>
      <span class="why">${h.why.map((w) => `<span>${esc(w)}</span>`).join("")}</span></button>`).join("")}</div>
    <div><h3>Exact memory block</h3><pre class="context">${esc(r.context)}</pre></div>`);
}

// ------------------------------------------------------------------------------- recall
let recallTimer = null, recallSeq = 0;
async function runRecall(q) {
  const seq = ++recallSeq;
  if (!q) { state.recall = null; applyHighlights(); renderPanel(); return; }
  const r = await api.recall(q, state.universe);
  if (seq !== recallSeq) return;                    // a newer question is already on its way
  state.recall = r;
  applyHighlights();
  renderRecall();
  const lit = cy.nodes(".lit");
  if (lit.length) {
    if (REDUCED) { cy.fit(lit.union(lit.neighborhood()), 90); updateLabels(); }
    else cy.animate({ fit: { eles: lit.union(lit.neighborhood()), padding: 90 }, duration: 420, easing: "ease-out-cubic", complete: updateLabels });
  }
}
$("ask-input").addEventListener("input", (e) => {
  const q = e.target.value.trim();
  $("ask-clear").hidden = !q;
  clearTimeout(recallTimer);
  recallTimer = setTimeout(() => runRecall(q), 380);
});
$("ask").addEventListener("submit", (e) => { e.preventDefault(); clearTimeout(recallTimer); runRecall($("ask-input").value.trim()); });
$("ask-clear").addEventListener("click", () => { $("ask-input").value = ""; $("ask-clear").hidden = true; runRecall(""); fitAll(); $("ask-input").focus(); });

// ------------------------------------------------------------------------------- interactions
cy.on("tap", "node.note", (e) => select({ type: "note", id: e.target.id() }));
cy.on("tap", (e) => { if (e.target === cy) select(null); });
cy.on("mouseover", "node.note", (e) => { e.target.addClass("hover"); $("cy").style.cursor = "pointer"; });
cy.on("mouseout", "node.note", (e) => { e.target.removeClass("hover"); $("cy").style.cursor = ""; });
// Momentum. Zooming adds speed instead of jumping, and the speed fades out by friction, so a hard
// pinch or a fast Ctrl+scroll keeps gliding a little after you let go. A drag that ends while the map is
// still moving flings it the same way. One animation loop runs only while something is moving.
const MOTION = (() => {
  const ZOOM_PER_DELTA = 0.00003;      // log-zoom speed (per ms) added by each wheel unit; one notch = about the old step
  const FRICTION = 0.9;                // speed kept per 60 fps frame
  let zv = 0, at = { x: 0, y: 0 }, pv = { x: 0, y: 0 }, raf = null, last = 0;
  let dragging = false, samples = [];
  function step(now) {
    const dt = Math.min(48, now - last || 16.7);
    last = now;
    const keep = Math.pow(FRICTION, dt / 16.7);
    if (zv) {
      const z0 = cy.zoom();
      const level = Math.min(cy.maxZoom(), Math.max(cy.minZoom(), z0 * Math.exp(zv * dt)));
      cy.zoom({ level, renderedPosition: at });
      zv = level === z0 || Math.abs(zv) < 0.00002 ? 0 : zv * keep;   // stop at a zoom limit or when it has faded
    }
    if (pv.x || pv.y) {
      cy.panBy({ x: pv.x * dt, y: pv.y * dt });
      pv = { x: pv.x * keep, y: pv.y * keep };
      if (Math.hypot(pv.x, pv.y) < 0.02) pv = { x: 0, y: 0 };
    }
    raf = zv || pv.x || pv.y ? requestAnimationFrame(step) : null;
  }
  const run = () => { if (!raf) { last = performance.now(); raf = requestAnimationFrame(step); } };
  function zoomBy(delta, point) {
    at = point;
    zv = Math.max(-0.02, Math.min(0.02, zv + delta * ZOOM_PER_DELTA));
    run();
  }
  // Pinch: zoom exactly with the fingers (no added lag), track how fast they move, and when they
  // lift (no event for 70 ms) hand that speed to the glide.
  let pinchV = 0, pinchAt = 0, pinchEnd = null;
  function pinch(delta, point) {
    const now = performance.now();
    zv = 0;
    const step = delta * 0.005;                               // log-zoom for this event (the old pinch speed)
    const z0 = cy.zoom();
    cy.zoom({ level: Math.min(cy.maxZoom(), Math.max(cy.minZoom(), z0 * Math.exp(step))), renderedPosition: point });
    const dt = Math.max(4, Math.min(60, now - pinchAt || 16));
    pinchV = now - pinchAt > 120 ? step / dt : pinchV * 0.6 + (step / dt) * 0.4;   // smoothed finger speed
    pinchAt = now;
    at = point;
    clearTimeout(pinchEnd);
    pinchEnd = setTimeout(() => {
      if (Math.abs(pinchV) > 0.0004) { zv = Math.max(-0.01, Math.min(0.01, pinchV)); run(); }
      pinchV = 0;
    }, 70);
  }
  function stop() { zv = 0; pv = { x: 0, y: 0 }; clearTimeout(pinchEnd); pinchV = 0; }
  $("cy").addEventListener("pointerdown", () => { stop(); dragging = true; samples = []; });
  cy.on("pan", () => { if (dragging) { const p = cy.pan(); samples.push({ t: performance.now(), x: p.x, y: p.y }); if (samples.length > 8) samples.shift(); } });
  window.addEventListener("pointerup", () => {
    if (!dragging) return;
    dragging = false;
    const now = performance.now(), recent = samples.filter((s) => now - s.t < 100);
    if (REDUCED || recent.length < 2 || now - recent[recent.length - 1].t > 50) return;   // it had already stopped
    const a = recent[0], b = recent[recent.length - 1], dt = Math.max(8, b.t - a.t);
    const v = { x: (b.x - a.x) / dt, y: (b.y - a.y) / dt };
    if (Math.hypot(v.x, v.y) < 0.3) return;                                         // a slow drag just stops
    pv = v;
    run();
  });
  return { zoomBy, pinch, stop };
})();

// Move it like a page: the wheel / two-finger scroll pans, Shift+wheel pans sideways,
// Ctrl+wheel (and a trackpad pinch, which arrives as Ctrl+wheel) zooms around the pointer.
$("cy").addEventListener("wheel", (e) => {
  e.preventDefault();
  const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? $("cy").clientHeight : 1;
  if (e.ctrlKey || e.metaKey) {
    const rect = $("cy").getBoundingClientRect();
    const at = { x: e.clientX - rect.left, y: e.clientY - rect.top };
    if (REDUCED) {
      const level = Math.min(cy.maxZoom(), Math.max(cy.minZoom(), cy.zoom() * Math.exp(-e.deltaY * unit * 0.005)));
      cy.zoom({ level, renderedPosition: at });
    } else if (Math.abs(e.deltaY * unit) < 40 || !Number.isInteger(e.deltaY)) MOTION.pinch(-e.deltaY * unit, at);   // trackpad pinch: small, fractional steps
    else MOTION.zoomBy(-e.deltaY * unit, at);                                                                         // mouse wheel notch
  } else {
    MOTION.stop();
    const dx = (e.shiftKey && !e.deltaX ? e.deltaY : e.deltaX) * unit;
    const dy = (e.shiftKey && !e.deltaX ? 0 : e.deltaY) * unit;
    cy.panBy({ x: -dx, y: -dy });
  }
}, { passive: false });

function select(sel) {
  state.selected = sel;
  if (sel && state.recall) {                        // opening a note leaves the recall view
    state.recall = null;
    $("ask-input").value = "";
    $("ask-clear").hidden = true;
  }
  applyHighlights();
  renderPanel();
}

document.addEventListener("click", (e) => {
  const noteBtn = e.target.closest("[data-note]");
  if (noteBtn) {
    const id = noteBtn.dataset.note;
    select({ type: "note", id });
    const n = cy.getElementById(id);
    if (n.length && !REDUCED) cy.animate({ center: { eles: n }, duration: 320, easing: "ease-out-cubic" });
    return;
  }
  const clusterBtn = e.target.closest("[data-cluster]");
  if (clusterBtn) {
    const cid = clusterBtn.dataset.cluster;
    state.focusCluster = state.focusCluster === cid ? null : cid;
    renderSidebar();
    select(state.focusCluster ? { type: "cluster", id: cid } : null);
    fitAll();
    return;
  }
  const filterBtn = e.target.closest("[data-filter]");
  if (filterBtn) {
    const v = filterBtn.dataset.filter;
    const type = state.universe === "real" ? "space" : "kind";
    state.filter = state.filter && state.filter.value === v ? null : { type, value: v };
    renderSidebar();
    applyHighlights();
  }
});

document.addEventListener("submit", async (e) => {
  const form = e.target.closest("[data-rename]");
  if (!form) return;
  e.preventDefault();
  const name = form.elements.name.value.trim();
  if (!name) return;
  await api.rename_cluster(form.dataset.rename, name);
  await loadGraph(true);
  renderPanel();
});

$("zoom-in").addEventListener("click", () => cy.animate({ zoom: { level: cy.zoom() * 1.6, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } }, duration: REDUCED ? 0 : 180 }));
$("zoom-out").addEventListener("click", () => cy.animate({ zoom: { level: cy.zoom() / 1.6, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } }, duration: REDUCED ? 0 : 180 }));
$("zoom-fit").addEventListener("click", () => fitAll());

// universe switcher
function closeMenu() { $("switcher-menu").hidden = true; $("switcher-button").setAttribute("aria-expanded", "false"); }
$("switcher-button").addEventListener("click", (e) => {
  e.stopPropagation();
  const menu = $("switcher-menu");
  if (!menu.hidden) return closeMenu();
  const us = state.overview.universes;
  const real = us.filter((u) => u.kind === "real"), worlds = us.filter((u) => u.kind === "fiction");
  const item = (u) => `<li><button role="option" data-universe="${esc(u.name)}" aria-selected="${u.name === state.universe}">
    <span>${esc(universeLabel(u.name))}</span><span class="menu-count">${fmt(u.notes)}</span></button></li>`;
  menu.innerHTML = real.map(item).join("") +
    `<li class="menu-group">Fictional worlds</li>` + worlds.map(item).join("") +
    (worlds.length ? "" : `<li class="menu-empty">None yet.</li>`) +
    `<li class="menu-new"><button type="button" data-new-world>+ New fictional world</button></li>`;
  menu.hidden = false;
  $("switcher-button").setAttribute("aria-expanded", "true");
});

// A new world starts empty on purpose: the AI helps you build it before a story is played in it.
function showNewWorldForm() {
  const menu = $("switcher-menu");
  menu.innerHTML = `<li class="menu-form">
    <form id="new-world-form" autocomplete="off">
      <label class="field-label" for="new-world-name">World name</label>
      <input class="field" id="new-world-name" placeholder="The Ashen Reach" maxlength="60" required>
      <label class="field-label" for="new-world-premise">Premise (optional)</label>
      <input class="field" id="new-world-premise" placeholder="A drowned empire, three heirs, no throne">
      <div class="form-actions"><button class="button-primary" type="submit">Create</button>
        <button class="text-button" type="button" data-cancel-world>Cancel</button></div>
      <p class="form-error" id="new-world-error" hidden></p>
    </form></li>`;
  $("new-world-name").focus();
  $("new-world-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = $("new-world-name").value.trim();
    if (!name) return;
    const r = await api.create_world(name, $("new-world-premise").value.trim());
    if (!r || r.error) {
      $("new-world-error").hidden = false;
      $("new-world-error").textContent = (r && r.error) || "Couldn't create the world.";
      return;
    }
    closeMenu();
    state.overview = await api.overview();
    if (state.overview.universes.some((u) => u.name === r.name)) await switchUniverse(r.name);
    renderPanel();
  });
}
$("switcher-menu").addEventListener("click", (e) => {
  e.stopPropagation();                       // the menu may replace its own buttons: don't let the page click close it
  const b = e.target.closest("[data-universe]");
  if (b) { switchUniverse(b.dataset.universe); return; }
  if (e.target.closest("[data-new-world]")) { showNewWorldForm(); return; }
  if (e.target.closest("[data-cancel-world]")) closeMenu();
});
document.addEventListener("click", (e) => { if (!e.target.closest(".switcher")) closeMenu(); });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { closeMenu(); if (state.selected) select(null); }
  // "/" jumps to search, but never while typing somewhere (a form): there it's just a slash
  const t = e.target;
  const typing = t && (t.closest("input, textarea, select, [contenteditable]:not([contenteditable='false'])"));
  if (e.key === "/" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey && $("ask-input").offsetParent) { e.preventDefault(); $("ask-input").focus(); }
});

// ------------------------------------------------------------------------------- live refresh
async function poll() {
  try {
    const stamp = await api.stamp(state.universe);
    if (state.graph && stamp !== state.graph.stamp) {
      state.overview = await api.overview();
      await loadGraph(true);
      if (!state.recall) renderPanel();
    }
  } catch (err) { /* the memory is busy for a moment: try again next tick */ }
}

// ------------------------------------------------------------------------------- small helpers
const W = { mode: "map" };
const remember = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* storage unavailable */ } };
const recalled = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };

// ------------------------------------------------------------------------------- deep space behind the map
// A plain <canvas> behind the whole window (the glass panels blur it): three layers of stars at
// different depths (parallax when you pan), gentle twinkle and drift, faint violet nebulae and a
// little gold dust. Kept cheap on purpose:
//   - the nebulae are painted once into a small offscreen canvas and re-painted only every ~2 s,
//     then stretched over the window (one drawImage instead of three full-window gradients a frame);
//   - small stars are squares (fillRect), only the few near ones are round, and the colour is only
//     changed when it differs from the last star's;
//   - about 24 frames a second, paused when the window is hidden or not focused, and still if the
//     system asks for reduced motion.
const SPACE = (() => {
  const canvas = $("space");
  const ctx = canvas.getContext("2d");
  const LAYERS = [                                       // far → near: more, smaller, dimmer, slower
    { count: 380, depth: 0.03, size: [0.5, 1.0], alpha: [0.16, 0.45], drift: 0.0035, round: false },
    { count: 150, depth: 0.08, size: [0.8, 1.4], alpha: [0.28, 0.7], drift: 0.007, round: false },
    { count: 40, depth: 0.16, size: [1.0, 1.9], alpha: [0.5, 0.95], drift: 0.012, round: true },
  ];
  const TINTS = ["255,255,255", "236,239,255", "214,222,255", "255,240,214", "226,231,246"];
  const NEBULAE = [                                      // slow, faint clouds of colour
    { x: 0.2, y: 0.25, r: 0.6, rgb: "110,125,230", a: 0.09, period: 140 },    // faint periwinkle
    { x: 0.8, y: 0.6, r: 0.62, rgb: "90,100,150", a: 0.08, period: 170 },     // cool grey-blue
    { x: 0.5, y: 0.98, r: 0.5, rgb: "60,75,130", a: 0.08, period: 200 },
    { x: 0.62, y: 0.32, r: 0.22, rgb: "255,210,130", a: 0.03, period: 230 },   // gold dust
  ];
  const TILE = 1600;                                     // stars live in a repeating tile, so panning never runs out
  const FRAME_MS = 41;                                   // ~24 fps: plenty for a slow sky
  const rand = (a, b) => a + Math.random() * (b - a);
  const stars = LAYERS.map((L) => Array.from({ length: L.count }, () => ({
    x: Math.random() * TILE, y: Math.random() * TILE, r: rand(...L.size), a: rand(...L.alpha),
    tint: TINTS[(Math.random() * TINTS.length) | 0], speed: rand(0.4, 1.4), phase: Math.random() * 6.28,
  })));
  const fog = document.createElement("canvas");          // the nebulae, painted small and stretched
  const fctx = fog.getContext("2d");
  let fogAt = -1e9;
  let w = 0, h = 0, dpr = 1, raf = null, last = 0, focused = document.hasFocus();

  function paintFog(t) {
    const fw = Math.max(64, Math.round(w / 6)), fh = Math.max(64, Math.round(h / 6));
    if (fog.width !== fw || fog.height !== fh) { fog.width = fw; fog.height = fh; }
    fctx.clearRect(0, 0, fw, fh);
    for (const n of NEBULAE) {
      const k = (t / n.period) * 6.283;
      const cx = (n.x + 0.04 * Math.sin(k)) * fw, cyy = (n.y + 0.03 * Math.cos(k)) * fh;
      const g = fctx.createRadialGradient(cx, cyy, 0, cx, cyy, n.r * Math.max(fw, fh));
      g.addColorStop(0, `rgba(${n.rgb},${n.a})`);
      g.addColorStop(1, `rgba(${n.rgb},0)`);
      fctx.fillStyle = g;
      fctx.fillRect(0, 0, fw, fh);
    }
  }

  function resize() {
    dpr = Math.min(2, window.devicePixelRatio || 1);
    w = window.innerWidth; h = window.innerHeight;
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`; canvas.style.height = `${h}px`;
    fogAt = -1e9;
    draw(performance.now());
  }

  function draw(now) {
    const t = REDUCED ? 0 : now / 1000;
    const pan = cy.pan(), z = cy.zoom();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#08090e";
    ctx.fillRect(0, 0, w, h);
    if (now - fogAt > 2000 || REDUCED) { paintFog(t); fogAt = now; }
    ctx.imageSmoothingEnabled = true;
    ctx.drawImage(fog, pan.x * 0.015, pan.y * 0.015, w, h);
    let style = "";
    LAYERS.forEach((L, i) => {
      const scale = 1 + (z - 1) * L.depth * 0.6;          // nearer layers grow a little more when you zoom
      const ox = pan.x * L.depth + t * L.drift * 60, oy = pan.y * L.depth + t * L.drift * 18;
      for (const s of stars[i]) {
        const x = ((s.x * scale + ox) % TILE + TILE) % TILE, y = ((s.y * scale + oy) % TILE + TILE) % TILE;
        const tw = REDUCED ? 1 : 0.72 + 0.28 * Math.sin(t * s.speed + s.phase);
        const next = `rgba(${s.tint},${(s.a * tw).toFixed(2)})`;
        if (next !== style) { ctx.fillStyle = next; style = next; }
        for (let tx = x; tx < w; tx += TILE) {
          for (let ty = y; ty < h; ty += TILE) {
            if (L.round) { ctx.beginPath(); ctx.arc(tx, ty, s.r, 0, 6.283); ctx.fill(); }
            else ctx.fillRect(tx - s.r / 2, ty - s.r / 2, s.r, s.r);
          }
        }
      }
    });
  }

  function frame(now) {
    raf = null;
    if (document.hidden || !focused) return;
    if (now - last >= FRAME_MS) { last = now; draw(now); }
    if (!REDUCED) raf = requestAnimationFrame(frame);
  }
  function wake() { if (!raf && !document.hidden && focused) raf = requestAnimationFrame(frame); }

  window.addEventListener("resize", resize);
  document.addEventListener("visibilitychange", wake);
  window.addEventListener("focus", () => { focused = true; wake(); });
  window.addEventListener("blur", () => { focused = false; });
  cy.on("pan zoom", () => { if (REDUCED || !focused) draw(performance.now()); });  // a still sky still follows the map
  resize();
  return { wake, resize };
})();

// ------------------------------------------------------------------------------- start
async function start() {
  applyPanelHidden();
  SPACE.wake();
  state.overview = await api.overview();
  if (SNAP && SNAP.universe) state.universe = SNAP.universe;
  $("switcher-name").textContent = universeLabel(state.universe);
  $("switcher-kind").textContent = state.universe === "real" ? "Universe" : "Fictional world";
  await loadGraph(false);
  if (SNAP && SNAP.recall) {
    $("ask-input").value = SNAP.recall.query;
    $("ask-clear").hidden = false;
    state.recall = SNAP.recall;
    applyHighlights();
    renderRecall();
    const lit = cy.nodes(".lit");
    setTimeout(() => { if (lit.length) { cy.fit(lit.union(lit.neighborhood()), 90); updateLabels(); } }, 50);
  } else if (SNAP && SNAP.select) {
    select({ type: "note", id: SNAP.select });
  } else {
    renderPanel();
  }
  if (!SNAP) setInterval(poll, 3000);
}

if (SNAP) start();
else window.addEventListener("pywebviewready", start);
