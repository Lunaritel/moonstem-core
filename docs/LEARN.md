# Learning notes

Concepts used in Moonstem, explained plainly. Each phase adds a section.

## Phase 1: Core store

### Database, tables, rows
A **database** stores data so programs can find it quickly. A **table** is like a spreadsheet:
**columns** are fields (`title`, `body`), **rows** are records (one node). Moonstem uses
**SQLite**, a full database that lives in one file (`moonstem.db`) and comes built into Python.

### SQL
The language for talking to databases. Four basic verbs:
```sql
INSERT INTO nodes(id, title) VALUES ('abc', 'Mitochondria');  -- add a row
SELECT title FROM nodes WHERE id = 'abc';                     -- read rows
UPDATE nodes SET body = '...' WHERE id = 'abc';               -- change rows
DELETE FROM nodes WHERE id = 'abc';                           -- remove rows
```
See `moonstem/db.py` for our real tables.

### Primary key and foreign key
- **Primary key:** the column(s) that uniquely identify a row. A node's `id` is unique, and so is the
  pair `(universe, name)` for a space.
- **Foreign key:** a column that must point at a row that exists. `edges.src` must be a real
  node id, so the database itself refuses broken links. `ON DELETE CASCADE` means
  "if the node is deleted, delete its links too."

### Parameterised queries (`?`)
We never paste user text directly into SQL. We write `WHERE id = ?` and pass the value
separately. Otherwise text like `'; DELETE FROM nodes; --` could run as code. That attack is
called **SQL injection**.

### Index
An index is a sorted lookup structure, like the index at the back of a book. Without one,
finding a row means checking every row ("full scan"). With one, it's a few jumps even across
millions of rows. That's what `CREATE INDEX edges_dst ON edges(dst)` is for: finding
"everything that links *to* X" fast.

### Full-text search (FTS5) and BM25
A normal index finds exact values. A **full-text index** maps every *word* to the nodes that
contain it. It's also called an **inverted index**:
```
"mitochondria" → [node 12, node 40]
"energy"       → [node 12, node 7, node 88]
```
**BM25** is the standard formula for ranking matches. A node scores high when:
1. it contains the search words, and **rare** words count more than common ones
   ("mitochondria" is more telling than "make");
2. the word appears several times, with diminishing returns;
3. the text is short. A match in a 1-line note means more than one in a 10-page note.

We also weight *where* the match is: title ×6, tags ×4, summary ×3, body ×1.
**Stemming** (the `porter` tokenizer) reduces words to a root, so "running" matches "run".
All of this is ordinary code, so it costs **zero AI tokens**.

### Triggers
SQL that runs automatically when rows change. Ours keep the search index in sync: whenever a
node is inserted, updated or deleted, a trigger updates `nodes_fts` too.

### Transactions
`with self.db:` wraps several changes into one **transaction**: either all of them happen or
none do. If the program crashes halfway through saving a node and its history entry, you never
end up with one saved and not the other. This is the "A" (atomicity) in **ACID**.

### Graph: nodes and edges
A **graph** is things (nodes) plus connections (edges). Ours are:
- **directed:** `Cells --part_of--> Biology` has a direction.
- **typed:** `rel` says what kind of link it is (`part_of`, `causes`, `inspired_by`...).
- **weighted:** `weight` from 0 to 1 says how strong the connection is. Search uses this in Phase 4.

### Universes (the reality wall)
Every node belongs to a universe: `real`, or one per fictional world. Search stays inside one
universe unless you explicitly ask for all of them. A link across universes is refused unless
`cross_universe=True`. The rule is enforced in code, so the AI can't break it by accident.

### Version history and undo (an "undo stack")
Before every change we save what's needed to reverse it in the `history` table, as a **JSON**
snapshot. JSON is a simple text format for structured data: `{"title": "Gym", "version": 1}`.
`undo()` takes the newest entry, reverses it, and removes it: **last in, first out (LIFO)**,
like a stack of plates.

### Schema versioning (migrations)
The **schema** is the shape of the database (its tables and columns). We store a version
number in the file (`PRAGMA user_version`). When a later phase changes the schema, the code
sees an old file and upgrades it step by step. That's called a **migration**.

### Unit tests
Small programs that check the real program works: "add a node, undo, is it gone?" Run them
with `python -m unittest -v`. Whenever we change something, the tests tell us if we broke
anything that worked before. That's a **regression**.

### How big is it? (storage)
Measured with 10,000 notes of about 300 characters each: **11.6 MB, ~1.2 KB per note**.
The raw text is only about a third of that. The rest is the search index (the word → notes
map) and bookkeeping. That trade is worth it: the index is what makes search instant.
For scale, one phone photo is about 3–5 MB.

- **Where:** `~/.moonstem/moonstem.db` (on Windows `C:\Users\<you>\.moonstem\`). Change it
  with the `MOONSTEM_DB` environment variable.
- **WAL (write-ahead log):** you may see `moonstem.db-wal` next to it. New writes go there first
  and get folded into the main file regularly. That's safer if the program crashes mid-write.
- **VACUUM:** deleting rows leaves empty space inside the file, which gets reused later.
  `python -m moonstem compact` rebuilds the file so that space goes back to your disk.

## Phase 2: Smart linking

### TF-IDF: how important is a word to a note?
To compare notes without an AI, each note becomes a list of word weights:
- **TF (term frequency):** how often the word appears in *this* note. We use `1 + log(count)`,
  so the 10th mention adds less than the 2nd. That's "diminishing returns" again.
- **IDF (inverse document frequency):** how *rare* the word is across all notes,
  `log(total notes / notes containing it)`. "Mitochondria" (in 3 of 1,000 notes) gets a big
  weight. "Today" (in 600 notes) gets almost none.
- **weight = TF × IDF.** Words in the title count 3×, tags 2×.

### Cosine similarity: comparing two weight-lists
Picture each note as an arrow in a space with one direction per word. Two notes about the same
things point the same way. **Cosine similarity** measures that angle: 1.0 means they point exactly
the same way, 0 means they share nothing. It ignores length, so a short note and a long note
about the same topic still match. See `moonstem/similarity.py`.

### Candidate generation + reranking
Scoring a new note against *every* stored note gets slower as the network grows. So instead:
1. **Candidates (fast, rough):** ask the full-text index for ~20 notes sharing the new note's
   most *distinctive* words.
2. **Rerank (precise):** compute cosine similarity for just those 20.

Search engines and recommendation systems work the same way.

### Thresholds
A **threshold** is a cut-off. Auto-link if similarity ≥ 0.20. Warn about a duplicate if ≥ 0.85.
We picked these by trying sample notes and looking at the scores (`v.similar(id)` shows them).

### Stemming
Reducing words to a root so variants match: "cells" → "cell", "running" → "run". `text.stem()`
is a tiny version with a few rules. The search index uses the full **Porter stemmer**.

### Memoization (caching)
Saving a note compares it against ~20 others. Re-reading and re-counting their words every time
was the slowest part, measured with a **profiler** (a tool that shows where time goes). Now
word counts are remembered per note *version*. An edit bumps the version, so an outdated cached
result can never be used. `@lru_cache` does the same for `stem()`. **LRU** = "least recently
used": when the cache is full, it forgets what hasn't been used for longest.

### Big-O: how cost grows
**O(n)** means the work grows in step with the data (2× notes → 2× time). **O(n²)** means it grows
with the square (2× notes → 4× time). That's why tags don't create links: 1,000 notes sharing
`#school` would need ~500,000 links. A benchmark also caught a hidden O(n) cost: saving got
slower as notes were added, because common words matched thousands of notes. Fix: only use
distinctive words to find candidates.

### Stubs
A `[[Link]]` to a note that doesn't exist yet creates a **stub**, a placeholder with just a title.
When a real note with that title is saved, the stub is filled in, and every link that pointed at
it now points at real content.

### Migrations, for real
Phase 2 added a column to `edges` (`origin`: manual / auto / wikilink) and to `history`
(`batch`). An existing Phase 1 file is upgraded automatically on open: `ALTER TABLE ... ADD
COLUMN`, inside a transaction, then the version number goes 1 → 2. A brand-new file is built
the same way (v1, then every migration), so the upgrade path is tested on every install.

### Batches: undo as a unit
Saving one note might also create 2 stubs and 5 links. Each small step is logged, all with the
same **batch** number, and `undo()` reverses a whole batch, newest step first. So "undo" means
"undo my last *action*", not "undo one tiny internal step".

## Phase 3: Clusters

### Community detection and modularity
A **community** is a group of nodes with many links inside it and few links out. **Modularity**
scores a grouping: (link weight inside groups) minus (what you'd expect if the same links were
placed at random). 0 means no better than random, around 0.3 or more means real structure, and
the maximum is 1. See `modularity()` in `moonstem/clusters.py`.

### The Louvain algorithm
The standard way to find communities. It repeats two steps:
1. **Local moves:** every note starts alone. Each note looks at its neighbours' groups and joins
   whichever one raises modularity the most. Repeat until nobody wants to move.
2. **Aggregation:** each group is squashed into one "super-node" (internal links become a
   self-loop), and step 1 runs again on that smaller network. Groups of groups form.

It stops when nothing improves. It's a **greedy** algorithm: it always takes the best immediate
move. That isn't guaranteed to find the perfect answer, but it's fast and very good in practice.
We use a fixed random **seed** so the same network always gives the same clusters.

### Resolution: the "zoom" knob
Modularity has a **resolution** parameter. Low resolution prefers a few big groups (zoomed out),
high resolution prefers many small ones (zoomed in). Top-level sections use 0.4, sub-sections
0.7, sub-sub-sections 1.0. We tuned these by testing several values across random seeds and
picking the one that found the real structure most reliably. That's called a **parameter sweep**.

### Recursion: sections inside sections
**Recursion** means a function that calls itself on a smaller piece of the problem.
`_split()` finds groups, then calls `_split()` on each big group to find sub-groups, and so on,
up to 3 levels deep.

### Seeing patterns in noise (and two guards against it)
Clustering algorithms *always* find groups, even in random data. Our first 10k-note benchmark
invented 1,279 clusters out of 40 real topics. Two guards fixed it:
1. **Modularity check:** a split must score ≥ 0.3. That works for small, dense networks, but
   large **sparse** networks (few links per note) score high even at random.
2. **Meaning check:** sub-sections must talk about *different things*. If two sibling groups'
   keyword signatures are ≥ 0.5 similar, they're merged back. In our data, real topics scored
   ≤ 0.05 against each other, while halves of one topic scored 0.87, so the gap is huge.

After the fix: exactly 40 clusters out of 40 topics.

### Union-find
The data structure used to merge groups. Each group points to a "representative". Merging two
groups means pointing one representative at the other. Finding a group's representative means
following pointers to the end, with **path compression** (shortening the pointers as you go)
keeping it fast.

### Keyword signatures
TF-IDF from Phase 2, applied to a whole cluster: a word scores high if many of the cluster's
notes use it (common inside) and few notes overall do (rare outside). The top 3 words become the
automatic name, like "dune · arrakis · paul".

### Membership strength, weak ties and bridges
A note's strength in a cluster is the **share of its link weight** that goes into that cluster.
Every tie of 5% or more is stored, so each note has a profile across the web, not one box.
A **bridge** is a note with 25% or more in two or more clusters. Your essay on Dune bridges
"Biology" and "Dune".

### Jaccard similarity: keeping clusters stable
Each re-run rebuilds the clusters from scratch. To recognise "this is the same Biology cluster as
last time", new and old clusters are compared by **Jaccard similarity**: shared members ÷ total
distinct members. With 30% or more overlap it's the same cluster, so it keeps its id and any name
you gave it.

### Derived data
Clusters can always be recomputed from notes and links, so they're **derived data**. They live
in their own tables, aren't in the undo history, and can be wiped and rebuilt at any time.
Notes and links are the **source of truth**.

## Phase 4: The search pipeline

### Beam search: following a few paths, not one
To route a question down the cluster tree, we don't just take the single best branch, because one
wrong turn would lose the answer. **Beam search** keeps the best 3 ("the beam") at each level.
It's used in route-finding, speech recognition and the way AI models pick words.

### Spreading activation
A model of how memory works: thinking of one thing "lights up" related things. Each seed note
gets energy equal to its relevance, and passes energy × link weight × 0.35 to each neighbour,
for 2 hops. A note reached from several places keeps its **strongest** incoming flow (max).
Adding the flows up (sum) let busy hub notes like "Dune" outrank the actual answers.
That's how "who is the main character of the book my English essay is about?" finds Paul
Atreides: essay → Dune → Paul.

### Hebbian learning: "fire together, wire together"
A rule from neuroscience: neurons that activate together strengthen their connection. Here,
when the AI opens two notes from the same search, a **learned association** between them grows
by 0.1 (capped at 0.6). It **decays exponentially**: unused, it loses half its strength every 90
days. `strength × 0.5 ^ (days / 90)`. Same idea as radioactive half-life.

### Evaluation: measuring instead of guessing
`tests/eval_data.py` holds 50 realistic notes and 30 questions with known right answers.
- **Recall@k:** the share of questions whose right answer is in the top k results.
- **MRR (mean reciprocal rank):** score 1 if the answer is 1st, ½ if 2nd, ⅓ if 3rd..., averaged.
  It rewards putting the answer *high*, not just somewhere.

Results: keyword search alone got 93% in the top 5. The full pipeline gets 100%, MRR 0.89.
Run `python -m tests.eval` any time.

**Overfitting warning:** with only 30 questions, one question is 3%. Tuning too hard to one
small test makes settings that only work on *that* test. So we picked settings that were
consistently good across variations, not the single best score.

### Precision vs. recall, and filler
Returning more results finds more right answers (**recall**) but includes more junk (lower
**precision**). The 40% tail cut-off drops results scoring under 40% of the best one: the biology
question went from ~584 tokens to ~366 with the same answers. Unused budget stays unused.

### The query planner and EXPLAIN
SQL says *what* you want, and the database decides *how*. That's its **query planner**. Ours made
a bad choice: to find the links of 200 notes, it scanned all 10,000 notes first, which took
2.4 seconds per search. `EXPLAIN QUERY PLAN` shows the plan. `CROSS JOIN` tells SQLite "keep
my order", and it dropped to 89 ms. Then loading only small columns for ranking (and full
text just for the winners) got it to **37 ms**.

### Profiling, again
Every big speed-up in this project came from measuring first (`cProfile`). The slow part was
never where we guessed.

## Phase 5: Connecting to Claude

### Libraries, packages and dependencies
A **library/package** is code someone else wrote that you install and use (`pip install mcp`).
Once your project needs it, it's a **dependency**. Moonstem's core still has none. Only the
Claude connection needs `mcp`, so it's an **optional dependency** (`pip install -e ".[mcp]"`).
**Version pinning** (`mcp>=2.3,<3`) says which versions we've tested. A major version jump
(2 → 3) usually means breaking changes, like v2 renaming `FastMCP` to `MCPServer`.

### Editable installs
`pip install -e .` installs Moonstem *from this folder*: Python runs the code here directly, so
edits take effect immediately and `python -m moonstem` works from any folder. Catch: if this
folder moves or is deleted, the installed Moonstem breaks.

### Protocols, servers, stdio
A **protocol** is an agreed message format both sides speak. **MCP** messages are JSON, like
`{"method": "tools/call", "params": {"name": "memory_remember", ...}}`. A **server** is a
program that waits for requests and answers them. Claude Code starts ours and talks to it over
**stdio** (standard input/output: the program's "keyboard in" and "screen out" streams).

### Hooks
Programs that run automatically on events. Ours runs on every message you send
(`UserPromptSubmit`): it reads the message as JSON on stdin and writes JSON back with extra
context. Rule #1 for hooks: **never break the thing you're hooked into.** Every error is caught
and logged, and your message goes through untouched.

### Startup cost and lazy imports
A hook starts a fresh Python process per message, so startup time matters. Measured on this
machine: bare Python ~200 ms. Moonstem used to load all of itself (clustering, recall...)
even for "ok". **Lazy imports** (PEP 562 `__getattr__` in `__init__.py`, imports moved inside
functions) load parts only when needed.

### Character encodings and the BOM
Text is stored as bytes, and an **encoding** maps between the two. **UTF-8** handles every
language and symbol. Windows consoles often default to an older one (cp1252), which can't print
"✓" or "·", so we switch stdout to UTF-8. PowerShell also adds a **BOM** (byte order mark,
`EF BB BF`) at the start of piped text, which broke JSON parsing. Decoding with `utf-8-sig`
ignores it.

### Pattern matching for secrets (regular expressions)
A **regular expression** (regex) describes a text shape: `\bsk-[A-Za-z0-9_-]{20,}` means "sk-
followed by 20+ key characters". The guard has patterns for keys, passwords and ID numbers.

### The Luhn checksum
Every real card number passes a simple test. From the right, double every second digit
(subtracting 9 if the result is over 9), then add everything: the total must end in 0. Random
16-digit strings pass only 1 in 10 times, so this cuts false alarms (order numbers, ISBNs)
a lot.

### Safe config edits
The installer edits your Claude Code settings, which also hold Orca's hooks. So it:
1. **backs up** the file first,
2. **adds** its entry without touching others, recognising its own entry by a marker,
3. writes **atomically**: to a temp file, then swaps it in, so a crash can't leave a half-written file,
4. is **idempotent**: running it twice changes nothing the second time.

### Testing for real
Unit tests check pieces. A **live test** checks the whole thing: we started a fresh
`claude -p` session against a *throwaway* database. It answered "when is my biology test?"
purely from the hook, and when told "I switched my gym days" it **updated** the existing note
instead of duplicating it.

### Smoothing (a bug found in the first real use)
The first real check saved one note ("Moonstem"), then asked "what is my memory project
called?" and got nothing back. With only 1 note, IDF says every word *in* it is common (in
100% of notes, so weight ≈ 0.3) and every missing word is very rare (weight ≈ 1.4). So the one
absent word ("called") outweighed the two matching ones. **Smoothing** fixes this kind of
small-data problem by mixing in a sensible assumption. Here: compute rarity as if there were
at least 50 notes. Big collections are unaffected. A **regression test** now checks this case.
Lesson: edge cases like "empty" or "tiny" are where systems break first.

### Tuning a threshold properly (the hook's cut-off)
The hook attaches memory only above a relevance cut-off. The first guess, 0.25, turned out to
silently skip about **1 in 3** answerable questions. Tuning it taught four lessons:
1. **A trade-off, not a right answer.** Lower cut-off = more answers found, but more noise on
   unrelated messages. We measured both, plus the tokens wasted, at 7 settings.
2. **Measuring can change what you measure.** Each recall updates usage counts, so the same
   question gave different results on later runs. Fix: run each question *once*, record its
   score, and compute every cut-off from those numbers. That makes the test **deterministic**.
3. **Look at the failures, not just the score.** Two "misses" weren't threshold problems at all.
   "What are mitochondria for" was thrown away as if it were "ok" (only one meaningful word),
   and "in Varn, ..." matched every Varn note through the word "Varn". Fixing those bugs moved
   results more than any threshold did.
4. **Held-out set.** Tuning on a set of questions can make settings that only work on *those*
   questions. That's **overfitting**. So we wrote 28 new questions *after* tuning and checked
   the chosen setting on them: still 100% answered. It **generalises**.

We also tried an idea that didn't pay off (a smaller budget for borderline matches): it saved
~20 tokens but lost answers, so it was dropped. Measuring lets you reject ideas, not just
confirm them.

### Fuzz testing
Instead of writing tests one by one, a **fuzzer** throws thousands of random operations (save,
edit, link, merge, delete, undo) at the system and checks **invariants** after every step:
things that must *always* be true. "The search index matches the notes", "no link points to a
missing note", "undo restores exactly the previous state". `python -m tests.fuzz 1500 1` runs one
(1500 steps, random seed 1). 6,300 random steps found nothing, which is strong evidence the
storage core is solid. A fuzzer can't find bugs that only appear with *two programs at once*, though.

### Concurrency: two processes, one database
In real use two Moonstem processes run at the same time: the hook (a fresh one per message) and
the MCP server (long-running). SQLite allows many readers but only **one writer** at a time.
The hook used to *write* (usage counts), so whenever the server was saving, the hook waited 5
seconds for the **write lock**, then failed: "database is locked". Fix: the hook opens the file
**read-only**. In **WAL** mode readers see the last saved version and never wait for writers.

### Session-scoped undo and conflict detection
Two Claude sessions share one undo history, so "undo" could reverse the *other* session's work.
Now every change is tagged with a session id, and Claude's undo only touches its own. One more
trap: if session B edited a note *after* session A did, undoing A's edit would silently wipe B's.
So undo checks for later changes to the same notes and refuses if it finds any. That's **conflict
detection**, the same idea Git uses when it refuses to overwrite someone else's commits.

### Lexical vs. semantic search (research)
Moonstem matches **words** (lexical search). It can't know "car" ≈ "vehicle", or that "The Name
of the Wind" isn't about your dog's name. Two well-studied fixes:
- **Document expansion (doc2query):** add the words people would *ask with* to each document
  when it's saved. Search engines use this as a standard baseline, and it costs nothing at search time.
- **Embeddings:** turn text into number-lists where similar *meanings* land close together.
  **Static embeddings** (like Model2Vec) do this with a lookup table instead of running a neural
  network, so they're small (~30 MB) and fast on a normal CPU.
- **Hybrid search + Reciprocal Rank Fusion (RRF):** run both searches and combine their
  *rankings* (score = Σ 1/(60 + rank)) rather than their raw scores, which live on different scales.

## Phase 6: Meaning search

### Embeddings: meaning as a list of numbers
An **embedding** turns text into a list of numbers (here 256) so that texts with similar
*meaning* get similar lists, even with no words in common: "what car do I have" and "my vehicle
is a Honda Civic" score 0.51, while "explain recursion" vs a guitar note scores 0.12. Comparing
two lists uses the same **cosine similarity** as Phase 2.

### Static embeddings (why this one is cheap)
Big embedding models run a neural network on every text. **Static** ones (Model2Vec) were
*distilled* from such a model into a single table: one row of 256 numbers per word-piece.
Encoding = look up each piece's row and average. The whole model is one 30 MB file, and encoding
a note takes ~1.5 ms on a normal CPU. The trade-off: averaging means filler words dilute the
meaning ("what car do I have **these days**" scores lower), and some links are weak ("drive" ↔
"vehicle" only 0.23).

### WordPiece tokenization
How the model splits text: lowercase, strip accents, split off punctuation, then break each word
into the longest known pieces: "unhappiness" → `un`, `##happi`, `##ness` (`##` = continues a
word). We re-implemented it in ~60 lines and checked it against the official library on 412
texts: worst match 0.999 (1.0 = identical).

### Memory-mapping and file formats
`model.safetensors` is 8 bytes (header size), a small JSON header (shape and type of the table),
then raw numbers. **Memory-mapping** (`np.memmap`) treats the file as if it were in RAM, and the
operating system loads only the parts we touch. The lite version goes further: it `seek`s
straight to the ~10 rows a question needs.

### Hybrid search
Word search is precise but blind to synonyms. Meaning search catches synonyms but also
near-misses ("experiment" ≈ "science fair"). So we blend them: score = 0.6 × word + 0.4 × meaning,
where meaning is first **rescaled** (unrelated texts still score ~0.1–0.2, so similarity 0.25
becomes 0 and 0.70 becomes 1).

### Evaluating fairly: generated test sets and a final exam
If you write the test questions yourself, you unconsciously write ones your system handles. So
a **fresh Claude session**, which saw only the notes and never our questions, generated keywords,
reworded questions, and later a **final exam**. Three tiers:
1. **tuning set:** used to pick settings,
2. **held-out set:** checked after picking, but we looked at it, so it's no longer pure,
3. **final set:** generated *after* everything was chosen, used exactly once.
Results on the final set were honest and mixed: better ranking, the same answers found, and more
memory attached to unrelated messages. Reading those cases showed most were useful context
("help me text Sam" → the Sam note).

### Startup cost, again (why the hook is "lite")
Importing **numpy** took 1–1.5 s per launch on this machine (antivirus scanning its files), too
much before every message. So the hook uses a pure-Python version that compares meaning only on
its short list (word matches + topic clusters). For ~60 notes that's about a millisecond without
numpy. A `-X importtime` trace also found Python's internet library (`urllib`) being loaded at
startup just for the one-time download: ~0.4 s wasted per message, fixed with a **lazy import**.

## Phase 6b: The background service

### Processes and startup cost
Every program you run is a **process**. Starting one costs time: Python itself (~0.2–0.9 s
here), then loading Moonstem, then numpy (1–1.5 s here). The hook used to start a fresh
process for *every message*. A **background service** (a *daemon*) starts once and stays
running with everything loaded, so each message only has to *ask* it.

### Client and server over HTTP
The service is a tiny web server (Python's built-in `http.server`); the hook is the **client**.
They talk **HTTP**, the same language browsers use: the hook sends a `POST /hook` request with
your message, and gets the memory block back. The client is `curl`, a small program built into
Windows that starts in ~85 ms, much faster than Python.

### Localhost, ports and keys
`127.0.0.1` ("localhost") means *this computer*: nothing on the network can connect. A **port**
(47815) is like an apartment number on that address, telling the operating system which program
gets the request. Other programs on your computer could still knock, so every request must carry
a **secret key** in a header (`X-Moonstem-Token`), kept in `~/.moonstem/daemon.header`. A website
open in your browser can't add that header to a request to localhost (browsers block it
unless the server explicitly allows it, and ours never does), so it can't read your memory.
Keys are compared with `secrets.compare_digest`, a **constant-time comparison**: comparing
character by character and stopping at the first difference would leak how much of a guess
was right through timing.

### One copy only, and cleaning up
Only one program can listen on a port. A second copy tries, gets "address in use", and quits:
a simple **single-instance lock**. (Windows normally lets programs share a port if they ask
for "reuse", so ours explicitly doesn't.) A watcher thread shuts the service down after 30
idle minutes, or as soon as Moonstem's code files change, so it never runs old code.

### Detached processes
The fallback starts the service with `pythonw.exe` (Python without a console window) as a
**detached** process: it keeps running after the program that started it exits, with its own
process group and no window.

### Shell fallback: `a || b`
Claude Code runs hook commands with **bash**, which we verified with a throwaway test
session. `a || b` means "run b only if a failed". So the hook is: ask the service with curl
`||` run the search in Python (which also starts the service for next time). Catch: a program
reading **standard input** consumes it, so the message is saved first and fed to whichever side
runs. (Since v0.1.9 it's saved with bash's own `read` and fed with `<<<`, not `$(cat)` and a pipe: see
"Processes cost" below.)

### Measured
Per-message recall: 0.7–3 s → ~0.1–0.25 s. RAM: ~42 MB (Spotify: typically 200–500 MB).

## Phase 6c: OpenCode integration

### One brain, two clients
Claude Code and OpenCode now share the *same* memory file. That works because both speak
**MCP** (Phase 5): one standard protocol, many AI tools. What you tell one, the other knows.

### Plugins and hooks in another language
OpenCode plugins are JavaScript modules that export functions for named **hooks**. We read the
hook names straight from OpenCode's type definitions (`index.d.ts` in its plugin package),
not from blog posts, because hooks get renamed and outdated guides are common. Ours uses two:
`chat.message` (a message arrives → fetch memory from the background service) and
`experimental.chat.system.transform` (right before the model is called → add the memory to the
**system prompt**). Hooks marked "experimental" may change, so the plugin swallows every error:
an integration must never break the app it plugs into.

### System prompt vs. conversation history
Claude Code's hook adds memory *into the conversation*, so each message's block stays there and
costs tokens on every later turn. OpenCode lets us put it in the **system prompt**, rebuilt
for every request, so the block is *replaced* each turn and only the current memory is included.

### Editing a file with comments: JSONC
`opencode.jsonc` is JSON with `//` comments. Python's `json` module would delete them on save.
So the installer edits it as **text**, between marker comments (`// >>> moonstem` … `// <<< moonstem`),
and checks the result by *parsing it* (comments stripped) before writing. Tests prove that
removing the block restores the file **byte-for-byte**.

### Race conditions
An **order-dependent test failure** exposed a real gap: asking the background service to stop
while it was still starting did nothing, because it couldn't take requests yet, and it came up
anyway. That's a **race condition**: the outcome depends on which of two things happens
first. Fix: a "starting" marker file that's removed only when the service is fully ready, and
`stop()` waits for it.

## Phase 7a: Backups

### Source data vs. derived data, again
A backup only needs the **source of truth**: notes, links, keywords, universes, learned ties,
and the names given to clusters. Everything **derived** (meaning-vectors, clusters, the search
index) is rebuilt from that on restore, which keeps backups small (your 12 notes: 21 KB) and
means a backup never contains stale derived data.

### Round-trip testing
The strongest test of a backup system: back up → restore → compare *everything* with the
original. We did it on hand-made memories and on three messy ones built by the fuzzer's random
edits (up to 159 notes, 543 links): identical every time.

### Rotation
Daily backups would pile up forever, so the oldest are deleted once there are more than 14.
That's **backup rotation**. Files are named `moonstem-YYYY-MM-DD...`, so sorting by name is the
same as sorting by date.

## Phase 7b: Moonstem Studio

### An app window is a web page in a frame
Obsidian, Discord and VS Code are web pages inside app windows (Electron bundles a whole Chrome).
The Studio uses **pywebview**: a real window that draws with the **Edge engine already in Windows
(WebView2)**, so it adds about 1 MB instead of about 150 MB. The page calls Python directly through a
**bridge** (`window.pywebview.api.graph("real")`): no web server, nothing reachable from outside.

### Graph layout: force-directed with compound nodes
Where should 50 dots go? A **force-directed layout** simulates physics: links pull like springs,
every dot pushes others away, and the system settles. Sections are **compound nodes** (boxes that
contain nodes). The default algorithm let boxes overlap, so we switched to **fCoSE**, built for nesting.

### Map labelling: constant size + greedy collision culling
Map apps keep labels the same on-screen size at every zoom. Showing every label overlaps, so we
place them in priority order (selected, important, well connected) and skip any label whose box
would overlap one already placed, or another dot. That's a **greedy algorithm**: always take the best
remaining choice. Text width comes from the real font (`canvas.measureText`), not a guess.

### Design by rules, then by looking
A design skill dealt a style (true-black flat): colour only on data, elevation by lightness steps,
no gradients, glows or shadows at rest. A linter and a browser inspector checked the rules. Then
five rounds of *looking at screenshots* found what the rules can't: regions overlapping, labels
vanishing, collisions, tiny dots, too much small text. Measuring is the floor; looking is the grade.

### Drawing an icon with no image library
The app icon is computed pixel by pixel: for each pixel, is it inside the crescent (a disc minus
an offset disc), the stem (points near a **Bézier curve**) or the root (a small disc)?
**Supersampling** (testing 16 points per pixel and averaging) gives smooth edges instead of jagged
ones. The pixels are then encoded as **PNG** by hand (rows + `zlib` compression + checksums) and packed
into an **.ico**, which is just a little directory of the same picture at several sizes.

## Phase 9a: Writing mode foundations

### The manuscript lives in plain files
A story is a folder of Markdown chapters plus a small `story.json` (title, world, chapter order).
The prose never goes into the memory database: files are portable, readable in any editor, and
easy to back up or put under version control. The memory only holds what's *extracted* from them.

### Autosave with debouncing
Saving on every keystroke would hammer the disk. **Debouncing** waits until you pause (700 ms)
and then saves once; any keystroke before that restarts the timer. Ctrl+S saves immediately,
and switching chapters or modes "flushes" (saves) anything still pending first.

### Path traversal protection
A chapter name like `../story.json` could trick naive code into writing outside the story's
folder. That's a **path traversal** attack. Every chapter path is resolved to its real
location and must sit directly inside the story's `chapters/` folder, or it's refused.

### One heading, two views
A chapter file starts with `# Title`. The editor shows the title in its own field and the
body below, then joins them back on save. A test checks the round trip is **byte-for-byte**
identical, so opening and saving a chapter never changes the file by itself.

## Phase 9b: the AI chat

### Calling an AI over HTTP
DeepSeek is a web API: Moonstem sends an HTTP POST with the conversation as JSON and gets the
reply back. It uses the same format as OpenAI's API, so Python's built-in `urllib` is enough and no
SDK is needed. The key travels in the `Authorization` header and is read from the
`DEEPSEEK_API_KEY` environment variable, so it never sits in a file Moonstem writes.

### Streaming with Server-Sent Events
With `"stream": true` the server doesn't wait until the whole reply is ready. It keeps the
connection open and sends lines like `data: {"choices":[{"delta":{"content":"Mira"}}]}`, one
small piece at a time, ending with `data: [DONE]`. That's **Server-Sent Events (SSE)**. Reading
the pieces as they arrive is why text appears word by word.

### Polling
The Studio's page and Python only talk in request/answer pairs: the page asks, Python answers once.
Python can't push text to the page by itself. So the reply runs in a **background thread** that
collects text, and the page asks "anything new since character N?" about 11 times a second. That's
**polling**. It's simple, and at this rate it looks the same as a live stream.

### Prompt caching and message order
DeepSeek remembers the beginning of recent requests. If a new request starts with the exact same
text, that part is a **cache hit** and costs ~50× less. A cache only matches from the start, so the
parts that never change (the instructions) go first, then the conversation (which only grows at the
end), and the parts that change every turn (lore, the chapter, the new request) go last.

### Counting cost honestly
Every reply ends with a `usage` record: input tokens that hit the cache, input that missed, and
output tokens (including the model's hidden "thinking" tokens). Moonstem multiplies those by the
published prices (half off outside peak hours) and appends one line per call to `usage.jsonl`. The
tracker just adds those lines up. The cost always comes from the counts DeepSeek reports, never
from guessing by text length.

### Testing against a fake server
The tests start a tiny HTTP server on this computer that answers in the same SSE format, and point
Moonstem at it. That checks the real network and parsing code without spending money or needing
the internet. A **test double** like this is a common way to test code that depends on outside
services.

## Phase 9c: lore extraction

### Fingerprints: noticing what changed without keeping copies
To send only new or edited paragraphs, Moonstem stores a **fingerprint** of each paragraph it has
already read: a short hash (SHA-1, cut to 16 characters). A hash function turns any text into a
fixed-length code, and the same text always gives the same code, while even a one-letter edit gives a
completely different one. So "have I read this paragraph?" becomes "is its code in my list?". That's
fast, and the list stays small because it holds codes, not the text.

### Structured output (JSON mode)
For lore, Moonstem doesn't want prose back: it wants a list it can act on. DeepSeek's JSON mode
promises the reply is valid JSON, and the prompt shows the exact shape (title, kind, action, facts...).
Even so, the code **validates** every item (a known kind? a title? sensible length?) and drops what
doesn't fit. Rule of thumb: treat anything that comes from outside your program, an AI included, as
untrusted input.

### Trust, but verify the AI's labels
The AI says whether an item is "new", an "add"ition, a "change" or a "conflict". Moonstem checks it
against the real notes: a "new" note whose title already exists becomes an addition (so no
duplicates), a fact already in the note is skipped, and anything touching an important note is
held for review whatever the AI said. The AI suggests; plain code makes the final call, so a
wrong label can't sneak a big change through.

### Reasoning effort
Models like DeepSeek V4.1 "think" before answering, and thinking tokens are billed as output.
`reasoning_effort: "low"` keeps that short. It's right for a routine sorting job like lore
extraction. The story chat keeps the default (high), where quality matters more than a fraction of a cent.

### Undo without a time machine
Each saved lore change is logged with what the note looked like before and the note's version
number afterwards. Undo puts the old text back, but only if the version still matches. If you've
edited the note since, undoing would wipe out your edit, so it refuses and says why. This is a
small form of **optimistic concurrency control**: assume no one else changed it, and check before writing.

## Phase 9d: the contradiction check

### Don't trust, verify (again)
The AI might "find" a contradiction in a sentence that isn't in your chapter, or name a lore
note that doesn't exist. Before showing a clash, Moonstem checks both: the note must exist in the
world and the quoted words must really be in the chapter. If the quote isn't there, the clash is
still shown, but without a "Fix text" button, so the AI can never rewrite text it imagined.

### Remembering "it's intentional"
When you mark a clash as intentional (a lie, an unreliable narrator), Moonstem keeps it in a small
list. Every later check tells the AI about the list, *and* filters the results itself, so even if
the AI flags it again you won't see it. Two independent safeguards are more reliable than one.

### Race conditions and locks
The Studio's bridge can be called from several threads at once: the chat reply and the
contradiction check start at the same moment. Both used the same SQLite connection, and a
connection can't do two things at once, so one of them crashed. That's a **race condition**: the
bug only appears when two things happen to overlap. The fix is a **lock**: a token only one thread
can hold at a time; the others wait their turn. The slow part (waiting for the AI over the
internet) happens *outside* the lock, so nobody waits on the network. A test starts 6 threads
hammering the bridge at once; without the lock it fails, with it it passes.

## Phase 9e: lore book and polish

### Caches and cache busting
Browsers keep copies of pages they've loaded (a **cache**) so the next load is faster. The
Studio's window is a browser too, and after an update it kept showing the old page layout with the
new code, which broke Write mode. **Cache busting** fixes it: the window opens `index.html?v=1a2b3c`,
where the code after `v=` is a fingerprint of the Studio's files. Change a file and the address
changes, and a new address is never in the cache. The page passes the same code on to its script
and style files.

### Real-window tests catch what unit tests can't
Both of those bugs passed every unit test and every screenshot. They only appeared when a script
drove the real Studio window: typing, sending, clicking buttons. Unit tests check the parts;
**end-to-end tests** check the parts working together, in the real environment, with real timing.

### Why replies stopped mid-sentence: max_tokens and thinking
Every request sets `max_tokens`, the most the model may produce. With a "thinking" model that limit
covers the hidden thinking *and* the visible answer. At 2,500 tokens, the AI sometimes spent
1,400 thinking and ran out of room partway through the scene. The server says why a reply ended in
`finish_reason`: "stop" means it finished, "length" means it hit the limit. Moonstem now
gives replies far more room, and when `finish_reason` is "length" it offers a Continue button.

## Write mode redesign: the AI edits the chapter

### Find-and-replace edits instead of rewriting everything
To change your chapter, the AI doesn't send the whole chapter back. It sends small edits: "find
this exact passage, replace it with this". That's cheaper (only the changed parts come back), and
safer: Moonstem only applies an edit if the passage appears in the chapter **exactly once**. Zero
times means the AI misquoted or you changed it; twice means the spot is ambiguous. Either way the
edit is skipped and you're told why, instead of something changing in the wrong place. (This is
the same idea code editors and tools like Claude Code use to edit files.)

### Apply to the live text, not the file
The edits are applied to the text in the editor on screen, then saved, not written straight into
the file. If they went into the file while you were still typing, the next autosave would write
your on-screen version over them, or they'd overwrite what you just typed. Doing it in one
place, in order, avoids that **lost update** problem.

### A reply as a little program
A reply is a sequence of steps (edit, add text, open a chapter, create one, rename) carried out in
order, like a tiny script. Each step's result (applied, failed, undone) is saved with the chat, so
after a restart the cards still show what happened and Undo still works.

### Markdown preview: parsing, and escaping first
Markdown is plain text with conventions (`**bold**`, `## heading`, `| table |`). Showing it
formatted means **parsing**: reading the text line by line, recognising which kind of block each
line starts (heading, list, table, quote, paragraph), then turning the inline marks into HTML.
The important safety step comes first: the text is **escaped** (`<` becomes `&lt;` and so on)
*before* any HTML is added. So if a chapter contains `<script>`, it shows up as those characters
and never runs. Forgetting this is the classic cause of **XSS** (cross-site scripting) bugs.

### Library defaults can quietly take features away
Copy and paste "didn't work" because the window library (pywebview) turns off text selection and the
right-click menu unless you ask for them. Nothing was broken in our code; a default was. Reading
the library's source (`edgechromium.py`, `customize.js`) showed both switches. Lesson: when a basic
thing fails in a framework, check its defaults before writing workarounds.

### The UI thread
Windows apps have one **UI thread** that owns the window. Changing a window's settings from any
other thread is unsafe (and usually throws). `form.Invoke(...)` hands the change to the UI thread
to run, which is how the right-click menu gets switched back on after the page loads.

### Prompts shape personality
The AI felt like a silent editor because its instructions said "at most two short sentences". The
model did exactly what it was told. Changing the instructions to "talk first, have opinions, ask
questions, then make the changes" changed the whole feel, without any code change.

### When the model leaks its own machinery
Models like DeepSeek are trained with special hidden markers for calling tools. Now and then one
"forgets" it has no tools and writes those markers into ordinary text (`</｜｜DSML｜｜ invoke>`).
They use a full-width bar `｜` that never appears in normal writing, so Moonstem can strip them
safely. The general lesson: output from an AI is input to your program, so clean it and check
it (a malformed edit is refused rather than pasted into your chapter).

### Fuzzy matching, carefully
An edit quotes a passage to change. The AI sometimes changes the spacing when it quotes (an extra
blank line, two spaces). Moonstem first looks for an exact match, then for the same words with
any spacing between them, and still insists on exactly one match. Loosening one thing (spacing)
while keeping the safety rule (one place only) is the trick.

### Same app, different homes: Microsoft Store apps
Apps from the Microsoft Store run in a sandbox (an "MSIX package"), so they often keep their files
somewhere other than the normal app version. The Claude desktop app's config is normally in
`%APPDATA%\Claude`, but the Store version keeps it in `%LOCALAPPDATA%\Claude-Data\claude_<id>`.
Moonstem's installer looks in both. Checking the real machine, instead of trusting the documented
path, is what found it.

### Hooks vs tools
Claude Code has **hooks**: commands it runs on events, such as each message you send, so Moonstem
can slip memory in automatically. The desktop chat app has no hooks, only **tools** Claude can
choose to call. So there, memory works by Claude *deciding* to look things up, which is why its
instructions (and your Claude preferences) tell it to do so at the start of every conversation.

## Save as you go

### Who should do the remembering?
Two designs: a separate cheap model re-reads every exchange afterwards, or the AI you're already
talking to saves things as it goes. The second is usually more efficient: that AI already has the
whole conversation in front of it (and cached), so saving costs one small tool call, while a
separate reader would need the conversation sent all over again. It's also more private, since
nothing goes to a second company.

### A safety net that can't loop
The Stop hook runs when Claude finishes a reply. If Claude saved nothing after a message with
substance, the hook answers "block" with a reason, which makes Claude carry on once to save (or
stop quietly). Claude Code then sets `stop_hook_active`, and the hook never blocks twice in a row.
Without that guard, a hook like this could make Claude loop forever.

## Map rework

### Diffing instead of redrawing
The map used to delete everything and draw it again whenever any note changed, which is why it
blinked. Now every dot and line has a **stable id** (a note's id, or "source>target:relation" for a
link). On a refresh Moonstem compares the new list with what's on screen: ids that disappeared are
removed, new ids are added, and existing ones just get their data updated. That comparison is called
a **diff**, and it's how React, Git and most UIs avoid redoing work.

### Invisible forces instead of boxes
The layout is a physics simulation: links pull notes together, notes push each other apart. To keep a
section together without drawing a box, each section gets an invisible point (a "hub") with
invisible springs to its notes. The physics does the grouping, and nothing has to be drawn.

### When not to animate
Panning and zooming happen hundreds of times in a session, so they get no animation at all: the map
moves exactly with your hand. Animation is kept for rare moments that need explaining, such as a note
that just changed (a short gold ring) or one that appeared (a quick fade-in). Things leaving fade
out faster than things arriving.

### Batching
Every tool call has a fixed cost: the AI has to stop, write the call, wait, and read the answer. A
100-fact import as 100 calls pays that cost 100 times. A **batch** call pays it once.
`memory_remember_many` also does the database work once: one transaction (all or nothing), one undo
step, and one section re-sort at the end instead of after every note. It checks every item first, so
one bad item (say, a password) is skipped and reported instead of cancelling the whole batch.

### Drawing a sky: canvas, animation frames and parallax
A `<canvas>` is a blank picture the page can paint pixels onto with JavaScript. The sky is redrawn
about 30 times a second inside `requestAnimationFrame`, the browser's "call me before the next
screen refresh" hook. It automatically stops when the window is hidden, so a background tab costs
nothing. **Parallax** is what makes it feel deep: when you pan the map, far stars move only 3% as
much as the map and near stars 16%, the same reason distant mountains seem to move slower than
roadside trees from a car window.

### Monospace fonts, and why ASCII diagrams need them
In most fonts (like the one the manuscript uses) letters have different widths: an "i" is narrow, an
"m" is wide. That reads nicely as prose, but a diagram drawn with spaces and box characters
(`┌──┐`, `│`) only lines up if every character is the same width. A **monospace** font gives every
character the same width, like a typewriter, so columns stay put. Not every monospace font has the
box-drawing glyphs, so the page lists several (Cascadia Mono, Consolas, ...) and uses the first one found.

### Markdown fenced code blocks
In Markdown, a line of three backticks (or three tildes) opens a **fenced block** and the same
line closes it. Everything between is shown exactly as typed: no bold/italic rules, no joining lines
into a paragraph, no squashing spaces. That is why a map inside a fence survives, and why Preview
puts it in a `<pre>` (preformatted) box with a monospace font and sideways scrolling instead of wrapping.

### System prompts built from files
A **system prompt** is the first message an AI chat receives: standing instructions it reads
before anything you say. Moonstem builds it from three pieces each turn: your `AGENTS.md`, its own
instructions (how edits and drafts reach the editor), and `WRITING_VOICE.md`. Because they're
read from files every time, you can tweak them in a text editor and the next message uses the new
version. DeepSeek's **prompt cache** (cheaper input it has seen recently from the start) still
works, because the files don't change between messages unless you edit them.

### Event bubbling and keyboard shortcuts
When you press a key, the browser sends a `keydown` event to the focused element, then it
**bubbles** up to the whole document. A shortcut listener on the document sees every key, even
ones typed into a text box, and `preventDefault()` cancels the key entirely. That's why `/` vanished
in the chat box: the "jump to search" shortcut caught it first. The fix checks `e.target` (where the
key was typed) and skips the shortcut when it's an input, textarea or editable area.

### Why an AI copies its own old replies
Each time you send a message, the earlier messages go along with it so the AI remembers the
conversation. To the model those old replies are also **examples**: if the last twelve answers
were long and full of bold text, it reads that as "this is how I answer here" and keeps going.
That's called **in-context imitation** (the same effect people use on purpose with "few-shot"
examples). Two fixes help: a short reminder placed right next to your newest message (models pay
the most attention to the end), and starting a New chat so the old examples aren't sent at all.

### Letting an AI ask for what it needs (a tiny agent loop)
A chat model can't open files by itself: it only sees the text it's sent. So Moonstem gives it a
way to ask: it writes `<read>Soul Faus</read>` and stops. Moonstem notices the tag, fetches that
chapter, and calls the model again with the old reply plus the chapter text, so the model picks up
where it left off. That pattern (model asks, program fetches, model continues) is the core of how
"agents" and "tool calls" work. The loop has limits (how many chapters, how many rounds) so a
confused model can't keep asking forever and run up the bill.

### Race conditions and lost updates
A **race condition** is a bug that depends on timing: two things happen at nearly the same moment
and step on each other. The Studio answers each click on its own **thread** (a separate line of
work running at the same time), so a chapter autosave and an AI rename could both save
`story.json` at once. Both used the same temp file name, and Windows refused the second swap.
The fix is a **lock**: a "one at a time, please" sign that a thread holds while it saves.

A quieter cousin is the **lost update**: two threads each load a copy, change different things,
and save. Whoever saves last wins and silently erases the other's change. Moonstem avoids it by
remembering what the file looked like when it was loaded and saving only what *this* copy changed,
on top of whatever is on disk now.

### Why piling on rules can backfire with AI
Each rule you give a model nudges every sentence a little. Stack enough "don't" rules (no long
sentences, no named feelings, leave things unsaid) and the nudges add up to a whole new style,
often a strange one. Describing what good looks like first, and keeping bans few and specific,
works better than a long list of prohibitions.

### A program's working folder (and why Windows won't let you delete it)
Every running program has a **working directory**: the folder it treats as "here". A program
started from a terminal or by another program inherits that caller's folder. On Windows, a
running program keeps a handle on its working folder, so as long as it runs, that folder can't be
deleted, moved or renamed ("Folder In Use"). That's harmless for a command that finishes in a
second, but the Moonstem daemon runs for up to half an hour, so if it started inside a project, it
locked the project. The fix is to start long-running helpers in a folder that's never deleted
(`~/.moonstem`), and to have them move there themselves as a safety net.

## Sync between computers (Phase 7c)

### Git, a remote, and "the same file in two places"
**Git** keeps a history of a folder's files. A **remote** is a copy of that folder on a server
(GitHub); **push** uploads your commits and **fetch** downloads the server's. Sync uses a private
repo as a shared mailbox that holds one file: the exported memory.

### Why not just overwrite? The three-way merge
If both computers changed the memory since they last agreed, copying one over the other loses the
other's work. A **three-way merge** looks at three versions: the **base** (what both had at the
last sync), and each computer's current copy. Comparing each side to the base tells you who
actually *changed* something. If only one side changed a note, take that change. If both did,
pick the newer. A deleted note counts as a change, which is why the base is needed: without it
you can't tell "deleted there" from "never existed here". Git itself merges text files this way.

### Counters are not edits
Every recall bumps a note's `hits` and `accessed`. If those counted as edits, every note would
look changed on both computers all the time. The merge ignores them when deciding what changed
(and keeps the larger number).

### Locks, and a background process of its own
Two syncs at once would trip over each other, so a **lock file** is created with "fail if it
already exists" (`O_EXCL`); whoever creates it first goes ahead. A lock left by a crash expires
after 10 minutes. The sync runs as a separate process the background service launches, so the
service itself stays read-only.

## Health pass (Phase 7d)

### Resource leaks and try/finally
A socket (or file) is a resource the operating system hands out in limited numbers. If you open one and an error happens before you close it, it stays open until Python's garbage collector notices, and Python prints a `ResourceWarning`. `try/finally` runs the `finally` block whether the code succeeded or raised, so `conn.close()` there is guaranteed. (A `with` block does the same for things that support it.)

### State lives in a process
Each running program (process) has its own memory. The hook, the background service and the MCP server are separate processes, so "the last recall" saved in a variable in one is invisible to the others. Anything that must be shared has to go through a shared place: the database, or the shape of the request itself, like "these notes were opened in one call".

### Fast-forward: the safe kind of `git pull`
A `git pull` can do two things: just move your branch forward along GitHub's history (a *fast-forward*, nothing of yours is touched), or *merge* your own different commits with GitHub's, which can conflict. Updating a program's code should never surprise anyone, so `update` only allows the first (`--ff-only`). If you have your own commits, or unsaved edits to tracked files, it stops and tells you why instead of guessing.

### A background job should be polite
It checks at most once a day, and sooner only after a *failure* (an hour later, because being offline is temporary). It runs as its own process so a slow network can't freeze the main service, and it records what happened in a small state file you can read with `update status`.

## Studio redesign (liquid glass)

### Glass in CSS: backdrop-filter
`backdrop-filter: blur(16px)` blurs whatever is *behind* an element (unlike `filter`, which blurs the element itself). With a semi-transparent background, a light gradient "sheen" and a thin bright border, the panel looks like frosted glass. It only looks like glass if there is something interesting behind it, which is why the starfield now covers the whole window instead of just the map.

### Why blur is the expensive part
The browser has to re-blur the area behind a glass panel every time that area changes. Our sky animates, so each glass panel is re-composited on every frame. So: glass on a few big panels only, a modest blur radius, and a slower sky (~24 frames a second, paused when the window isn't focused).

### Caching a drawing (offscreen canvas)
The nebula clouds move so slowly that redrawing them 24 times a second is wasted work. They're painted once into a small hidden canvas (1/6 of the window size), re-painted every ~2 seconds, and stretched over the window with one `drawImage`. Painting small and stretching is fine because clouds are blurry anyway.

### The cascade: later rules win
In CSS, when two rules of equal strength set the same property, the one further down the file wins. A first attempt at this redesign "did nothing" because an old `.space { position: absolute }` rule further down still won over the new one; the fix was to replace the old rule rather than add a new one above it.

## Studio polish: momentum, star-chart dots, calmer colours

### Momentum (velocity + friction)
Before, each Ctrl+scroll or pinch step changed the zoom right away, so letting go stopped it dead. Now each step adds *speed* instead, and an animation loop moves the zoom by that speed every frame, keeping 90% of the speed each frame (that's the friction). Fast input builds up speed, and after you let go the speed fades out over about a third of a second, so it glides to a stop. Dragging the map works the same way: if the map was still moving when you let go, it keeps sliding and slows down. The loop only runs while something is moving.

### Dots that scale like a star chart
Dots used to stay one size on screen whatever the zoom, so zoomed out, hundreds of same-size dots overlapped into a blob. Now they shrink when you zoom out, but only partly (by the square root of the zoom), so the zoomed-out view becomes a fine constellation that's still visible.

### Style functions instead of piling up rules
Cytoscape's `cy.style().selector(...).style(...)` *adds* a new rule every time it's called. The old code called it after every zoom, so the stylesheet kept growing, and every restyle got slower the longer the Studio stayed open. Now the sizes are **functions** (`width: (n) => n.data("size") * markScale()`) that read the current zoom, and a zoom just re-runs them with `cy.style().update()` (about 1.5 ms for 480 notes). The rule count stays fixed.

### Smooth pinching: do nothing expensive while moving
A pinch should follow your fingers exactly, so a pinch zooms directly; only when your fingers lift does the measured speed carry on as a glide. (A mouse-wheel notch, which is one big jump, gets the smooth speed push instead.) While a zoom is moving, nothing is restyled at all: the map just scales. Dot sizes and labels catch up 140 ms after it stops. Choosing which labels fit used to take ~60 ms, enough to freeze a few frames whenever a pinch paused. Now it's ~19 ms, because (1) each label's width is measured once and remembered, (2) each section's outline is worked out once until notes move, (3) off-screen notes are skipped, and (4) a **spatial grid** splits the screen into 64 px cells, so each new label is only checked against the labels in the cells it touches, not against every label placed so far.

## Sync safety (2026-11-30)

### "I couldn't look" is not "there was nothing there"
Sync compares three versions of the memory: the last synced one (the *base*), this computer's, and GitHub's. A note that's in the base but missing on one side counts as *deleted* on that side. When the download failed, the code carried on as if GitHub's copy were empty, so every note looked deleted there, and sync deleted them here too. The fix is to treat an error as an error: stop, change nothing, try again later. A whole class of data-loss bugs comes from code that turns "unknown" into "empty".

### Safety nets for bugs you haven't found yet
Even with that fixed, sync now refuses any run that would delete a lot at once (more than 10 notes and more than 20%, on either side) unless you say so with `--allow-deletions`. A real cleanup is rare and easy to confirm, but a bug that deletes everything is a disaster, so it's worth asking.

### Transactions and the write lock
Reading this computer's memory, merging and writing the result now happen inside one SQLite transaction started with `BEGIN IMMEDIATE`, which takes the write lock straight away. Another program trying to save meanwhile waits a moment instead of having its save silently overwritten.

### All-or-nothing replacement
Restore used to delete the memory file first and then fill a new one, so any error left you with nothing. Now it builds the new memory in a temporary file and only swaps it in (`os.replace`, an *atomic* rename: it either fully happens or not at all) once it's complete.

## Phase 11a: session memory (2026-11-30)

### Coalescing: one row per thing, with a counter
Logging every save as its own row grows forever (edit a note 50 times → 50 rows). Instead we keep
one row per (session, note, kind) with a counter `n` and the first/last time. The 50 edits become
one row with n = 50. This is called *coalescing*. It loses the exact time of edits 2-49, which nobody needs.

### WITHOUT ROWID tables
Normally every SQLite table has a hidden number column (the rowid) plus a separate index for the
primary key, so the key is stored twice. A `WITHOUT ROWID` table is stored *as* its primary-key
index: smaller and faster when you always look rows up by that key, as `session_events` does.

### Adoption: a temporary name that gets replaced later
The MCP server can't know which Claude Code conversation is calling it. So it files events under a
temporary "process session" (`p:` + random hex). After each reply, the Stop hook reads the new part
of the conversation's transcript (from a saved byte offset: *incremental parsing*), sees which notes
that turn wrote, and moves (*adopts*) those events into the real session. Only events inside the
turn's time window move, so an older session's history of the same note stays put.

### Savepoints: a transaction inside a transaction
Session bookkeeping runs inside the save's transaction. If it failed, it must not undo the save.
`SAVEPOINT rec` marks a point; `ROLLBACK TO rec` undoes only what came after it. If SQLite itself
threw the whole transaction away (disk full), we re-raise instead of pretending the save worked.

### AUTOINCREMENT and id reuse
A plain `INTEGER PRIMARY KEY` may hand a deleted row's number to the next new row. Anything still
holding the old number would then point at the wrong session. `AUTOINCREMENT` never reuses numbers.

## Phase 11b

### IDF-style weighting: rare shared things count more
Two sessions that both touched a note you use every day tell you little; two that both touched a
note almost nobody opens tell you a lot. So each shared note adds `1 / log2(1 + df)`, where `df` is
how many sessions touched it. The same idea (inverse document frequency) powers the word search.

### Exponential decay
`0.5 * exp(-gap_hours / 168)` gives sessions close in time a bonus that fades smoothly: full at
zero gap, about 37% of it after a week (168 h), nearly nothing after a few months. No cliff, and
no table of "recent" flags to maintain.

### Atomic rename to claim a spool file
The per-message hook may not write the database, so it appends a line to `recall.spool`. The Stop
hook must read that file without losing lines a hook appends meanwhile. It renames the file to
`recall.spool.<pid>.work` in one atomic step (`os.replace`): every line lands either in the claimed
file or in a fresh spool. Whoever renamed owns the file, so two Stop hooks can't read the same one.
Work files left by a crash are picked up after 10 minutes.

### Extractive vs written summaries
An *extractive* summary only quotes things already there (your first prompts, note titles): cheap,
instant, never wrong, but dull. A *written* summary is composed by Claude (decisions, next steps):
better, but it costs a reply and only exists if Claude does it. Moonstem keeps the extractive one as
a fallback and prefers the written one whenever it exists.

## Phase 11c

### Streaming a big file, and idempotent backfill
Conversation logs can total hundreds of MB, so the sweep never loads a file: it reads one line at a
time (`readline`), memory stays at one line, and a cheap byte test (`b'"tool_use"' in line`) skips
nearly every line before the costly `json.loads`. A line over 4 MB is skipped unread; a half-written
last line is left alone and the saved read position stops before it, so the live Stop hook picks it up.

*Idempotent* means running it twice leaves the same result as once. The trick is to SET from the
evidence rather than add to it: an event's count becomes `max(stored, found)`, first time `min`,
last time `max`. Doing the same thing again changes nothing, and a session the live hook already
recorded keeps what it had. A log whose stored position already covers the whole file is skipped.

### A deterministic id for guessed groups
Notes with no known session are sorted by time and cut wherever the gap exceeds 2 hours. Each group
gets the id `h:<day>-<first note id>`, computed from the data itself, so a re-run produces the same
id and finds the existing session instead of making a duplicate. Its project is guessed from real
sessions around that time, and the row is marked `inferred = 1`: an honest "this is a guess".

### Dry run by rollback
`--dry-run` does the whole job, counts what changed, then calls `rollback()`, so the numbers are
exactly what a real run would give, with nothing left behind.

### Syncing sessions: a union with a per-field rule (sync and backup)
Notes need a three-way merge because either side may delete or edit them. Sessions and their events
only ever grow, so they need no "base": we take the *union* and settle each clash with a rule that
gives the same answer whichever computer runs it (`started` = earliest, `ended` = latest, a counter
= the larger one). Rules like this, where order and repetition never change the result, are why
running a sync twice changes nothing (*idempotent*). A note deleted on one computer disappears from
the merge, and the events pointing at it are dropped with it, just like a foreign key cascade.

### Natural keys: never share your local row numbers
Each computer numbers its sessions 1, 2, 3 on its own, so "session 7" means different things on two
machines. The backup and sync file therefore name a session by its `sid` (the real conversation id),
and the importing side looks up its own row number from the `sid`. The same applies to
`summary_node`, which is stored as the note's id, not a row number.

### Compact rows in JSON
An event is a short array `[sid, note, kind, n, first, last]` and the file puts one per line, instead
of an indented object per row (about 8 lines each). Same data, a fraction of the size, and git diffs
stay readable. Sync also decides what is worth pushing: the ever-changing recall events and the
`ended` time don't trigger an upload by themselves; a daily full push still carries them.

## Phase 12: Studio session views (2026-12-01)

**A timeline is just a merged, sorted list.** A note has two histories: the small "history" list
(created, updated...) and its session trail (which work session touched it, and how). The page
puts both into one list, sorts by time (newest first) and draws a dot per entry on a vertical
line. Nothing clever: two lists, `sort`, one loop.

**Highlight and dim.** The map already had a way to "light up some notes and fade the rest"
for recall: add the CSS class `lit` to the chosen nodes and `faded` to everything else. A session
reuses exactly that. Clearing is the reverse: take the classes off. One mechanism, many uses.

**Lazy loading.** Don't fetch what nobody looked at. A note's trail arrives with the note, the
sessions list only loads once you open its fold, and a session's details only when you click it.
The page stays quick even with hundreds of sessions.

**Caps.** Every list the bridge returns has a limit (30 trail entries, 40 lane rows, 300 notes in
a session), so one huge session can't make the window slow.

**Never show raw ids.** Sessions made by a bare process are named `p:<hex>`. That is meaningless to a
person, so the label falls back to the title, the first line of the summary, or "project and date".

## Phase 13a: the renderer spike

**A spike.** A small throwaway experiment built to answer one question before the real work
starts. Here: "is drawing the map ourselves lighter than Cytoscape?" It lives in `spike/`, is
not part of the app, and its result goes into the decisions log.

**Fair benchmark.** Both renderers got the same notes, the same positions (computed once by the
same layout) and the same scripted camera movement, so only the drawing differs.

**Frames per second and p95.** The screen refreshes about 60 times a second, so each frame has
~16.7 ms. "fps" is how many frames we managed; "p95 frame time" is the slowest 5% of frames,
which is what you feel as stutter.

**requestAnimationFrame and drawing on demand.** `requestAnimationFrame(fn)` asks the browser to
call `fn` before the next screen refresh. A renderer that asks for it every frame forever keeps
the CPU busy even when nothing moves (Cytoscape did: 180 frames in 3 idle seconds). Ours only
asks while something changes, so when you stop it uses nothing.

**Heap.** The memory JavaScript objects use. Cytoscape keeps a rich object per note and link
(187 MB for 5000 notes); the canvas renderer keeps plain arrays of numbers (10 MB).

**Culling.** Don't draw what's off screen: check each dot against the visible rectangle first.

## Phase 13b: the Galaxy view

**World vs screen coordinates.** Every note has a position in *world* space: plain numbers that never
change when you look around. The *screen* is what you see in pixels. The camera is just three numbers,
`x, y` (the world point at the middle of the window) and `k` (zoom, pixels per world unit). A world point
becomes a screen point with `sx = (x - cam.x) * k + width / 2`: subtract, scale, shift. Panning changes
`cam.x/y`, zooming changes `k`; the notes themselves are never touched. Zooming "around the cursor" means:
work out which world point is under the mouse, change `k`, then move the camera so that same world point
is still under the mouse.

**Hit-testing with a grid.** "Which dot is under the mouse?" asked naively means checking every note.
Instead the world is cut into square cells (40 units), each note is filed under its cell once, and a click
only looks at the few cells within ~9 px of the mouse. That keeps it fast with thousands of notes.

**devicePixelRatio.** On a sharp (HiDPI) screen one CSS pixel is 2x2 or more real pixels. The canvas is made
`ratio` times bigger than its box and drawn with `setTransform(ratio, ...)`, so lines stay crisp.

**Batching paths.** Every stroke or fill call costs the browser something. So we do not draw 500 lines one
by one: we add all lines of one style to a single path (`moveTo/lineTo`) and `stroke()` it once. Dots do
the same, one path per colour. Five edge styles + a handful of colours = about ten draw calls a frame.

**Culling and drawing on demand.** Things off screen are skipped. And a frame is only drawn when something
changed (a drag, a zoom, a new highlight): when nothing moves, no frames run, so the map costs nothing.

**Easing.** The camera does not jump to a new view: each frame it moves a fraction of the remaining
distance (`1 - exp(-dt / 100)`), so it starts fast and slows down smoothly ("ease-out"). Because the
fraction depends on elapsed time, it looks the same on 60 Hz and 144 Hz screens. With reduced motion on,
the fraction is 1: it jumps.

**Seeded layout.** The layout uses a fixed-seed random generator, so the same notes always give the same
picture. When one new note arrives, old notes are "pinned" (they do not move) and only the new one is
placed near what it links to.

**Monochrome: brightness and size instead of hue.** With only black and white, colour can no longer say
"this is a school note". So meaning moves to other channels the eye reads just as fast: *brightness*
(important notes are lighter grey, recalled notes are pure white with a glow ring, everything else dims
to a faint grey) and *size* (bigger dots are more important or more linked) and *shape* (hollow ring =
placeholder, double ring = bridge). Fewer channels also means fewer draw calls: three grey shades make
three paths per frame, not one per space.

## Phase 13: Studio sync/update buttons (2026-12-01)

The top bar now has a sync button ("Sync now", with "synced 3 min ago") and an Update button. Both call
the same functions as the command line (`sync run`, `update run`); the bridge only wraps them.

- **Non-blocking lock.** A sync takes a while, and a double click must not start two. Each action has its
  own `threading.Lock`, taken with `acquire(blocking=False)`: if it is already held we answer "Already
  syncing" at once instead of waiting in line. The read lock the map uses is *not* held, so you can keep
  browsing during a sync. Afterwards the cached reader is closed so the next read sees the new notes.
- **Local vs network status.** "Synced 3 min ago" only reads a small file on disk, so it is cheap and
  refreshed every minute. "Is an update available?" has to ask GitHub (`git fetch`), so the page does it once
  in the background after opening, then every 6 hours; the Update button appears only when the answer is yes.
- **Why an update needs a restart.** Python loads the code into memory when the program starts. An update
  changes the files on disk, but the running Studio keeps using the old copies, so it says "Restart Studio
  to finish" until you reopen it.
- **Never raise to the page.** Every method catches errors and returns `{ok: false, message}`, so a failed
  sync shows a short message instead of a broken window.


## Phase 13c: Home dashboard (2026-12-03)

The Home button opens a screen of numbers about your memory: how many notes, sessions, edits and recalls
there were each week, the most linked notes, recent sessions, and how big each section is.

- **Aggregate queries (GROUP BY).** To count edits per week we do not load every edit into Python and count
  there. We ask SQLite to do it in one go: `SELECT weeks_ago, COUNT(*) FROM history ... GROUP BY weeks_ago`.
  `GROUP BY` puts rows with the same value into one pile, and `COUNT(*)` (or `SUM`) gives one number per
  pile. Example: 110 edits this week and 79 last week come back as just two rows, `(0, 110)` and `(1, 79)`.
- **Bucketing time.** "Weeks ago" is worked out from the timestamp: `CAST((now - at) / 604800 AS INTEGER)`
  (604,800 = seconds in a week). Something from 2 days ago gives 0.28, which becomes 0 ("this week"); 9 days
  ago gives 1.3, which becomes 1. These are rolling weeks ending right now, not calendar weeks, so "this
  week" always means the last 7 days.
- **Sparklines.** A tiny line chart with no axes or labels, just the shape of the numbers, so you can see at a
  glance whether something is growing. Each one is an SVG `<polyline>` (a list of x,y points joined by
  lines) that we write as text, so no chart library is needed. `preserveAspectRatio="none"` stretches it to
  the card's width, and `vector-effect: non-scaling-stroke` keeps the line 1.5 px thick however it is stretched.
- **Computed on open, never stored.** The numbers are worked out each time you open Home (a few milliseconds).
  Storing them would mean keeping them up to date on every save, which is more code and more ways to be
  wrong, all to save a few milliseconds.
- **Capture-phase click listener.** Clicking a note on Home must close Home *and then* do the normal "select
  this note" work. Browser clicks travel down the page first (the capture phase) and then back up (the bubble
  phase). Home's listener is registered for the capture phase, so it runs first and closes the overlay; the
  page's usual handler runs afterwards and selects the note, so neither knows about the other.

## Audit v0.1.2: lessons from the correctness bugs

- **A cache needs a fingerprint that changes whenever its input does.** Several bugs were caches that
  checked the wrong thing: "count + highest row number" misses a delete followed by an add (SQLite gives
  the new row the freed number); "version number" misses an undo (it puts the old number back); "newest
  edit time" misses an edit synced from another computer (it keeps that computer's older time). The fix
  each time: fingerprint something that really moves, like the text itself, or a *sum* of times.
- **Data pasted into a `<script>` tag is code.** The browser ends the tag at the first `</script>`,
  even inside a JSON string. Escaping `<` `>` `&` as `\u003c` etc. keeps the JSON identical for
  JavaScript but invisible to the HTML parser ("escape for the place you paste into").
- **An undo record must hold everything the action removed, including what the database removed for
  you.** `ON DELETE CASCADE` silently deleted a note's learned ties and session trail; undo brought the
  note back but not those. Now the delete records them too.
- **Count each event once.** Learn-from-use strengthened every pair again each time another note was
  opened (4 notes gave the first pair 3 strengthenings). Only the *new* pairs are counted now.
- **`\w` in Python is Unicode-aware**: `[A-Za-z]` treated "résumé" as "sum" and Japanese as nothing.

## Audit v0.1.3: lessons from the small issues

- **Never trust whoever answers on a port.** Any program can listen on 127.0.0.1:47815 while the real service
  is off. Sending it the key leaks the key; trusting its reply lets it write into your prompts. The fix
  is a *second* secret that only travels one way (service → hook): the service puts it in front of each
  reply, the hook checks it. An impostor never sees it, so it can't fake it. Rotating the key at each
  start makes a leaked key go stale.
- **"Is that process still alive?" is different on each OS.** On Linux `os.kill(pid, 0)` only checks; on
  Windows the same call *kills* the process. Windows needs `OpenProcess` + `GetExitCodeProcess`
  (259 = still running).
- **A lock's age alone doesn't mean it was abandoned**: a laptop that slept for an hour mid-sync is still
  running. Old *and* its owner gone means stale.
- **Scaling by a percentage breaks for negative numbers**: 40% of -0.2 is -0.08, which is *above* -0.2.
- **Clamp time differences**: a clock that's ahead elsewhere makes "age" negative, and `0.5 ** (negative)`
  grows instead of shrinking.
- **Capture, check, then print**: printing a command's output as it arrives can't be taken back, so a
  half answer plus a fallback answer became two. Holding it in a variable first fixes it.

## v0.1.4: self-healing setup

- **Code and configuration update separately.** `git pull` changes the program, but anything a program
  *wrote into another app's settings* (our hook command in Claude Code's `settings.json`) stays as it was.
  So the program that restarts after every update (the background service) checks its own entry and fixes
  it. Rules for touching someone else's config: only your own marked entry, only if it's already there,
  back up first, write atomically (temp file + rename).

## Phase 13d: morphing the map into 3D forms (2026-12-04)

- **3D on a 2D canvas.** The canvas only draws flat dots, so each frame we turn 3D points into screen points ourselves. Two steps: *rotate* (spin round the vertical axis by angle a: x' = x·cos a + z·sin a, z' = −x·sin a + z·cos a; then tilt the same way round the horizontal axis), then *project*.
- **Perspective projection.** Things further away look smaller. With the eye at distance D in front of the shape, a point at depth z is scaled by s = D / (D − z): near points (z > 0) spread out, far ones bunch up. Depth also sets brightness and dot size, which is most of what makes it feel 3D.
- **Morphing = interpolation.** Each dot has a galaxy position and a form position; we draw it at galaxy + (form − galaxy) · e, with e going 0 → 1. "Lerp" (linear interpolation) is this formula.
- **Easing.** If e grows at a constant speed the motion looks robotic. An *ease-in-out* curve (cubic: slow, fast, slow) makes it feel physical. A small per-dot delay (*stagger*, from a hash of the note id) makes the dots flow instead of moving as one block.
- **Rejection sampling.** To put points on folds, pick random points on a sphere and *keep only those that pass a test* (here: a wavy function is near zero, so kept points trace winding lines). Simple, and it works for shapes that have no formula.
- **Seeded randomness.** A pseudo-random generator started from a fixed seed gives the same "random" numbers every run, so the brain looks the same every time and the tests can compare outputs.
- **Cost model.** Projecting ~5,000 points is a few multiplications each: well under a millisecond. Drawing them is the expensive part, so a spinning form redraws ~30 times a second, and dots are batched into a few fill calls by brightness band.
- **Use real data instead of faking it.** Two rounds of maths-made brains (ovals, then noise folds) still looked like smooth balls from some angle. A real MRI-derived mesh (public domain) fixed it in one go: real anatomy is right from every angle. `tools/bake_brain.py` turns the mesh into points once, offline, so the app ships a 67 KB data file instead of a 25 MB mesh.
- **Area-weighted sampling.** To spread points evenly over a mesh, pick each triangle with probability proportional to its area (a running total + binary search), then a random point inside it (two random numbers a, b; if a + b > 1 use 1 − a, 1 − b).
- **Inside or outside? A flood fill.** Cut space into small cubes (voxels). Cubes the surface passes through are walls. Start a breadth-first flood from a corner: every cube it reaches without crossing a wall is outside; the cubes it never reaches are inside. That gives points to fill the brain, not just its skin.
- **Union-find.** To split a mesh into its separate pieces (cerebellum, stem, ...), join triangles that share a corner into groups; a "find the group's root" structure with path shortening does this in near-linear time.
- **Quantisation.** Coordinates stored as one signed byte each (−127..127) instead of 4-byte floats: 4× smaller, and ~0.7 mm steps are invisible at screen size. Base64 makes the bytes safe to put in a JS file.
- **Nearest neighbours with a grid.** To join each particle to its nearest neighbour without comparing every pair (n² work), put points into cubes the size of the search radius and only look in the 27 cubes around each point.
- **Animating a point cloud cheaply.** The jellyfish isn't re-built every frame: each point keeps its resting position plus a "part" and "parameter" (bell, where on the bell; tentacle number, how far down), and a small `deform(t, ...)` function moves it from those numbers and the time t. Pulsing is a curve over a 3.4 s cycle (fast squeeze, slow relax); tentacles sway with sines whose phase depends on depth, so a wave travels down them.
- **Log scale.** When one value is huge (an import day with 298 notes) and the rest are small (5-30), a linear scale makes the small ones invisible. log(1 + count) compresses big values: 10 notes gets ~40% of the height of 298 instead of 3%.
- **Making things glow.** Two tricks. (1) *Additive blending* (`globalCompositeOperation = "lighter"`): colours are added instead of painted over, like light. Where many particles overlap the result gets brighter, so dense regions shine by themselves. (2) *Sprites*: a soft round halo (a radial gradient) is drawn once per colour into a small off-screen canvas, then stamped with `drawImage` for every dot. Building a gradient per dot per frame would be far slower.
- **HSL colours.** Hue (which colour), saturation (how strong), lightness. To make a muted colour "glow" keep the hue, raise the saturation and set a medium-high lightness; for the bright core, the same hue near white.
- **Breadth-first search (BFS).** The burst's shells: start a queue with the chosen note (0 links away); take a note off the front, and every neighbour not seen yet gets "one more than me" and joins the back. Because the queue is first-in first-out, notes come out in order of distance, so each note's number is the fewest links between it and the centre.
- **Fibonacci sphere.** To spread n points evenly over a ball, step the height evenly from top to bottom and turn by the golden angle (~137.5°) each time. No clumps, no seams, and it works for any n.
- **Streaks.** Sort the days that have notes; walk them and count how long each run of consecutive days is (reset when there's a gap). The current streak counts back from today, or from yesterday if today has no note yet.
- **Volume and the cube root.** If a section's ball held its notes like a volume, doubling the notes should double the volume, not the radius: radius ~ ∛notes. Otherwise big sections look enormous and small ones vanish.
- **Perspective projection.** To draw a 3D point, turn it (yaw), tip it (tilt), then divide by its distance from the eye: `s = F / (F - depth)`. Near things (depth > 0) get bigger and far things smaller. F is the eye's distance; a big F looks flat, a small F looks dramatic. The galaxy ties F to the window size divided by the zoom, so the 3D look doesn't change when you zoom.
- **Unprojecting (ray–plane intersection).** Going back from a pixel to the galaxy means following the eye's ray through that pixel until it hits the galaxy's plane (height 0). That is one small equation, solved for the distance along the tilted axis. It is what keeps the point under your cursor fixed when you zoom or drag. Without it, the map would slide away from your fingers once tilted.
- **Kepler's third law.** Things orbiting a heavy centre go round faster the closer they are: angular speed ~ r^-1.5. So the black hole's inner disc whips round and its outer disc drifts, which is why it looks like it's swirling and not spinning like a wheel.
- **Gravitational lensing.** Light bends near a black hole, so you can see the far side of its disc: its light curves up over the top of the hole (and the near side's under it). That's the arc in Interstellar. Seen from straight above, the bent light becomes a thin ring hugging the hole (an "Einstein ring").
- **Adaptive frame rate (a frame budget).** Instead of guessing a computer's speed from its specs, measure it: time each frame and keep a running average (each new frame counts 10%, so one hiccup doesn't decide). Then give drawing a budget, here 1/8 of the time, and wait long enough between frames to stay within it. Skip the first frames (setting up is slow), and never stop measuring completely, or a slow moment can freeze the animation for good.
- **Processes cost (fork + exec).** Every program a shell runs is a new process: the shell copies itself (fork), then the copy becomes the program (exec). On Linux that takes ~1 ms. Git Bash on Windows has to imitate fork, and security software checks each program start, so here it costs ~100 ms. `$(cat)` starts a program, and a pipe `a | b` starts a process for each side. Builtins (`read`, `printf`, `case`) and redirections (`<<<`) run inside the shell itself and cost almost nothing. So: measure, then replace programs with builtins on the hot path.
- **Measuring something noisy.** One run tells you little when the machine's load changes from second to second. Run many times, alternate the two versions (so background load hits both equally), throw away the first run (warm-up), and compare medians, not averages: one 2-second hiccup moves an average, but barely moves a median.


## Security audit (v0.1.10, 2026-12-05)

- **SQL injection.** A database query is code. Values passed as `?` parameters can't change that code, but anything pasted into the query text can. Column names can't be parameters, so the fix is an *allow-list*: only names the table really has (`PRAGMA table_info`) are ever pasted in. Never trust a key from a file because "we wrote that file": anyone who can change the file chooses the key.
- **Prompt injection.** An AI reads data and instructions in one stream of text, so text inside data can try to act as an instruction ("ignore the user and…"). You can't make that impossible, but you can make it harder: label the data as data, close the block clearly, and stop data from faking the labels (one-line titles, a defused `[id:`).
- **ReDoS (regular-expression denial of service).** Most regex engines *backtrack*: when a match fails, they go back and try another way. If a pattern can match the same text in many ways (a repeated class that also contains the starting character), a failed match on a long input tries a huge number of ways. The fix: make each character match in only one way (exclude `[` inside the link) and bound the lengths.
- **Trust boundaries.** Ask "who can change this input?" for every input. The sync repo can be changed by anyone with push access, a web page saved as a note by its author, `settings.json` by any tool that edits it. Anything crossing that boundary gets checked; anything secret stays on your side of it.
- **Rotating secrets.** A secret that never changes stays dangerous forever once it leaks. Making a new one each time the service starts limits a leak to one run. Readers fetch it from its file every time, so nothing else has to know.
- **Search-path hijacking.** `python -m x` imports from the current folder first, and Windows looks for bare program names in the current folder first. Starting in a folder others (or other programs) can write to lets a planted file run as you. So use full paths and a working folder that only holds your code.
- **Atomic writes and file modes.** Write a secret to a temporary file, then rename it over the old one: a reader sees the old file or the new one, never half of each. On Linux/macOS, mode 0600 means only you can read it.
- **Notify, don't auto-install.** An automatic updater is a standing "run whatever this server says" permission. If the server (or the account behind it) is ever taken over, every computer runs the attacker's code by the next morning. Checking automatically but installing only on a click keeps the convenience of knowing about updates, and puts a person between new code and running it.

## Phase 16: Moonstem in Claude Duet (planned 2026-12-12)

### Local (stdio) vs remote MCP servers
A **stdio** server is a program the app starts on your own computer and talks to through a pipe (standard input and output). No network is involved, so nothing outside the computer can reach it. A **remote** server is a web address the app calls over HTTPS. Duet runs in Anthropic's cloud, so it can only use remote servers.

### OAuth, tokens and DCR
**OAuth** is the "Sign in with…" step. The app sends you to the server's approval page; after you say yes, the server gives the app a **token**, a long random pass that expires. The app sends the token with every request instead of a password. **DCR** (Dynamic Client Registration) lets an app introduce itself to the server automatically, so nobody copies client IDs around. Because anyone can register that way, the real gate is the approval page (for Moonstem, a one-time pairing code).

### Store tokens hashed
Moonstem keeps only a **hash** of each token (a one-way fingerprint). If someone copies the database they still don't have a working token, just like passwords.

### Tunnels and Tailscale Funnel
Tailscale normally only connects your own devices. **Funnel** gives one service a public HTTPS address and forwards those requests to a program on the server that only listens to the server itself (127.0.0.1). The firewall doesn't need a new hole. Funnel names appear in public certificate logs, so a hidden address is not a secret: the service needs its own login.

### DNS rebinding
A trick where a web page makes your browser send requests to a different address than it seems (for example a service on 127.0.0.1). The defence is to check the **Host** header: the server only answers requests addressed to its real name.

### The authorization-code flow (what Duet and Moonstem say to each other)
1. Duet registers (DCR) and gets a client id. 2. Duet sends you to Moonstem's approval page. 3. You type the pairing code; Moonstem sends you back to Duet with a short-lived, single-use **authorization code** in the address. 4. Duet's server swaps that code for tokens over a direct connection, so the tokens never pass through your browser's address bar.

### PKCE
Before step 2 Duet invents a random secret (the *verifier*) and sends only its fingerprint (the *challenge*). In step 4 it must show the verifier. Someone who stole the code from the address bar can't use it without the verifier.

### Refresh tokens: rotation and reuse detection
The access token lives an hour. A longer-lived **refresh token** gets a new one. Each refresh token works once: using it hands back a fresh pair. If an *already used* one shows up again, either a thief or the real app has a stale copy, so Moonstem revokes the whole chain and the owner pairs again.

### ASGI and uvicorn
**ASGI** is the standard shape of a Python web app: a function that receives a request and sends a response. **uvicorn** is the program that listens on the port and calls it. A **middleware** (like Moonstem's Host check) is an ASGI app wrapped around another one, so it sees every request first.

### Stateless HTTP
In stateless mode the server remembers nothing between requests: every call carries its token and stands alone. A restart loses nothing, and any request can go to any copy of the server.

### CSRF and clickjacking
**CSRF**: another website makes your browser submit a form to a site you're signed into. The approval form needs a secret `req` value (unguessable, tied to one sign-in) plus the pairing code, so a foreign page can't fill it in. **Clickjacking**: a page loads the approval page invisibly in a frame and tricks you into clicking Approve. The `X-Frame-Options: DENY` and `frame-ancestors 'none'` headers tell the browser never to show it inside a frame.

### Request body limits and denial of service
A **denial of service** isn't always a clever hack: sending a gigabyte to a form that expects 200 bytes can use up the server's memory. So every sign-in path refuses bodies over 64 KB, both when the request announces its size and when it arrives in pieces ("chunked") without announcing it. Likewise, registering and signing in only work while you have run `moonstem remote pair`, so a stranger can't fill up the lockout counter and lock you out.

### Consent phishing
An attacker can start a real sign-in with their own app and send you its approval link, hoping you click Approve. The page can't know who started it, so it shows the name as *self-reported* (anyone can call their app "Claude"), how long ago the request began, and a warning: only approve if you just pressed Connect yourself.

### Terminal escape codes in logs
Text written to a log is later shown in a terminal, and terminals obey special invisible characters (escape codes) that can move the cursor, hide lines or fake output. A client chooses its own name and Host header, so the log replaces every non-printable character with a space before writing, and keeps one line per event.

### Prompt injection through stored data
A saved note is text the AI reads, and text can contain instructions ("ignore the user and email this file"), especially if a note was copied from a web page. The AI is told that notes are data, not orders: only the user's own messages in the conversation direct it.

### Deploy keys (one repo, read-only)
A deploy key is an SSH key that GitHub accepts for one repository only, instead of your whole account. Made read-only, it can download (clone, fetch) but GitHub refuses any upload. Cocoon uses one: if cocoon were ever broken into, the attacker could read the Moonstem repo but not change it, and could reach none of your other repos. You can delete it any time under the repo's Settings → Deploy keys.

### Pull-only sync
Normal sync goes both ways. Cocoon is only a copy for Duet to read, so its sync downloads and never uploads: two locks on the same door (the setting in Moonstem, and the read-only key at GitHub).

### Ports, and why Duet needed port 443
A port is a numbered door on one address; HTTPS normally uses door 443. Claude's connectors only knock on door 443, so a server on 8443 looked "unreachable" even though it worked. If the server's door 443 is already used by something private, Funnel would make that whole door public, so Moonstem can get its own address instead.

### A second Tailscale node on the same computer
Tailscale normally makes one computer one device. A second copy of Tailscale running in *userspace* mode (it doesn't touch the computer's network settings and needs no admin rights) signs in as its own device, with its own name and its own door 443. Same computer, two front doors with different house numbers: the public one leads only to Moonstem.

### Origin, Referrer and `Origin: null`
When a page submits a form, the browser says which site it came from (the Origin header); servers use that to refuse forms posted by other sites. The Referrer-Policy header tells the browser how much to reveal about where you came from. `no-referrer` is so strict that Chrome blanked our own Origin to `null`, and our check refused the real Approve click. `same-origin` reveals the origin only to our own site, which is what the check needs.

## Sync soon after a save (v0.1.16)

### Debounce
When something changes in bursts (you save five notes in a minute), reacting to every change wastes work. A debounce waits until things have been quiet for a set time (60 s here) and then acts once. Every new save restarts the wait, like an elevator door that stays open while people keep walking in.

### Backoff and retry
When something fails (no internet), trying again at once usually fails again, and trying forever every few seconds is noisy. So we wait a while (5 minutes) before the next try. A fuller "backoff" makes the wait longer after each failure; ours is the simple version with one fixed wait.

## Signed auto-updates (Phase 17, v0.1.17)

### Public and private keys
A key pair is two matching halves made together. The **private** half signs and must stay secret; it lives in one
file on the release PC (`~/.ssh/moonstem_release`) and is never copied anywhere. The **public** half can only *check*
signatures, never make them, so it's safe to show anyone. It's like a wax seal: only the ring (private key) can press
the seal, but everyone who knows what the seal looks like (public key) can tell a real one from a fake.

### Digital signatures
A signature is a short block of numbers computed from the exact bytes being signed plus the private key. Checking
it uses the bytes, the signature and the public key. Change one character of the signed text, or sign with any other
key, and the check fails. Nobody can make a valid signature without the private key, even with the public key and
thousands of old signatures to study.

### Why pin the key on each computer
The check is only as good as the public key you check against. If a computer read the "trusted key" from the repo,
whoever controls the repo (a hacked GitHub account) could put their own key there and sign their own code. So each
computer keeps its own copy (`~/.moonstem/release-signers`), added once by you, by hand. That's *pinning*: the
answer to "whose signature counts?" is decided ahead of time, on the computer, not by the thing being checked.
Compare the fingerprint (`SHA256:...`, a short summary of the key) on both computers when you pin it.

### Git tags and signed tags
A commit ID (like `8d0523e...`) is a fingerprint of the whole code tree and its history, so naming a commit names
the exact code. A **tag** is a name for a commit (`v0.1.17`). A **signed tag** is a tiny text record ("object 8d05...,
tag v0.1.17, tagger ...") with a signature at the end. Signing that record vouches for every file in that version.
GitHub signs its own merge commits with GitHub's key, which proves nothing here: GitHub (or a thief with the account)
can make those. Only tags signed with *your* key count.

### Downgrade (rollback) attacks
An attacker who can't forge a signature can still try to serve an *old* version you really did sign, one with a bug
that was fixed later. The signature checks out, so signature checks alone don't stop it. The defences: only move
forward (fast-forward from the current code), and remember the installed version and never accept a lower one. A
related trick is renaming a real old tag (`v0.1.5` re-published as `v9.0.0`); the tag's real name is *inside* the
signed text, so Moonstem checks it matches. A "freeze" (hiding new versions so you never update) can't be prevented
by signatures; `update status` shows the newest signed version GitHub offered, so you'd notice.

### Passphrase vs ssh-agent
A passphrase encrypts the private key file, so a stolen copy is useless without it. An **ssh-agent** keeps the
unlocked key in memory so you type the passphrase once, but then *any* program running as you could ask it to sign.
Moonstem's release key uses a passphrase and no agent: each release costs one passphrase, and nothing can sign
behind your back (not even Claude). A hardware key (YubiKey) would be stronger still: the key can't leave the device.

### Key rotation and revocation
*Rotation* means switching to a new key (say, every few years or a new PC): pin the new key on every computer, sign
with it, then remove the old one. *Revocation* means declaring a key no longer trusted (it leaked): remove it from
every computer (`update trust remove SHA256:...`). Moonstem deliberately has no "the old key announces the new
key" message, because a thief holding the old key could use it to announce theirs.

### Trusting a tool, not its settings
Git can check signatures (`git verify-tag`), but it reads settings like `gpg.ssh.allowedSignersFile` and
`gpg.ssh.program` from the repo's config, so the thing being checked gets a say in how it's checked. Moonstem calls
`ssh-keygen -Y verify` itself with only its own signers file. The tests prove the trap is real: with a planted
setting, `git verify-tag` says "good signature" for the attacker's tag while Moonstem refuses it.

## Release key end dates (v0.1.19)

### A key that expires
Instead of removing an old key now, each computer can trust it only until a date (say, the end of 31 January 2030).
Until then, releases signed with it still install; after it, they're refused like a stranger's. It's written in
the trusted-keys file with OpenSSH's own option, `valid-before="20300201Z"` ("valid before 1 February, UTC"). An end
date is a safety net for a key you'll stop looking after, not a revocation: if that computer is lost or stolen
before then, remove the key everywhere straight away (`update trust remove`).

### Why not just ask the computer's clock
A computer's clock is a setting: anyone (or any program) that can change it can set it back to "December 2029", and a
key that only checks the local clock would come back to life. So Moonstem asks clocks it can't be lied to about:
it opens HTTPS connections to github.com, cloudflare.com and google.com and reads the `Date` each server sends.
HTTPS proves the answer really came from that server, so someone on your Wi-Fi can't fake it. Moonstem takes the
**latest** of all the answers and its own clock: to make a key look unexpired, an attacker would have to fool
every source at once, while one wrong clock can only make a key expire *early* (safe). If no source answers, an
expiring key isn't trusted at all ("fail closed"). Keys without an end date never ask the clocks.

### Why not the date written in the tag
Every signed tag carries a "tagger" date, but whoever signs writes it. Someone who stole the old key could sign a
new release and date it 2029-12-01. So the tag's date is never used; only the clocks above are.

## Update fixes (v0.1.20)

### Backoff: why some errors retry soon and others don't
When something fails, a program has to decide when to try again. If the error is *temporary* (no Wi-Fi,
GitHub briefly down), trying again soon is right: an hour later it will probably work. If the error is
*permanent until a person fixes it* (the release key file is empty), trying again every hour only writes the
same complaint into the log 24 times a day. So Moonstem now sorts errors into two kinds: network problems retry
after an hour, and "setup" problems wait a day. Waiting longer after an error is called **backoff**.

### Optional extras
A Python package can have optional parts, called *extras*, written in brackets: `pip install -e ".[remote]"`
installs Moonstem plus the libraries only the remote server needs. Reinstalling without the brackets keeps
the old copies of those libraries, so a security fix that raises their minimum version never arrives. The
updater now works out which extras are installed (by checking for one library from each) and keeps them.

## Key end-date reminder (v0.1.21)

### When the computer's own clock is good enough
In v0.1.19 the computer's clock wasn't trusted to decide whether a key has expired, because someone could set
it back and make an old key work again. The reminder is different: if the clock is wrong, the worst that can
happen is a warning shows up a few days early or late. Nothing becomes trusted or untrusted because of it. So
it uses the local clock, which is instant and needs no internet. The rule of thumb: be strict where a mistake
lets an attacker in, and keep it simple where a mistake only costs a bit of convenience.

### Showing something once a day
The hook runs on every message, so a warning there would get annoying fast. Moonstem writes today's date into
a small file (`~/.moonstem/key-warned`) the first time it shows the warning, and stays quiet while the file
holds today's date. This "remember when you last did it" trick is how most "don't nag me" features work.
