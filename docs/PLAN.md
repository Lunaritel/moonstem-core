# Moonstem: Project Plan

A memory network for AI. The AI stores small pieces of knowledge (**nodes**) that link to
each other (**edges**). As the network grows, it organises itself into **clusters**. The AI can
pull exactly the context it needs **without spending tokens on searching**: the searching
is done by ordinary code (indexes, graph walks), not by the AI reading notes.

## Goals

- **Cheap recall.** The AI asks for "at most N tokens about X" and gets only that.
- **Self-organising.** Clusters (School → Biology → Cells...) form on their own as data grows.
  It's a web, not a tree: one node can belong to several clusters.
- **For everything.** School, hobbies, habits, projects, writing, and fictional worlds.
- **Reality wall.** Real life and fiction live in separate **universes** and never mix by accident.
- **AI-edited.** The user edits by telling the AI. Every change is versioned and can be undone.

## Decisions log

| Date | Decision | Why |
|---|---|---|
| 2026-11-05 | Python | Easier to learn, best ecosystem for graph/cluster math. A later web viewer can be TypeScript. |
| 2026-11-05 | SQLite is the source of truth | One file, fast, built into Python, no server. |
| 2026-11-05 | No embedding model in v1 | No download, no extra CPU. Keywords, links and clusters first. Keep a plug-in slot for later. |
| 2026-11-05 | Web (graph) plus auto-clusters, not a strict tree | Knowledge belongs in several places at once (a book ties to school, hobbies, habits). |
| 2026-11-05 | Universes: `real` plus one per fictional world | The "soft wall": lore never leaks into real-life answers. Two fictional worlds don't mix either. |
| 2026-11-05 | Spaces in `real`: school, hobbies, habits, projects, writing | Fixed top-level sections. Automatic clusters form below them. `writing` holds real facts about your writing (deadlines, ideas). Lore goes in a fiction universe. |
| 2026-11-05 | No manual editing, so no two-way sync | The user edits via the AI. Version history and undo protect against AI mistakes. |
| 2026-11-05 | Storage SQLite, backup JSON, `.md` export optional | `.md` only matters for viewing in Obsidian. JSON keeps links, weights and clusters exactly. |
| 2026-11-05 | Own visual viewer, in a later phase | Obsidian's graph view can't show link types, weights or clusters. |
| 2026-11-05 | Recall is both automatic (hook) and on demand (MCP tools) | The hook injects a small context block on every message. The AI can dig deeper with tools. |
| 2026-11-05 | Name: **Moonstem** | Brain stem plus the moon. |
| 2026-11-05 | DB lives at `~/.moonstem/moonstem.db` (override: `MOONSTEM_DB`) | One shared brain for every AI session, whatever folder it starts in. |
| 2026-11-05 | Storage budget: ~1.2 KB per node (measured, 10k nodes = 11.6 MB) | Small enough. Reclaim space with `compact`. Cap history growth in Phase 2. |
| 2026-11-05 | One universe per fictional world (not one shared "fiction") | Two invented worlds shouldn't mix either. |
| 2026-11-05 | Same title or near-duplicate: **flag the AI**, never auto-merge | "Mercury" the planet vs. the element. The AI decides: `merge()` or keep both. |
| 2026-11-05 | Stubs from `[[links]]` are filled in automatically | A placeholder getting its content isn't a duplicate. |
| 2026-11-05 | History: last 20 actions per note | Undo stays useful, and the file doesn't grow forever from edits. |
| 2026-11-05 | Similarity = TF-IDF cosine, no AI model. Auto-link ≥ 0.20 (max 5), duplicate ≥ 0.85 | Tuned on sample notes. Duplicate check also compares content alone, so a renamed copy is still caught. |
| 2026-11-05 | Tags don't create links | Linking every pair sharing a tag grows as n² and clogs the network. Tags feed similarity and clusters instead. |
| 2026-11-05 | Clusters may span spaces, never universes | It's a web. Spaces are labels, and each cluster shows which spaces its notes come from. |
| 2026-11-05 | Every tie is recorded (≥ 5% of a note's links), not only the home cluster | Notes connect slightly to many things. A bridge = ≥ 25% in two or more clusters. |
| 2026-11-05 | Louvain + per-level "zoom" (0.4 / 0.7 / 1.0), with two guards against fake sub-sections | Splits must beat random (modularity ≥ 0.3) **and** sub-sections must differ in keywords (signature cosine < 0.5). |
| 2026-11-05 | Auto-consolidate every 50 new notes; automatic keyword names; the AI can rename | Names survive re-runs (matched by member overlap). ~2 s at 10k notes. |
| 2026-11-05 | Budgets: ~300 tokens for the automatic per-message recall, 1,500 on demand; the AI can ask for more | Notes are ~50–100 tokens, so 1,500 ≈ 3 full notes + 15–20 summaries. Leftovers come as `title [id]` pointers to open. |
| 2026-11-05 | Learn from use: notes opened together from one recall get a gentle tie (+0.1, max 0.6, half-life 90 days) | "Fire together, wire together". It boosts related notes but can't push unrelated ones in on its own. |
| 2026-11-05 | Fiction never enters real-life recall, even through deliberate cross-universe links | Only when asking about that universe itself. |
| 2026-11-05 | Spreading keeps a note's *strongest* incoming flow (max), decay 0.35; results under 40% of the best are dropped | Measured on the eval set: hubs stop crowding out direct answers, and filler stops wasting budget. |
| 2026-11-05 | Weak matches are labelled, not hidden | Word matching alone can't tell "The Name of the Wind" from "my dog's name". The AI reads the label and decides. |
| 2026-11-05 | Official MCP library (`mcp` 2.x), kept optional: `pip install -e ".[mcp]"` | Maintained by Anthropic and tracks the protocol. The core still needs nothing extra. |
| 2026-11-05 | Active everywhere (user-scope MCP + hook) | One brain for every Claude Code session. |
| 2026-11-05 | Claude saves on its own and mentions it briefly | Builds the memory as you go without interrupting. |
| 2026-11-05 | Secret guard on every save (passwords, API keys, private keys, cards via Luhn, SSNs) | The database file isn't encrypted. Refused saves tell Claude to save the note without the secret. |
| 2026-11-05 | Hook: 300 tokens, silent for trivial/unknown/weak, names a fiction universe → searches it | ~0.5 s per message (≈0.2 s is Python startup here). A resident background process is a later option if needed. |
| 2026-11-05 | Word rarity (IDF) is smoothed as if there were ≥ 50 notes | First real use: with 1 note, recall came back empty. Fixed + regression test. |
| 2026-11-05 | Hook cut-off 0.12 (was 0.25), tuned with `python -m tests.eval_hook` | 0.25 silently missed ~1 in 3 answers. 0.12: 100% answered on tuning and held-out sets, noise on ~7–10% of unrelated messages (~100 tokens, labelled loose). Also fixed: one-topic questions treated as "ok", world names counted as search words. Tiered budget tried and rejected. |
| 2026-11-05 | Bug audit: fuzz test (`python -m tests.fuzz`) over 6,300 random operations found no storage/undo bugs | Corruption, dangling links, index drift and undo exactness are all checked after every step. |
| 2026-11-05 | Hook opens the vault read-only (schema v5) | It froze messages ~6 s then failed whenever a save was in progress, and it inflated usage counts on every message. WAL readers never wait for writers. |
| 2026-11-05 | Undo is per session for Claude (`memory_undo`), and refuses to clobber another session's later edit | Shared undo history let one session reverse another's work. Auto-link side effects don't block undo. |
| 2026-11-05 | Context shows each note's last-updated date | Lets Claude judge stale notes ("test on Friday": which Friday?). |
| 2026-11-05 | **Meaning search on** (Model2Vec potion-base-8M, 31 MB, own lean loader, no new packages) | Measured: 1.5 ms/note, 64–77 MB RAM via the official library; our loader matches it (cosine ≥ 0.999) and starts in ~40 ms instead of 4–6 s. |
| 2026-11-05 | Notes get `keywords` (Claude adds 3–8 ask-with words when saving) | Document expansion (doc2query). Helps the word search find synonyms; on its own it didn't move the scores, together with meaning it's the best setup. |
| 2026-11-05 | Hybrid score = 0.6 × word match + 0.4 × meaning (rescaled from 0.25) | Picked on tuning questions, checked on held-out and on a final unseen set written by a fresh Claude: best ranking (MRR 0.89 vs 0.88, top-1 87% vs 83%), noise on held-out 30% → 10%. |
| 2026-11-05 | The hook uses a numpy-free "lite" meaning check on its short list only | Loading numpy costs ~1–1.5 s per launch on this machine. Lite = same numbers, meaning re-ranks and rejects coincidences; zero-shared-word synonyms are left to keywords and the memory tools. |
| 2026-11-05 | **Background service** (`moonstem daemon`): keeps memory + full meaning search loaded; hook asks it via curl | Per-message recall ~0.1–0.25 s (was 0.7–3 s), ~42 MB RAM. 127.0.0.1 only + secret key; read-only; starts when needed (MCP server start or hook fallback), quits after 30 min idle or when the code changes. Hook falls back to the in-process path if it's down. |
| 2026-11-06 | **OpenCode integration**: MCP entry in opencode.jsonc + recall plugin (plugins/moonstem.js) | Same memory file as Claude Code. Memory goes into the system prompt per turn (replaced, not piled up). Uses the `experimental.chat.system.transform` hook (may change in future OpenCode versions; errors are swallowed). |
| 2026-11-06 | OpenCode's old memory plugin replaced; its notes imported | Old system was word counting with no auto-recall. Import kept original "learned" dates. |
| 2026-11-06 | Backups: JSON (`moonstem backup/restore/backups`), daily automatic copy in `~/.moonstem/backups`, keep 14 | Source data only (notes, links, keywords, universes, associations, cluster names); vectors and clusters are rebuilt on restore. Round trip verified identical on random memories. |
| 2026-11-06 | **Moonstem Studio** = desktop app window (pywebview + Cytoscape.js), a visual map of the memory | See what the AI remembers and why. |
| 2026-11-06 | Studio design: "true-black flat" app style (dealt by the design skill), cool night ground #0b0c0e, moonlight #f3d27a only on recalled notes and links; fCoSE layout; map-style labels with greedy collision culling | Colour on data, not chrome. Reviewed over 5 screenshot rounds: fixed overlapping regions, vanished labels, label collisions, tiny dots, small text. |
| 2026-11-07 | **Claude desktop app** (chat) gets Moonstem's memory tools: `install` adds a `moonstem` entry to claude_desktop_config.json (installer version in %APPDATA%\Claude; Microsoft Store version in %LOCALAPPDATA%\Claude-Data\claude_<id>), keeping everything else, with a backup; `uninstall` removes it | The desktop chat has no hooks, so no automatic per-message recall: the server instructions now tell Claude to call memory_context at the start of each conversation when no memory block arrives, plus a line the user pastes into their Claude preferences. |
| 2026-11-09 | **Save as you go**: the AI you're talking to saves (no second reader). Claude Code: the recall hook adds a one-line save reminder to messages with substance and shows `🌙 Moonstem recalled: ...`; a new Stop hook reads the conversation log and, if Claude saved nothing after a substantive message, nudges it once to save (or finish silently), and shows `🌙 Moonstem saved: ...` | The user expected every chat to grow the network; in 4 days only 6 notes were saved and recall was invisible. Claude already has the conversation in context, so saving is a small tool call; nothing extra leaves the computer. OpenCode and the desktop app get the same instruction (no Stop hooks there). |
| 2026-11-09 | Map reworked from use: moves like a page (wheel/trackpad pans, Ctrl+wheel or pinch zooms at the pointer, drag anywhere pans, nothing can be grabbed); no section boxes (an invisible hub per section pulls its notes together, the name floats above the group, overlapping names wait for zoom); tighter layout, smaller dots, brighter links; live refresh changes only what changed (stable ids, diff), new notes fade in, removed fade out faster, a changed note gets a short gold ring | "Too finicky", "squares look weird", "too far apart", "links not visible", "blinks all at once when one is updated", "I grab a whole constellation by accident". Motion follows the emil-design-eng rules: no animation on frequent actions (pan/zoom), ease-out, exits faster than entries, reduced-motion respected. |
| 2026-11-09 | Bulk tools: `memory_remember_many` (up to 100 notes in one call, one transaction, one undo, sections re-sorted once, bad items skipped and reported), `memory_get_many` (up to 50), `memory_list` (compact paged listing of a space / world / kind) | The desktop app imported memories one call per fact. The instructions now say to use the bulk tools for imports and multi-fact messages. |
| 2026-11-09 | **Deep-space map**: a canvas sky behind the graph (3 star layers with parallax on pan, twinkle and slow drift, faint nebulae; ~30 fps, paused when hidden / in Write mode, still under reduced motion); notes are coloured glowing stars by space (Main) or kind (worlds); gold stays for recalled; the Spaces list doubles as the colour key | The user asked for a floating-in-space look with individual stars and colours. A plain canvas loop instead of GSAP: lighter, no new dependency. Replaces the earlier "moonlight is the only data hue" rule. |
| 2026-11-18 | **Long-running processes never hold the caller's folder**: the daemon is started with `cwd=~/.moonstem` (and PYTHONPATH pointing at this code, so `-m moonstem` resolves from there), and the daemon, the MCP server and the Studio window all call `db.leave_caller_folder()` on start, which makes relative `MOONSTEM_DB` absolute, then moves into `~/.moonstem` | Live: a daemon started from inside a project folder kept it as its working folder, so Windows refused to delete, move or rename it ("Folder In Use") until the daemon was killed. The MCP server has the same risk (Claude Code / OpenCode start it in the project folder). Tests start the service from a throwaway folder both ways and rename + delete that folder while it runs. |
| 2026-11-18 | **OpenCode 2 recall plugin**: the plugin now default-exports `{ id: "moonstem", setup }` and registers one `ctx.session.hook("context")`: it reads the latest user message from `event.messages`, recalls once per new message (cached per session, so tool loops in the same turn don't search again) and pushes the guide + memory onto `event.system` as `{ type: "text", text }` parts. The v1 named export `Moonstem` stays for OpenCode 1 | OpenCode 2.3.2 refused the v1 plugin ("Plugin must export a default definition with an id and an effect or setup function"); the MCP tools kept working. The docs don't say where the "prompt" hook's text lives or how to get the session ID, so the shapes came from OpenCode's own built-in plugins (bundled in the exe): the context event has sessionID, messages and system. |
| 2026-11-29 | **Health pass: learn-from-use now also fires from `memory_get_many`; daemon client closes its socket** | The real DB had 474 notes and 0 learned associations: "last recall" lives in the memory of the process that ran it, and the auto-recall runs in the hook/daemon, not the MCP server, so opening a note never saw it. Opening 2-6 distinct notes in one `memory_get_many` call now ties them once (bigger batches are bulk reads, ignored; duplicate ids collapse; the tool is labelled as a writer, not read-only). `daemon._request` leaked its socket when a request timed out; fixed with try/finally, plus closed test pipes. |
| 2026-11-25 | **Sync between computers (`moonstem sync`)**: a private git repo's `data-backup` branch holds one file, `moonstem-backup.json`. `sync setup <url>` (refuses a public repo, checked anonymously, and re-checked on every sync), `sync run`, `sync status` (dry run), `sync auto` (at most once an hour). Each computer keeps a base copy from its last sync, then merges base + local + GitHub per note: one-sided change wins (deletions count), additions kept, edit beats delete, both edited = newest wins; recall counters (hits, accessed) aren't edits. A safety backup is written before this computer's memory changes. The background service starts `sync auto` hourly and `sync run` when it goes idle; the daemon stays read-only because the sync is its own process | The user wanted the same memory on two computers and automatic sync. A plain "replace everything" restore would lose notes written on the other computer, and a "last writer wins" file would lose deletions or resurrect them, so a three-way merge. Counters change on every recall, so they're ignored when deciding whether anything needs pushing (a counters-only change is pushed at most daily). Tests use a local bare git repo as a stand-in for GitHub. |
| 2026-11-06 | The Studio opens `index.html?v=<code stamp>` and passes the stamp to studio.js/css | Found live: WebView2 kept a cached old index.html after an update, so new code met old markup and Write mode broke. |
| 2026-11-30 | **Sync safety fixes** after sync wiped a 490-note memory twice: a failed download is an error (never "GitHub is empty"), no copy on GitHub merges without a base, mass deletions (> max(10, 20%) here or on GitHub, or an empty local memory) stop and need `sync run --allow-deletions`, the merge runs in one write transaction, the remote file is validated, the base remembers its repo url and is set aside on setup/restore, sync leaves undo markers, restore is all-or-nothing with a safety backup, backups rotate per type (manual ones never deleted), tests can't touch the real ~/.moonstem | Found live 2026-11-30: a `git fetch` failing right after the laptop woke up made the three-way merge treat every note as deleted on another computer. Restored from the presync backups. A follow-up audit found the other gaps of the same kind. |
| 2026-11-30 | **Studio redesign: liquid glass, purple and gold**: navy-violet ground; the top bar, sidebar and side panel float as frosted glass (backdrop blur 16px + saturate, a top-left sheen, a hairline edge, inner highlight) over a full-window starfield; purple for interaction, moonlight gold kept for what would be recalled. Map: links are thin, take their note's colour faintly and curve (only up to 1,500 links; straight above that, since curves cost more to draw). Starfield made cheaper: nebulae painted into a small offscreen canvas every ~2 s, small stars drawn as squares, colour set only when it changes, ~24 fps, paused when the window is hidden or not focused. App icon: same moon-and-stem mark on a violet-to-navy sky with a gold sparkle (24 px+) and faint stars (32 px+). No new libraries | The author wanted a clean, lightweight liquid-glass look in purple (reference images: a line-art neural network, constellation brains, a coloured force graph, a gold-on-black web). Glass repos found on GitHub were tiny experiments or GPL, and the effect is ~60 lines of CSS, so no dependency. Blur is limited to three panels and one menu because each blurred area is re-composited when the sky behind it moves. Measured in headless Chromium on a 50-note sample: 60 fps before and after, +2.5 MB memory (the nebula canvas). Fallbacks: no backdrop-filter support or prefers-reduced-transparency → solid panels; reduced motion → still sky. |
| 2026-11-30 | **Self-update (`moonstem update [status|run|auto|on|off]`)**: fast-forwards the code checkout from GitHub. Runs only on `main`, with no uncommitted changes to tracked files, and only as a fast-forward (diverged history is reported, never merged); runs `pip install -e` only if pyproject.toml changed. The background service starts `update auto` as its own process at most once a day (an hour after a failed try, e.g. offline); it then notices the code changed and restarts itself. Off with `update off` or MOONSTEM_NO_AUTO_UPDATE=1 | The user has a second computer they can't use right now and wanted it to keep itself current. Sync stops when the two computers' database versions differ, so keeping the code in step removes that trap. A development checkout (another branch, or unsaved edits) is deliberately left alone, so it can't overwrite work. Tests use a local bare git repo as "GitHub". |
| 2026-11-30 | **Studio polish**: neutral liquid glass with periwinkle only on what's selected or focused (gold still means "recalled"), instead of purple everywhere; dots shrink partly when zooming out (star-chart look) instead of staying one size; Ctrl+scroll/pinch zoom and drag have momentum; zoom-dependent sizes are style functions (the stylesheet no longer grows with every zoom); restored the form styles (section search box, "Show all") lost with the writing removal | The user found the purple ugly ("liquid glass + periwinkle highlights occasionally"), the dots huge and the zoomed-out map a blob, and the zoom stopping dead when you let go. |
| 2026-11-30 | **Session memory** (phases 11-12): sessions are first-class (table `sessions`), every note keeps a trail of events (created / edited / recalled / opened, each with time and session), and sessions correlate by shared notes + same project + closeness in time | The user wants to know where each memory came from and how sessions connect: Hermes (episodic) + Obsidian (linked notes) + AI second brain mashup. Feature before redesign. |
| 2026-11-30 | Edits are tracked too: every edit is a session event with its time, so a note shows "born in A, edited in B and D, recalled in C" | The user: "nodes can be edited too". The existing `history` table (time, op, node, process id) is also the best source for backfill. |
| 2026-11-30 | Old notes get a **backfill sweep**: (1) transcripts in ~/.claude/projects (exact session + project from memory_* tool calls), (2) `history` rows grouped into inferred sessions by process id + time gaps, (3) the rest assigned a project from cluster/similarity. Everything guessed is marked `inferred` with a confidence | The user wants old notes placed in the right sessions/projects. Honest labels beat fake certainty. |
| 2026-11-30 | Claude writes a **session summary automatically before the session ends** (a session note linked to what the session touched) | The user asked for it before the exit command. Needs a hook point before exit (Stop hook nudge each turn is too noisy; plan: SessionEnd hook + Stop-hook fallback). Spike first. |
| 2026-11-30 | **Session memory 11a built**: `sessions` (int id AUTOINCREMENT locally, `sid` the natural key) + `session_events` (one coalesced row per session/note/kind, WITHOUT ROWID; kinds created/edited/opened/recalled). The MCP server files events under a process session `p:<hex>`; the Stop hook parses the transcript incrementally and adopts the turn's events into the real Claude Code session. Bookkeeping runs in a savepoint and can never lose a save; the hook never creates or migrates a DB. Undoing an edit keeps the "edited" event; undoing a forget brings the note back without its trail. The new tables are not synced or backed up yet (11c) | Storage: ~1 row per note per session (600 actions → under 200 rows). Real session ids only exist in Claude Code's transcripts, so the hook (which gets `transcript_path`) is the place to learn them. |
| 2026-11-30 | 11b: session links are computed on demand (IDF-weighted shared notes + same project + time decay), never stored; recall events travel hook -> spool file -> Stop hook | Keeps storage small and bounded, and the per-message hook never writes the database. |
| 2026-11-30 | 11c: `moonstem sessions backfill [--dry-run]` streams `~/.claude/projects/*/*.jsonl` (only transcripts that touched existing notes make sessions; idempotent; one SAVEPOINT per file so saves aren't blocked), then groups leftover notes into inferred `h:` history sessions with a project guess. Sessions + events now go into backups and sync: merged by `sid`, three-way against the base so deletions stick and both PCs pick the same winner (no push ping-pong); session data never feeds the mass-deletion guards. The daemon prunes sessions daily through a short writable connection. Rollout needs both PCs on schema v7 at the same time (sync refuses while they differ). |

## Architecture

```
  AI (Claude Code, ...)
     │  auto-recall hook (every message)  +  MCP tools (on demand)
     ▼
  ┌────────────────────── Moonstem engine (Python) ──────────────────────┐
  │ Store      nodes · typed/weighted edges · universes · spaces · history │
  │ Link       auto-links on save · [[links]] · #tags · duplicate merge  │
  │ Cluster    overlapping clusters · bridges · keyword signatures     │
  │ Search     route → narrow → spread → fallback → pack to token budget │
  └──────────────────────────────┬─────────────────────────────────────┘
                                 ▼
                     moonstem.db (one SQLite file)
                                 │
                 JSON backup · optional Obsidian export · (later) own viewer
```

## Phases

- [x] **Phase 1: Core store** *(done 2026-11-05, 18 tests passing)*
  SQLite schema, universes and spaces, nodes, typed and weighted edges, keyword index (FTS5 + BM25),
  version history and undo, universe wall on links and search, minimal CLI, tests.
- [x] **Phase 2: Smart linking** *(done 2026-11-05, 37 tests passing)*
  Auto-link new nodes to similar existing ones, `[[wikilinks]]`, `#tags`, stub nodes,
  duplicate detection and merging. History retention (keep the last N versions per node) so edits
  don't grow the file forever. Also: first schema migration (v2), batched undo.
  Measured at 10k notes: ~15 ms per save, 13.3 MB file.
- [x] **Phase 3: Clusters** *(done 2026-11-05, 52 tests passing)*
  Overlapping auto-clusters inside each universe, bridge nodes, keyword signatures,
  hierarchical sub-clusters, a consolidation job that re-runs as the network grows.
  Measured: 10k notes / 40 topics → exactly 40 clusters, 2.2 s per consolidation.
- [x] **Phase 4: Search pipeline** *(done 2026-11-05, 71 tests passing)*
  Route to the best clusters, narrow down, spread activation through the web, fall back to a
  global search, rerank (importance / recency / usage), pack into a token budget.
  The wall stays on: fiction never enters real-life recall.
  Measured: eval set top-5 100% (keyword-only 93%), MRR 0.89; 37 ms per recall at 10k notes.
  Quality report: `python -m tests.eval`.
- [x] **Phase 5: Claude Code integration** *(done 2026-11-05, 88 tests passing; installed; live-tested)*
  MCP server (remember / recall / context / update / merge / forget / undo), the AI usage manual
  (server instructions + tool descriptions + CLAUDE.md snippet), auto-recall hook.
- [x] **Phase 6: Meaning search** *(done 2026-11-05, 106 tests passing; inserted before backup/preview)*
  Keywords on notes, static-embedding meaning search with a lean loader, hybrid recall, lite hook,
  `moonstem semantic enable|status|disable`. Tuning: `python -m tests.tune`. Final check: `tests/eval_final.py`.
- [x] **Phase 6b: Background service** *(done 2026-11-05, 112 tests passing)*
  `python -m moonstem daemon start|status|stop`; installed hook = curl fast path + Python fallback.
- [x] **Phase 6c: OpenCode integration** *(done 2026-11-06, 120 tests passing; live-tested with DeepSeek)*
- [x] **Phase 7a: Backups** *(done 2026-11-06)*
- [x] **Phase 7c: Sync between computers** *(done 2026-11-25, 230 tests passing)*: `python -m moonstem sync setup|run|status|auto`, three-way merge, runs by itself from the background service.
- [x] **Phase 7b: Moonstem Studio viewer** *(done 2026-11-06)*: `python -m moonstem studio`. Graph of notes,
  clusters as regions, bridges, universe switcher, note panel, "see what the AI sees" recall trace, live
  updates, cluster renaming. Design: true-black flat style, moonlight (#f3d27a) as the one data hue.
- [ ] Obsidian export (optional).
  JSON backup and restore, optional Obsidian `.md` export.
- [ ] **Phase 11: Session memory** *(planned 2026-11-30, feature first)*
  - [x] 11a. (done 2026-11-30; recall events and the before-exit summary hook moved to 11b) Spike: how to learn the real Claude Code session id for MCP saves (transcript parsing in the Stop hook vs process id + time window) and a hook point to write the summary before exit. Schema v7 (`sessions`, `session_events`, `inferred` flag), migration, capture of create/edit/recall/open events with time.
  - [x] 11b. (done 2026-11-30) Correlation (shared notes, same project, time closeness -> weighted session links), auto session summary note, MCP tools `memory_sessions` / `memory_session_get`, recall shows origin ("from your Nov 12 moonstem session") and a small same-project boost.
  - [x] 11c. (done 2026-11-30) Backfill sweep (transcripts -> history -> project guess), `moonstem sessions backfill [--dry-run]`, sync of the new tables (schema must match on both PCs), tests (migration, attribution, correlation, sync, undo), eval/tune/fuzz.
- [ ] **Phase 12: Studio session views** *(note's session trail, click a session to light up what it touched, sessions lane + edit timeline)*
- [ ] **Phase 13: Studio redesign** *(galaxy + hub, Home dashboard, morphing views; renderer spike under a 16 GB RAM budget)*
- [ ] **Phase 14 (optional): Reflect** *(consolidate patterns across sessions into insight notes)*
- [ ] **Phase 8: Later**
  Own visual viewer (web), Notion importer, optional embeddings.

Each phase ends with something that works, passes its tests, and adds its new concepts to
[`LEARN.md`](LEARN.md).
