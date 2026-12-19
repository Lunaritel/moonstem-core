/* Moonstem Studio: the memory map.
   Data comes from Python through pywebview's bridge (window.pywebview.api), or from a snapshot
   baked into the page (window.__MOONSTEM_SNAPSHOT__) for screenshots and plain browsers. */
"use strict";

const SNAP = window.__MOONSTEM_SNAPSHOT__ || null;
const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
// Pure black and white: meaning is carried by brightness and size, never by hue.
// Each top-level section gets its own soft colour (sub-sections share their parent's). The hue comes from
// the section id, so a section keeps its colour when notes change. Notes outside any section stay grey-white.
const TOP_OF = new Map();                              // cluster id -> its top-level cluster id (filled in loadGraph)
function hueOf(id) { let h = 0; for (const ch of String(id)) h = (h * 31 + ch.charCodeAt(0)) >>> 0; return (h * 137.508) % 360; }
const clusterColor = (cid, light = 70) => `hsl(${hueOf(TOP_OF.get(cid) || cid).toFixed(0)}, 48%, ${light}%)`;
const starColor = (n) => {
  const light = n.importance >= 0.7 ? 78 : n.importance >= 0.4 ? 70 : 62;
  if (n.cluster && TOP_OF.has(n.cluster)) return clusterColor(n.cluster, light);
  return `hsl(0, 0%, ${light + 6}%)`;
};
const COLORS = { stub: "#d8d8d8", text: "#ffffff", ground: "#000000" };

// ------------------------------------------------------------------------------- data access
const api = SNAP ? {
  overview: async () => SNAP.overview,
  graph: async (u) => SNAP.graphs[u] || { notes: [], edges: [], clusters: [], stats: {}, stamp: "" },
  note: async (id) => SNAP.notes[id],
  sessions: async (u) => (SNAP.sessions || {})[u] || [],
  session: async (sid, u) => (SNAP.session || {})[`${u}/${sid}`] || { error: "no such session" },
  recall: async (q) => (SNAP.recall && SNAP.recall.query === q ? SNAP.recall : { query: q, hits: [], context: "", tokens: 0, budget: 1500 }),
  stamp: async (u) => (SNAP.graphs[u] || {}).stamp || "",
  rename_cluster: async (id, name) => ({ id, name }),
  create_world: async () => ({ error: "Not available in a snapshot" }),
  sync_info: async () => ({ configured: false }),
  sync_now: async () => ({ ok: false, message: "Not available in a snapshot" }),
  update_info: async () => ({ available: false }),
  update_now: async () => ({ ok: false, message: "Not available in a snapshot", updated: false, restart_needed: false }),
  dashboard: async (u) => (SNAP.dashboard || {})[u] || null,
} : {
  overview: () => window.pywebview.api.overview(),
  graph: (u) => window.pywebview.api.graph(u),
  note: (id) => window.pywebview.api.note(id),
  sessions: (u) => window.pywebview.api.sessions(u, 40),
  session: (sid, u) => window.pywebview.api.session(sid, u),
  recall: (q, u) => window.pywebview.api.recall(q, u, 1500),
  stamp: (u) => window.pywebview.api.stamp(u),
  rename_cluster: (id, name) => window.pywebview.api.rename_cluster(id, name),
  create_world: (name, description) => window.pywebview.api.create_world(name, description),
  sync_info: () => window.pywebview.api.sync_info(),
  sync_now: () => window.pywebview.api.sync_now(),
  update_info: (check) => window.pywebview.api.update_info(!!check),
  update_now: () => window.pywebview.api.update_now(),
  dashboard: (u) => window.pywebview.api.dashboard(u),
};

const state = { universe: "real", overview: null, graph: null, selected: null, recall: null,
                filter: null, focusCluster: null, positions: {}, session: null, lane: null };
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
// The map is drawn by galaxy.js (one <canvas>, no library). Studio only hands it data and tells it what to light up.
let onGalaxyView = null;        // set by the starfield below: it follows the map's pan and zoom
const G = Galaxy.create($("galaxy"), {
  reduced: REDUCED,
  colorOf: (n) => (n.stub ? COLORS.stub : starColor(n)),
  sizeOf: noteSize,
  onSelectNote: (id) => select({ type: "note", id }),
  onSelectCluster: (cid) => toggleCluster(cid),
  onBackground: () => select(null),
  onView: (v) => { if (onGalaxyView) onGalaxyView(v); },
});
function noteSize(n) {                                 // map units: about 3-8.5 across at 100% zoom
  if (n.stub) return 3;
  return +(3 + n.importance * 2.5 + Math.min(3, Math.sqrt(n.degree) * 1.1)).toFixed(1);
}

// the notes of a section (and of its sub-sections)
function clusterNoteIds(cid) {
  const ids = new Set([cid, ...state.graph.clusters.filter((k) => k.parent === cid).map((k) => k.id)]);
  return state.graph.notes.filter((n) => ids.has(n.cluster)).map((n) => n.id);
}
function fitAll(animate = true) {
  G.fit(state.focusCluster ? clusterNoteIds(state.focusCluster) : null, animate);
}
function toggleCluster(cid) {
  state.focusCluster = state.focusCluster === cid ? null : cid;
  renderSidebar();
  select(state.focusCluster ? { type: "cluster", id: cid } : null);
  fitAll();
}


// ------------------------------------------------------------------------------- loading
async function loadGraph(keepPositions) {
  const u = state.universe;
  const g = await api.graph(u);
  if (u !== state.universe) return;                       // switched worlds while this was loading: drop it
  state.graph = g;
  TOP_OF.clear();
  const parentOf = new Map(g.clusters.map((c) => [c.id, c.parent]));
  for (const c of g.clusters) { let t = c.id, hops = 0; while (parentOf.get(t) && hops++ < 8) t = parentOf.get(t); TOP_OF.set(c.id, t); }
  const had = keepPositions && Object.keys(state.positions).length > 0;
  if (had) G.setPositions(state.positions);
  // keeping positions: notes that already exist stay where they are; new ones land next to what they link to
  const diff = G.setData(g.notes, g.edges, g.clusters, { keepPositions: !!had });
  state.positions = G.getPositions();
  if (had) G.pulse(diff.changed);                       // a short white ring on just the notes that are new or changed
  renderEmpty();
  renderSidebar();
  renderMeta();
  applyHighlights();
  if (state.selected && state.selected.type === "note" && !g.notes.some((n) => n.id === state.selected.id)) state.selected = null;
}

async function switchUniverse(name) {
  state.universe = name;
  state.positions = {};
  state.selected = null;
  state.filter = null;
  state.focusCluster = null;
  state.session = null;
  state.lane = null;
  $("switcher-name").textContent = universeLabel(name);
  $("switcher-kind").textContent = name === "real" ? "Universe" : "Fictional world";
  closeMenu();
  await loadGraph(false);
  if (HOME.open) loadHome();
  if ($("ask-input").value.trim()) await runRecall($("ask-input").value.trim());
  else renderPanel();
}

// ------------------------------------------------------------------------------- highlights
// What lights up: a recall (hits white, the notes it came "via" kept visible), a session's notes, a space filter, and the
// selected note with its neighbours. Everything else dims.
function applyHighlights() {
  const o = { lit: null, show: null, pairs: [], selected: state.selected && state.selected.type === "note" ? state.selected.id : null };
  const r = state.recall;
  if (r && r.query) {
    o.lit = new Set(r.hits.map((h) => h.id));
    const titleToId = new Map(state.graph.notes.map((n) => [n.title, n.id]));
    for (const h of r.hits) for (const w of h.why) {   // "via <title>": light the link the energy used
      if (!w.startsWith("via ")) continue;
      const src = titleToId.get(w.slice(4));
      if (src) o.pairs.push([src, h.id]);
    }
  } else if (state.session) {
    o.lit = new Set(state.session.notes.map((x) => x.id));
  } else if (state.filter) {
    o.show = new Set(state.graph.notes.filter((n) => (state.filter.type === "space" ? n.space === state.filter.value : n.kind === state.filter.value)).map((n) => n.id));
  }
  G.highlight(o);
}


// ------------------------------------------------------------------------------- sidebar + meta
// the map sidebar: which blocks are folded (remembered), the section search, "Show all"
const SIDE_TOP = 8;
const SIDE = { query: "", all: false };
function applyFolds() {
  for (const name of ["sections", "spaces", "sessions"]) {
    const open = name === "sessions" ? recalled("moonstem.fold.sessions") === "open" : recalled(`moonstem.fold.${name}`) !== "closed";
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
    if (name === "sessions" && open) loadLane();
    return;
  }
  if (e.target.closest("[data-show-all]")) { SIDE.all = !SIDE.all; renderSidebar(); }
});
$("section-search").addEventListener("input", (e) => { SIDE.query = e.target.value; renderSidebar(); });
$("section-search").addEventListener("keydown", (e) => { if (e.key === "Escape") { e.target.value = ""; SIDE.query = ""; renderSidebar(); } });

// the sessions lane loads only once its fold is open (closed until you open it)
let laneSeq = 0;
async function loadLane() {
  if (recalled("moonstem.fold.sessions") !== "open") return;
  const seq = ++laneSeq, universe = state.universe;
  let list = [];
  try { list = await api.sessions(universe); } catch (err) { /* busy: next refresh */ }
  if (seq !== laneSeq || universe !== state.universe) return;
  state.lane = list;
  renderLane();
}
function renderLane() {
  const list = state.lane || [];
  $("sessions-count").textContent = list.length || "";
  $("sessions").innerHTML = list.length ? list.map((s) => `<li><button class="session-row" data-session="${esc(s.sid)}" aria-pressed="${!!state.session && state.session.sid === s.sid}">
      <span class="name">${esc(s.title)}</span><span class="count">${fmt(s.notes)}</span>
      <span class="sub">${esc(s.project ? s.project + " · " : "")}${esc(ago(s.ended))}</span></button></li>`).join("")
    : `<li class="muted-note">${state.lane ? "No sessions touched this world yet." : "Loading…"}</li>`;
}

function renderSidebar() {
  applyFolds();
  if (state.lane === null) loadLane(); else renderLane();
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
        <span class="name"><i class="sec-dot" style="background:${clusterColor(c.id)}"></i>${esc(c.name)}</span><span class="count">${fmt(c.size)}</span></button></li>`;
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
      <span class="name">${esc(k.charAt(0).toUpperCase() + k.slice(1))}</span><span class="count">${counts[k] ? fmt(counts[k]) : "—"}</span></button></li>`;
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
  if (state.session) return renderSession();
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
  G.resize();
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
    <details class="fold-box" data-fold-box="timeline"${foldOpen("timeline")}><summary><h3>Edit timeline</h3></summary>
      ${timeline(n)}
      <p class="muted-note">Saved ${when(n.created)}${n.version > 1 ? `, edited ${n.version - 1} time${n.version > 2 ? "s" : ""}` : ""}${n.source ? ` · from ${esc(n.source)}` : ""} · recalled ${fmt(n.hits)} time${n.hits === 1 ? "" : "s"}</p></details>`);
}

// One timeline from two lists: sessions (what happened, and in which work session) and plain
// history entries (create / update ...), merged and sorted newest first.
function kindWords(k) {
  const bits = [];
  if (k.created) bits.push("created");
  if (k.edited) bits.push(k.edited > 1 ? `edited ${fmt(k.edited)}x` : "edited");
  if (k.opened) bits.push(k.opened > 1 ? `opened ${fmt(k.opened)}x` : "opened");
  if (k.recalled) bits.push(k.recalled > 1 ? `recalled ${fmt(k.recalled)}x` : "recalled");
  return bits;
}
function timeline(n) {
  const items = [
    ...(n.sessions || []).map((s) => ({ at: s.last, s })),
    ...(n.history || []).map((h) => ({ at: h.at, h })),
  ].sort((a, b) => b.at - a.at);
  if (!items.length) return `<p class="muted-note">No history yet.</p>`;
  return `<ol class="timeline">${items.map((it) => it.s
    ? `<li class="tl-session"><button class="tl-button" data-session="${esc(it.s.sid)}"><i class="tl-dot"></i>
        <span class="tl-title">${esc(it.s.title)}</span>
        <span class="tl-chips">${kindWords(it.s.kinds).map((b) => `<span class="chip">${esc(b)}</span>`).join("")}</span>
        <span class="tl-sub">${esc(it.s.project ? it.s.project + " · " : "")}${esc(ago(it.at))}${it.s.inferred ? " · guessed" : ""}</span></button></li>`
    : `<li class="tl-op"><i class="tl-dot small"></i><span class="tl-title">${esc(it.h.op.replace(/_/g, " "))}</span><span class="tl-sub">${esc(ago(it.at))}</span></li>`).join("")}</ol>`;
}

async function openSession(sid) {
  const d = await api.session(sid, state.universe);
  if (!d || d.error) {
    state.session = null;
    applyHighlights();
    renderLane();
    show(`<div><h2>Session not found</h2></div><p class="summary">That session is gone, or never touched this world.</p>`);
    return;
  }
  if (state.recall) { state.recall = null; $("ask-input").value = ""; $("ask-clear").hidden = true; }
  state.selected = null;
  state.session = d;
  applyHighlights();
  renderLane();
  renderSession();
  G.fit(state.session.notes.map((x) => x.id), true, { pad: 90 });
}
function clearSession() {
  state.session = null;
  applyHighlights();
  renderLane();
  renderPanel();
}
function renderSession() {
  const d = state.session;
  const start = d.started ? new Date(d.started * 1000).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "—";
  show(`
    <div class="recall-head"><h2>${esc(d.title)}</h2><button type="button" class="text-button" data-clear-session>Clear</button></div>
    <p class="meta">${esc(d.project || "no project")}<span class="sep">·</span>${esc(start)}<span class="sep">·</span>${fmt(d.notes.length)} note${d.notes.length === 1 ? "" : "s"}${d.inferred ? '<span class="sep">·</span>guessed afterwards' : ""}</p>
    ${d.summary ? `<p class="body-text">${esc(d.summary)}</p>` : `<p class="muted-note">No summary was written for this session.</p>`}
    <div><h3>Notes it touched</h3>${d.notes.length ? `<ul class="rows">${d.notes.map((x) => `<li><button class="row-button" data-note="${esc(x.id)}">
        <span class="row-title">${esc(x.title)}</span><span class="row-sub">${esc(kindWords(x.kinds).join(" · "))}</span></button></li>`).join("")}</ul>`
      : `<p class="muted-note">Nothing in ${esc(universeLabel(state.universe))}.</p>`}</div>
    ${d.related.length ? `<div><h3>Related sessions</h3><ul class="rows">${d.related.map((r) => `<li><button class="row-button" data-session="${esc(r.sid)}">
        <span class="row-title">${esc(r.title)}</span><span class="row-sub">${esc(r.project ? r.project + " · " : "")}${esc(ago(r.ended))}${r.shared ? ` · ${fmt(r.shared)} shared` : ""}</span></button></li>`).join("")}</ul></div>` : ""}`);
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
  closeHome();
  state.recall = r;
  if (state.session) { state.session = null; renderLane(); }
  applyHighlights();
  renderRecall();
  G.fit(r.hits.map((h) => h.id), true, { pad: 90, neighbors: true });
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
// Clicks, drag, wheel and double-click on the map are handled inside galaxy.js (callbacks above).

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
  if (e.target.closest("[data-clear-session]")) { clearSession(); return; }
  const sessBtn = e.target.closest("[data-session]");
  if (sessBtn) { openSession(sessBtn.dataset.session); return; }
  const noteBtn = e.target.closest("[data-note]");
  if (noteBtn) {
    const id = noteBtn.dataset.note;
    select({ type: "note", id });
    G.centerOn(id, true);
    return;
  }
  const clusterBtn = e.target.closest("[data-cluster]");
  if (clusterBtn) {
    toggleCluster(clusterBtn.dataset.cluster);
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
  const r = await api.rename_cluster(form.dataset.rename, name).catch(() => ({ error: "Couldn't save the name" }));
  if (r && r.error) actionMessage(r.error);               // e.g. sections were re-sorted meanwhile
  await loadGraph(true);
  renderPanel();
});

$("zoom-in").addEventListener("click", () => G.zoomBy(1.6));
$("zoom-out").addEventListener("click", () => G.zoomBy(1 / 1.6));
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
  const t = e.target;
  const typing = t && (t.closest("input, textarea, select, [contenteditable]:not([contenteditable='false'])"));
  if (e.key === "Escape" && HOME.open) { closeMenu(); closeHome(true); return; }
  if (e.key === "Escape") { closeMenu(); if (state.selected) select(null); else if (state.session) clearSession(); }
  if ((e.key === "h" || e.key === "H") && !typing && !e.repeat && !e.ctrlKey && !e.metaKey && !e.altKey) { toggleHome(); return; }
  // "/" jumps to search, but never while typing somewhere (a form): there it's just a slash
  if (e.key === "/" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey && $("ask-input").offsetParent) { e.preventDefault(); $("ask-input").focus(); }
});

// ------------------------------------------------------------------------------- Home dashboard (13c)
// An overlay over the map: four weekly stat cards with sparklines, the most connected notes, recent
// sessions and notes per section. The numbers come from api.dashboard() (worked out on open, never stored);
// "most connected" and the sections come from the graph that is already loaded.
const HOME = { open: false, data: null, seq: 0 };
const HOME_TOP = 8, HOME_SECTIONS = 10;

function toggleHome() { if (HOME.open) closeHome(true); else openHome(); }
function openHome() {
  if (HOME.open) return;
  HOME.open = true;
  closeMenu();
  $("home").hidden = false;
  $("home-btn").setAttribute("aria-pressed", "true");
  renderHome();
  loadHome();
}
function closeHome(refocus) {
  if (!HOME.open) return;
  HOME.open = false;
  $("home").hidden = true;
  $("home-btn").setAttribute("aria-pressed", "false");
  if (refocus) $("home-btn").focus({ preventScroll: true });
}
async function loadHome() {
  const seq = ++HOME.seq, universe = state.universe;
  let d = null;
  try { d = await api.dashboard(universe); } catch (err) { /* busy for a moment */ }
  if (seq !== HOME.seq || universe !== state.universe || !HOME.open) return;
  if (d && d.universe === universe) HOME.data = d;
  else {
    if (!HOME.data || HOME.data.universe !== universe) HOME.data = null;   // never show another world's numbers
    setTimeout(() => { if (HOME.open && seq === HOME.seq) loadHome(); }, 2000);   // try again shortly
  }
  renderHome();
}

// A sparkline: a tiny line chart with no axes, just the shape of the last weeks. The SVG is stretched to the
// card's width (preserveAspectRatio="none"); vector-effect keeps the line 1.5px thick however it's stretched.
function spark(series, label) {
  const n = series.length, max = Math.max(1, ...series);
  const pts = series.map((v, i) => `${((i / Math.max(1, n - 1)) * 100).toFixed(1)},${(22 - (v / max) * 20).toFixed(1)}`).join(" ");
  return `<svg class="spark" viewBox="0 0 100 24" preserveAspectRatio="none" role="img" aria-label="${esc(label)}, oldest week first: ${series.join(", ")}">
    <polyline points="${pts}" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/></svg>`;
}
function homeCard(label, value, sub, series) {
  return `<div class="home-card"><div class="home-label">${esc(label)}</div><div class="home-value">${fmt(value)}</div>
    <div class="home-sub">${sub}</div>${spark(series, label)}</div>`;
}
function weekSub(series) {
  return `${fmt(series[series.length - 2] || 0)} the week before`;
}

function renderHome() {
  if (!HOME.open) return;
  const g = state.graph, d = HOME.data;
  const zeros = Array(8).fill(0);
  const s = (k) => (d ? d[k].series : zeros);
  const now = (k) => s(k)[s(k).length - 1] || 0;
  const cards = d ? [
    homeCard("Notes", d.notes.total, `+${fmt(now("notes"))} this week`, s("notes")),
    homeCard("Sessions this week", now("sessions"), weekSub(s("sessions")), s("sessions")),
    homeCard("Edits this week", now("edits"), weekSub(s("edits")), s("edits")),
    homeCard("Recalls this week", now("recalls"), weekSub(s("recalls")), s("recalls")),
  ].join("") : `<div class="home-card loading"><div class="home-label">Loading…</div></div>`;

  const connected = g.notes.filter((n) => !n.stub && n.degree > 0).sort((a, b) => b.degree - a.degree || b.importance - a.importance).slice(0, HOME_TOP);
  const sub = (n) => (n.space ? n.space.charAt(0).toUpperCase() + n.space.slice(1) : n.kind);
  const connectedHtml = connected.length ? `<ul class="rows">${connected.map((n) => `<li><button class="row-button" data-note="${esc(n.id)}">
      <span class="row-title">${esc(n.title)}</span><span class="row-sub">${esc(sub(n))}</span>
      <span class="row-value">${fmt(n.degree)} link${n.degree === 1 ? "" : "s"}</span></button></li>`).join("")}</ul>`
    : `<p class="muted-note">No links yet.</p>`;

  const recent = d ? d.recent : [];
  const recentHtml = !d ? `<p class="muted-note">Loading…</p>` : recent.length ? `<ul class="rows">${recent.map((x) => `<li><button class="row-button" data-session="${esc(x.sid)}">
      <span class="row-title">${esc(x.title)}</span><span class="row-sub">${esc(x.project ? x.project + " · " : "")}${esc(ago(x.ended))}</span>
      <span class="row-value">${fmt(x.notes)} note${x.notes === 1 ? "" : "s"}</span></button></li>`).join("")}</ul>`
    : `<p class="muted-note">No sessions touched ${esc(universeLabel(state.universe))} yet.</p>`;

  const tops = g.clusters.filter((c) => !c.parent).sort((a, b) => b.size - a.size);
  const biggest = Math.max(1, ...tops.map((c) => c.size));
  const sectionsHtml = tops.length ? `<ul class="bars">${tops.slice(0, HOME_SECTIONS).map((c) => `<li><button class="bar-row" data-cluster="${esc(c.id)}">
      <span class="name"><i class="sec-dot" style="background:${clusterColor(c.id)}"></i>${esc(c.name)}</span>
      <span class="bar"><i style="width:${Math.max(2, (c.size / biggest) * 100).toFixed(1)}%;background:${clusterColor(c.id)}"></i></span>
      <span class="count">${fmt(c.size)}</span></button></li>`).join("")}</ul>
      ${tops.length > HOME_SECTIONS ? `<p class="muted-note">and ${fmt(tops.length - HOME_SECTIONS)} smaller section${tops.length - HOME_SECTIONS === 1 ? "" : "s"}</p>` : ""}`
    : `<p class="muted-note">Sections form on their own once a universe has ${fmt(g.stats.min_notes_for_clusters || 30)} notes.</p>`;

  $("home").innerHTML = `<div class="home-inner">
    <div class="home-head"><div><h2>Home</h2><p class="meta">${esc(universeLabel(state.universe))}<span class="sep">·</span>last 8 weeks</p></div>
      <button type="button" class="text-button" data-home-close>Back to map</button></div>
    <div class="home-cards">${cards}</div>
    <div class="home-grid">
      <section class="home-box"><h3>Most connected</h3>${connectedHtml}</section>
      <section class="home-box"><h3>Recent sessions</h3>${recentHtml}</section>
      <section class="home-box wide"><h3>Notes per section</h3>${sectionsHtml}</section>
    </div></div>`;
}

$("home-btn").addEventListener("click", toggleHome);

// ------------------------------------------------------------------------------- view panel (13d): morph into a form
function setView(shape) {
  G.setShape(shape || null);
  document.querySelectorAll(".view-opt").forEach((b) => b.setAttribute("aria-pressed", String((b.dataset.shape || "") === (shape || ""))));
  const slider = $("form-slider");
  slider.disabled = !shape; slider.value = shape ? 100 : 0;
  $("view-hint").hidden = !shape;
  $("view-hint").textContent = { wave: "Notes by day. Click a dot for its day", calendar: "Notes by day. Click a tower for its day",
    burst: "Click a note to burst from it. Drag to turn" }[shape] || "Drag to turn it";
  $("legend").hidden = !!shape;                         // it describes the galaxy (placeholders, bridges), not the forms
}
document.querySelectorAll(".view-opt").forEach((b) => b.addEventListener("click", () => setView(b.dataset.shape)));
$("form-slider").addEventListener("input", (e) => G.setForm(e.target.value / 100));
// Recalls and session events don't change the map, so the live refresh doesn't notice them: while Home is
// open, refresh its numbers every minute as well.
if (!SNAP) setInterval(() => { if (HOME.open) loadHome(); }, 60000);
// Picking something on Home (or in the sidebar while Home is open) goes back to the map to show it.
// Capture phase: runs before the page's own click handlers, which then select / light up as usual.
document.addEventListener("click", (e) => {
  if (!HOME.open) return;
  if (e.target.closest("[data-home-close]")) { closeHome(true); return; }
  if (e.target.closest("[data-note], [data-session], [data-cluster], [data-filter]")) closeHome();
}, true);

// ------------------------------------------------------------------------------- live refresh
let POLLING = false;                                       // one refresh at a time: never stack slow loads
async function poll() {
  if (POLLING) return;
  POLLING = true;
  try {
    const stamp = await api.stamp(state.universe);
    if (state.graph && stamp !== state.graph.stamp) {
      state.overview = await api.overview();
      await loadGraph(true);
      loadLane();
      if (HOME.open) loadHome();
      if (!state.recall) renderPanel();
    }
  } catch (err) { /* the memory is busy for a moment: try again next tick */ }
  finally { POLLING = false; }
}

// ------------------------------------------------------------------------------- sync + update buttons
// Hidden in a snapshot (no backend). Sync status is local-only and refreshed every minute; the
// update check goes to GitHub, so it runs once in the background and then every 6 hours.
const ACT = { sync: null, msgTimer: 0, restart: false, syncing: false, updating: false };
function actionMessage(text, sticky) {
  const el = $("action-msg");
  clearTimeout(ACT.msgTimer);
  if (ACT.restart && !sticky) return;                       // "Restart Studio" stays until it is done
  el.className = "action-msg" + (sticky ? " sticky" : "");
  el.innerHTML = esc(text);
  if (!sticky && text) ACT.msgTimer = setTimeout(() => { el.classList.add("fade"); ACT.msgTimer = setTimeout(() => { el.innerHTML = ""; }, 450); }, 5000);
}
function renderSync() {
  const info = ACT.sync, btn = $("sync-btn");
  const on = !!(info && info.configured);
  btn.hidden = !on;
  $("sync-ago").hidden = !on;
  $("actions").hidden = !on && $("update-btn").hidden && !ACT.restart && $("key-warn").hidden;
  if (!on) return;
  btn.classList.toggle("spinning", ACT.syncing);
  btn.disabled = ACT.syncing;
  $("sync-ago").innerHTML = esc(ACT.syncing ? "Syncing…" : info.last_sync ? `synced ${ago(info.last_sync)}` : "not synced yet");
}
async function refreshSync() {
  try { ACT.sync = await api.sync_info(); } catch (err) { ACT.sync = null; }
  renderSync();
}
async function syncNow() {
  if (ACT.syncing) return;
  ACT.syncing = true;
  renderSync();
  let r;
  try { r = await api.sync_now(); } catch (err) { r = { ok: false, message: "Sync failed" }; }
  ACT.syncing = false;
  actionMessage(r.message || (r.ok ? "Synced" : "Sync failed"));
  await refreshSync();
  if (r.ok) poll();                                        // show what the sync brought in right away
}
function renderUpdate(info) {
  const btn = $("update-btn");
  btn.hidden = !(info && info.available === true) || ACT.restart;
  if (ACT.restart) actionMessage("Restart Studio to finish", true);
  const warn = (info && info.key_warnings) || [], kw = $("key-warn");   // its own line: other messages never hide it
  kw.hidden = !warn.length;
  kw.textContent = warn.map(w => w.split(": ")[0]).join("  ");          // short here; the full text is the tooltip
  kw.title = warn.join("\n");
  renderSync();
}
async function checkUpdate() {
  try { renderUpdate(await api.update_info(true)); } catch (err) { /* offline: try again later */ }
}
async function updateNow() {
  if (ACT.updating) return;
  ACT.updating = true;
  const btn = $("update-btn");
  btn.disabled = true;
  let r;
  try { r = await api.update_now(); } catch (err) { r = { ok: false, message: "Update failed" }; }
  ACT.updating = false;
  btn.disabled = false;
  if (r.restart_needed) {
    ACT.restart = true;
    renderUpdate({ available: false });
  } else {
    actionMessage(r.message || "Update failed");
    if (r.ok) btn.hidden = true;
  }
}
function startActions() {
  if (SNAP) return;                                         // a snapshot has no backend: leave the buttons hidden
  $("sync-btn").addEventListener("click", syncNow);
  $("update-btn").addEventListener("click", updateNow);
  refreshSync();
  setInterval(refreshSync, 60000);
  setTimeout(checkUpdate, 1500);                            // in the background: never blocks the first draw
  setInterval(checkUpdate, 6 * 3600 * 1000);
  // ...and when you come back to the window (at most every 10 minutes), so a new version shows up soon
  let lastFocusCheck = Date.now();
  window.addEventListener("focus", () => {
    if (Date.now() - lastFocusCheck < 10 * 60 * 1000) return;
    lastFocusCheck = Date.now();
    checkUpdate();
  });
}

// ------------------------------------------------------------------------------- small helpers
const W = { mode: "map" };
const remember = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* storage unavailable */ } };
const recalled = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };

// ------------------------------------------------------------------------------- deep space behind the map
// A plain <canvas> behind the whole window: pure black, three layers of white and grey stars at
// different depths (parallax when you pan), gentle twinkle and drift. Kept cheap on purpose:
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
  const TINTS = ["255,255,255", "235,235,235", "215,215,215", "190,190,190"];
  const TILE = 1600;                                     // stars live in a repeating tile, so panning never runs out
  const FRAME_MS = 41;                                   // ~24 fps: plenty for a slow sky
  const rand = (a, b) => a + Math.random() * (b - a);
  const stars = LAYERS.map((L) => Array.from({ length: L.count }, () => ({
    x: Math.random() * TILE, y: Math.random() * TILE, r: rand(...L.size), a: rand(...L.alpha),
    tint: TINTS[(Math.random() * TINTS.length) | 0], speed: rand(0.4, 1.4), phase: Math.random() * 6.28,
  })));
  let w = 0, h = 0, dpr = 1, raf = null, last = 0, focused = document.hasFocus();

  function resize() {
    dpr = Math.min(2, window.devicePixelRatio || 1);
    w = window.innerWidth; h = window.innerHeight;
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`; canvas.style.height = `${h}px`;
    draw(performance.now());
  }

  function draw(now) {
    const t = REDUCED ? 0 : now / 1000;
    const view = G.getView(), pan = view, z = view.zoom;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, w, h);
    let style = "";
    LAYERS.forEach((L, i) => {
      const scale = 1 + (z - 1) * L.depth * 0.6;          // nearer layers grow a little more when you zoom
      const turn = (view.yaw || 0) * 420, tip = ((view.tilt || 0) - 0.95) * 260;   // turning the galaxy swings the sky too
      const ox = (pan.x + turn) * L.depth + t * L.drift * 60, oy = (pan.y + tip) * L.depth + t * L.drift * 18;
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
  onGalaxyView = () => { if (REDUCED || !focused) draw(performance.now()); };  // a still sky still follows the map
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
    setTimeout(() => G.fit(SNAP.recall.hits.map((h) => h.id), false, { pad: 90, neighbors: true }), 50);
  } else if (SNAP && SNAP.select) {
    select({ type: "note", id: SNAP.select });
  } else {
    renderPanel();
  }
  if (!SNAP) setInterval(poll, 3000);
  startActions();
}

if (SNAP) start();
else window.addEventListener("pywebviewready", start);
