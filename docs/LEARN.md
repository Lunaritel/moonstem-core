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
The installer edits your Claude Code settings, which also hold OtherApp's hooks. So it:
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
reading **standard input** consumes it, so the message is saved first (`p=$(cat)`) and fed to
whichever side runs.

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

### Event bubbling and keyboard shortcuts
When you press a key, the browser sends a `keydown` event to the focused element, then it
**bubbles** up to the whole document. A shortcut listener on the document sees every key, even
ones typed into a text box, and `preventDefault()` cancels the key entirely. That's why `/` vanished
in the chat box: the "jump to search" shortcut caught it first. The fix checks `e.target` (where the
key was typed) and skips the shortcut when it's an input, textarea or editable area.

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
