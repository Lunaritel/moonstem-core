"""Database layer: the SQLite schema and opening a connection.

Vocabulary (see docs/LEARN.md for more):
  table        - like a spreadsheet: columns are fields, rows are records
  PRIMARY KEY  - the column(s) that uniquely identify a row
  FOREIGN KEY  - a column that must point at an existing row in another table
  INDEX        - a sorted lookup structure so finding rows is fast (like a book index)
  TRIGGER      - SQL that runs automatically when rows change
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

# The schema is built in versions. A brand-new database gets the v1 schema, then every migration
# in order, so the upgrade path that existing users take is exercised on every fresh install.
SCHEMA_VERSION = 7

SCHEMA_V1 = """
-- A universe is a reality. 'real' is your life. Each fictional world gets its own.
CREATE TABLE universes(
    name        TEXT PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('real', 'fiction')),
    description TEXT NOT NULL DEFAULT '',
    created     REAL NOT NULL
);

-- Spaces are the fixed top-level sections inside a universe (school, habits...).
CREATE TABLE spaces(
    universe    TEXT NOT NULL REFERENCES universes(name) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created     REAL NOT NULL,
    PRIMARY KEY (universe, name)
);

-- A node is one small piece of knowledge.
CREATE TABLE nodes(
    id         TEXT PRIMARY KEY,
    universe   TEXT NOT NULL REFERENCES universes(name),
    space      TEXT,                               -- NULL = not sorted into a space yet
    kind       TEXT NOT NULL DEFAULT 'note',       -- note, fact, person, event, character...
    title      TEXT NOT NULL,
    summary    TEXT NOT NULL DEFAULT '',           -- one line; what cheap recall returns
    body       TEXT NOT NULL DEFAULT '',           -- full detail; only fetched when needed
    tags       TEXT NOT NULL DEFAULT '',           -- space separated, lowercase
    source     TEXT NOT NULL DEFAULT '',           -- where it came from (chat, file, url)
    importance REAL NOT NULL DEFAULT 0.5 CHECK (importance BETWEEN 0 AND 1),
    hits       INTEGER NOT NULL DEFAULT 0,         -- how often it was recalled
    created    REAL NOT NULL,                      -- unix timestamps (seconds)
    updated    REAL NOT NULL,
    accessed   REAL NOT NULL,
    version    INTEGER NOT NULL DEFAULT 1,         -- +1 on every edit
    FOREIGN KEY (universe, space) REFERENCES spaces(universe, name)
);
CREATE INDEX nodes_place ON nodes(universe, space);
CREATE INDEX nodes_kind  ON nodes(kind);
CREATE INDEX nodes_title ON nodes(title COLLATE NOCASE);

-- An edge is a typed, weighted, directed link: src --rel--> dst.
CREATE TABLE edges(
    src     TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    dst     TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    rel     TEXT NOT NULL DEFAULT 'related',       -- related, part_of, causes, inspired_by...
    weight  REAL NOT NULL DEFAULT 0.5 CHECK (weight BETWEEN 0 AND 1),
    note    TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    PRIMARY KEY (src, dst, rel),
    CHECK (src <> dst)
);
CREATE INDEX edges_dst ON edges(dst);   -- the primary key already makes lookups by src fast

-- Every change is logged here so it can be inspected and undone (an "undo stack").
CREATE TABLE history(
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    at      REAL NOT NULL,
    op      TEXT NOT NULL,      -- create, update, delete, link, unlink, sync
    node_id TEXT,
    data    TEXT NOT NULL       -- JSON snapshot needed to reverse the change
);
CREATE INDEX history_node ON history(node_id);

-- Full-text search index (FTS5). It mirrors nodes' text columns; the triggers keep it in sync.
CREATE VIRTUAL TABLE nodes_fts USING fts5(
    title, summary, body, tags,
    content='nodes', content_rowid='rowid',
    tokenize='porter unicode61'
);
CREATE TRIGGER nodes_ai AFTER INSERT ON nodes BEGIN
    INSERT INTO nodes_fts(rowid, title, summary, body, tags)
    VALUES (new.rowid, new.title, new.summary, new.body, new.tags);
END;
CREATE TRIGGER nodes_ad AFTER DELETE ON nodes BEGIN
    INSERT INTO nodes_fts(nodes_fts, rowid, title, summary, body, tags)
    VALUES ('delete', old.rowid, old.title, old.summary, old.body, old.tags);
END;
CREATE TRIGGER nodes_au AFTER UPDATE OF title, summary, body, tags ON nodes BEGIN
    INSERT INTO nodes_fts(nodes_fts, rowid, title, summary, body, tags)
    VALUES ('delete', old.rowid, old.title, old.summary, old.body, old.tags);
    INSERT INTO nodes_fts(rowid, title, summary, body, tags)
    VALUES (new.rowid, new.title, new.summary, new.body, new.tags);
END;
"""

NODE_COLS = ("id", "universe", "space", "kind", "title", "summary", "body", "tags", "source",
             "importance", "hits", "created", "updated", "accessed", "version", "keywords")
EDGE_COLS = ("src", "dst", "rel", "weight", "note", "created", "origin")

# MIGRATIONS[n] upgrades a version n-1 database to version n.
MIGRATIONS = {
    # v2 (Phase 2): remember where each link came from, and group history entries into
    # "batches" so one action (e.g. saving a note that also creates 5 links) undoes as one step.
    2: """
    ALTER TABLE edges ADD COLUMN origin TEXT NOT NULL DEFAULT 'manual'
        CHECK (origin IN ('manual', 'auto', 'wikilink'));
    ALTER TABLE history ADD COLUMN batch INTEGER;
    UPDATE history SET batch = seq;
    CREATE INDEX history_batch ON history(batch);
    """,
    # v3 (Phase 3): clusters. Derived data, rebuilt by consolidate(); safe to wipe.
    3: """
    CREATE TABLE clusters(
        id        TEXT PRIMARY KEY,
        universe  TEXT NOT NULL REFERENCES universes(name) ON DELETE CASCADE,
        parent    TEXT REFERENCES clusters(id) ON DELETE CASCADE,  -- NULL = top level
        level     INTEGER NOT NULL,                  -- 1 = section, 2 = sub-section, ...
        name      TEXT NOT NULL DEFAULT '',          -- given by the AI or you; '' = use auto_name
        auto_name TEXT NOT NULL DEFAULT '',          -- from the keyword signature
        signature TEXT NOT NULL DEFAULT '[]',        -- JSON: distinctive words, best first
        size      INTEGER NOT NULL DEFAULT 0,
        spaces    TEXT NOT NULL DEFAULT '{}',        -- JSON: {space: note count}
        created   REAL NOT NULL,
        updated   REAL NOT NULL
    );
    CREATE INDEX clusters_universe ON clusters(universe, level);
    CREATE INDEX clusters_parent ON clusters(parent);

    -- Which notes are in which clusters, and how strongly (0..1). A note can be in several.
    CREATE TABLE memberships(
        node_id    TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
        cluster_id TEXT NOT NULL REFERENCES clusters(id) ON DELETE CASCADE,
        strength   REAL NOT NULL,
        is_primary INTEGER NOT NULL DEFAULT 0,       -- 1 = the note's home cluster at this level
        PRIMARY KEY (node_id, cluster_id)
    );
    CREATE INDEX memberships_cluster ON memberships(cluster_id);

    -- Small key/value settings, e.g. when each universe was last consolidated.
    CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """,
    # v4 (Phase 4): cluster signature weights (for routing questions to clusters), and
    # learned associations: notes the AI used together get gently tied ("fire together, wire together").
    4: """
    ALTER TABLE clusters ADD COLUMN vector TEXT NOT NULL DEFAULT '{}';   -- JSON {word stem: weight}

    CREATE TABLE associations(
        a        TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
        b        TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
        strength REAL NOT NULL,              -- 0..ASSOC_MAX; fades over time when not reused
        uses     INTEGER NOT NULL DEFAULT 1,
        updated  REAL NOT NULL,
        PRIMARY KEY (a, b),
        CHECK (a < b)                        -- store each pair once, smaller id first
    );
    CREATE INDEX associations_b ON associations(b);
    """,
    # v5: which session made each change, so undo in one Claude session can't reverse another's work.
    5: """
    ALTER TABLE history ADD COLUMN session TEXT NOT NULL DEFAULT '';
    """,
    # v6: "keywords" (words people might ask with, added by Claude when saving: document
    # expansion), stored meaning-vectors for meaning search, and a search index covering keywords.
    6: """
    ALTER TABLE nodes ADD COLUMN keywords TEXT NOT NULL DEFAULT '';

    CREATE TABLE embeddings(
        node_id   TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
        model     TEXT NOT NULL,
        text_hash TEXT NOT NULL,        -- fingerprint of the encoded text: detects stale vectors
        vec       BLOB NOT NULL         -- 256 float16 numbers, scaled to length 1
    );

    DROP TRIGGER nodes_ai;
    DROP TRIGGER nodes_ad;
    DROP TRIGGER nodes_au;
    DROP TABLE nodes_fts;
    CREATE VIRTUAL TABLE nodes_fts USING fts5(
        title, summary, body, tags, keywords,
        content='nodes', content_rowid='rowid',
        tokenize='porter unicode61'
    );
    CREATE TRIGGER nodes_ai AFTER INSERT ON nodes BEGIN
        INSERT INTO nodes_fts(rowid, title, summary, body, tags, keywords)
        VALUES (new.rowid, new.title, new.summary, new.body, new.tags, new.keywords);
    END;
    CREATE TRIGGER nodes_ad AFTER DELETE ON nodes BEGIN
        INSERT INTO nodes_fts(nodes_fts, rowid, title, summary, body, tags, keywords)
        VALUES ('delete', old.rowid, old.title, old.summary, old.body, old.tags, old.keywords);
    END;
    CREATE TRIGGER nodes_au AFTER UPDATE OF title, summary, body, tags, keywords ON nodes BEGIN
        INSERT INTO nodes_fts(nodes_fts, rowid, title, summary, body, tags, keywords)
        VALUES ('delete', old.rowid, old.title, old.summary, old.body, old.tags, old.keywords);
        INSERT INTO nodes_fts(rowid, title, summary, body, tags, keywords)
        VALUES (new.rowid, new.title, new.summary, new.body, new.tags, new.keywords);
    END;
    INSERT INTO nodes_fts(nodes_fts) VALUES('rebuild');
    """,
    # v7 (Phase 11): sessions. Where each note came from. One row per session; one row per
    # (session, note, kind) in session_events, with a counter and first/last second, so editing a
    # note 50 times in a session is still ONE small row. Times are whole seconds (smaller on disk).
    7: """
    CREATE TABLE sessions(
        id           INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused, so a stale id can't hit another session
        sid          TEXT NOT NULL UNIQUE,   -- Claude Code's session id, or 'p:<hex>' for one Moonstem process
        source       TEXT NOT NULL DEFAULT '',
        project      TEXT NOT NULL DEFAULT '',  -- a folder name, never a full path (paths are personal)
        title        TEXT NOT NULL DEFAULT '',
        started      INTEGER NOT NULL,
        ended        INTEGER NOT NULL,       -- last activity
        tpos         INTEGER NOT NULL DEFAULT 0,  -- how far into the conversation log we have read
        summary_node TEXT REFERENCES nodes(id) ON DELETE SET NULL,
        summary      TEXT,                   -- automatic fallback summary (<= 600 chars), when Claude wrote none
        inferred     INTEGER NOT NULL DEFAULT 0   -- 1 = guessed afterwards (backfill), not seen live
    );
    CREATE TABLE session_events(
        session INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
        kind    INTEGER NOT NULL,            -- 0 created, 1 edited, 2 opened, 3 recalled
        n       INTEGER NOT NULL DEFAULT 1,
        first   INTEGER NOT NULL,
        last    INTEGER NOT NULL,
        PRIMARY KEY (session, node_id, kind)
    ) WITHOUT ROWID;
    CREATE INDEX session_events_node ON session_events(node_id, kind);   -- 'where did this note start?' and the trail
    """,
}


class SchemaError(RuntimeError):
    pass


def default_path() -> Path:
    """Where the memory lives unless told otherwise: $MOONSTEM_DB, else ~/.moonstem/moonstem.db.

    A fixed home folder location means every AI session and every project shares one brain,
    no matter which folder you start them in.
    """
    env = os.environ.get("MOONSTEM_DB")
    return Path(env) if env else Path.home() / ".moonstem" / "moonstem.db"


PATH_SETTINGS = ("MOONSTEM_DB",)


def leave_caller_folder() -> Path:
    """For processes that stay running (the daemon, the MCP server, the Studio window): move into
    Moonstem's own folder. On Windows a running process keeps its working folder in use, so a
    daemon started from inside a project would stop you deleting, moving or renaming that project.
    Relative path settings are made absolute first, so they still point where they did."""
    for key in PATH_SETTINGS:
        value = os.environ.get(key)
        if value and not os.path.isabs(value):
            os.environ[key] = os.path.abspath(value)
    folder = default_path().parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.chdir(folder)
    except OSError:                                     # unusual setup: fall back to the home folder
        os.chdir(Path.home())
    return Path.cwd()


def connect(path: str | Path, readonly: bool = False, timeout: float | None = None) -> sqlite3.Connection:
    """Open (or create) a Moonstem database and make sure its schema is up to date.

    readonly=True opens it for reading only (used by the per-message hook). In WAL mode a reader
    never waits for a writer, so the hook can't be held up by a save happening in another process,
    and it can't accidentally change anything.
    """
    if readonly:
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False,
                               timeout=1.0 if timeout is None else timeout)
        conn.row_factory = sqlite3.Row
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            conn.close()
            if version > SCHEMA_VERSION:
                raise SchemaError(f"database schema v{version} is newer than this code (v{SCHEMA_VERSION})")
            raise SchemaError(f"database is schema v{version}; open it normally once to upgrade to v{SCHEMA_VERSION}")
        return conn
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = (sqlite3.connect(str(path), check_same_thread=False) if timeout is None
            else sqlite3.connect(str(path), check_same_thread=False, timeout=timeout))
    conn.row_factory = sqlite3.Row            # rows behave like dicts: row["title"]
    try:
        _prepare(conn)
    except BaseException:
        conn.close()                          # a locked or too-new file: don't leave it open (Windows can't delete it)
        raise
    return conn


def _prepare(conn: sqlite3.Connection) -> None:
    """Settings for a writable connection, then any schema upgrade steps."""
    # Lets deleted space be handed back to the disk (only takes effect on a brand-new file).
    conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite leaves FK checks off unless asked
    conn.execute("PRAGMA journal_mode = WAL") # readers don't block the writer
    conn.execute("PRAGMA synchronous = NORMAL")

    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise SchemaError(f"database schema v{version} is newer than this code (v{SCHEMA_VERSION})")
    steps = ([(1, SCHEMA_V1)] if version == 0 else []) + \
        [(v, MIGRATIONS[v]) for v in range(max(version, 1) + 1, SCHEMA_VERSION + 1)]
    for v, sql in steps:
        # One transaction per step: if a step fails, the file stays at the previous version.
        # BEGIN IMMEDIATE: when several programs open an old file at once (right after an update the
        # daemon, MCP server and hook all start), the second waits for the first to finish the step...
        try:
            conn.executescript(f"BEGIN IMMEDIATE; {sql} PRAGMA user_version = {v}; COMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            # ...then finds the step already done ("table already exists"): that's fine, move on.
            if conn.execute("PRAGMA user_version").fetchone()[0] >= v:
                continue
            raise
