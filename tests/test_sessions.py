"""Phase 11 tests: sessions (where each note came from). Run with:  python -m unittest -v"""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from moonstem import Vault
from moonstem import db as _db
from moonstem import sessions as S
from moonstem import stophook


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def events(v, node_id=None):
    sql = "SELECT s.sid, e.node_id, e.kind, e.n FROM session_events e JOIN sessions s ON s.id = e.session"
    rows = v.db.execute(sql + (" WHERE e.node_id = ?" if node_id else "") + " ORDER BY e.node_id, e.kind",
                        (node_id,) if node_id else ()).fetchall()
    return [tuple(r) for r in rows]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "test.db")
        self.v = Vault(self.path)

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()


class RecordingTest(Base):
    def test_create_is_recorded_under_this_process(self):
        self.v.session_info.update(source="mcp", project="Moonstem")
        n = self.v.remember("Bakery job", "Starts Saturday")
        self.assertEqual(events(self.v, n.id), [("p:" + self.v.session, n.id, S.CREATED, 1)])
        s = self.v.sessions()[0]
        self.assertEqual((s["source"], s["project"], s["created"], s["edited"]), ("mcp", "Moonstem", 1, 0))

    def test_many_edits_stay_one_row(self):
        n = self.v.remember("Gym plan", "Mondays")
        for i in range(50):
            self.v.update(n.id, body=f"Mondays and {i} more")
        rows = events(self.v, n.id)
        self.assertEqual(len(rows), 2)                       # created + edited, nothing else
        self.assertEqual(rows[1][2:], (S.EDITED, 50))

    def test_unchanged_update_records_nothing(self):
        n = self.v.remember("Gym plan", "Mondays")
        self.v.update(n.id, body="Mondays")
        self.assertEqual([r[2] for r in events(self.v, n.id)], [S.CREATED])

    def test_filling_a_stub_counts_as_created_in_that_session(self):
        self.v.remember("Essay", "About [[Dune]]")
        other = Vault(self.path)
        try:
            other.remember("Dune", "A novel by Frank Herbert")
            dune = other.db.execute("SELECT id FROM nodes WHERE title = 'Dune'").fetchone()[0]
            mine = [r for r in events(other, dune) if r[0] == "p:" + other.session]
            self.assertEqual([r[2] for r in mine], [S.CREATED])
        finally:
            other.close()

    def test_opening_is_recorded_only_when_touched(self):
        n = self.v.remember("Bakery job")
        self.v.get(n.id, touch=False)
        self.assertNotIn(S.OPENED, [r[2] for r in events(self.v, n.id)])
        self.v.get(n.id)
        self.v.get(n.id)
        self.assertIn(("p:" + self.v.session, n.id, S.OPENED, 2), events(self.v, n.id))

    def test_readonly_vault_records_nothing(self):
        n = self.v.remember("Bakery job")
        self.v.db.commit()
        ro = Vault(self.path, readonly=True)
        try:
            ro._record([(n.id, S.OPENED)])                   # must not raise or write
        finally:
            ro.close()
        self.assertEqual(len(events(self.v, n.id)), 1)

    def test_forget_and_undo_leave_no_orphans(self):
        a = self.v.remember("Temp note")
        self.v.forget(a.id)
        b = self.v.remember("Another")
        self.v.undo()                                        # undoes creating b
        self.assertEqual(events(self.v), [])
        self.v.undo()                                        # brings a back...
        self.assertTrue(self.v.get(a.id, touch=False))       # ...without inventing events for it

    def test_merge_keeps_the_dropped_notes_trail(self):
        keep = self.v.remember("Mercury planet", "closest to the sun")
        other = Vault(self.path)
        try:
            drop = other.remember("Mercury (planet)", "smallest planet").id
        finally:
            other.close()
        self.v.merge(keep.id, drop)
        sids = {r[0] for r in events(self.v, keep.id)}
        self.assertEqual(len(sids), 2)                       # both sessions still show up on the kept note

    def test_long_quiet_gap_starts_a_new_session(self):
        a = self.v.remember("First")
        self.v._plast -= S.IDLE_ROLLOVER + 10
        b = self.v.remember("Second")
        self.assertNotEqual(events(self.v, a.id)[0][0], events(self.v, b.id)[0][0])

    def test_trail_and_session_lookup(self):
        n = self.v.remember("Bakery job")
        self.v.update(n.id, body="Saturdays 8-2")
        self.assertEqual([t["kind"] for t in self.v.trail(n.id)], ["created", "edited"])
        s = self.v.get_session(self.v.sessions()[0]["sid"][:6])
        self.assertEqual([x["title"] for x in s["notes"]], ["Bakery job", "Bakery job"])

    def test_storage_stays_small(self):
        ids = [self.v.remember(f"Note {i}", f"text {i}").id for i in range(100)]
        for _ in range(5):
            for nid in ids:
                self.v.update(nid, importance=0.1 + 0.8 * (hash((nid, _)) % 100) / 100)
        rows = self.v.db.execute("SELECT COUNT(*) FROM session_events").fetchone()[0]
        self.assertLessEqual(rows, 200)                      # 600 actions, at most 2 rows per note
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)

    def test_prune_drops_only_old_empty_sessions(self):
        with self.v.db:
            S.ensure(self.v.db, "old-empty", started=0, ended=0)
            S.ensure(self.v.db, "new-empty")
        n = self.v.remember("Kept")
        with self.v.db:
            self.v.db.execute("UPDATE sessions SET ended = 0, started = 0")    # make everything old
            self.assertEqual(S.prune(self.v.db), 2)
        self.assertEqual([r[1] for r in events(self.v)], [n.id])


class MigrationTest(unittest.TestCase):
    def test_v6_database_upgrades_and_keeps_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            raw = sqlite3.connect(path)
            raw.executescript(f"BEGIN; {_db.SCHEMA_V1} PRAGMA user_version = 1; COMMIT;")
            for ver in range(2, 7):
                raw.executescript(f"BEGIN; {_db.MIGRATIONS[ver]} PRAGMA user_version = {ver}; COMMIT;")
            raw.execute("INSERT INTO universes VALUES ('real', 'real', '', 0)")
            raw.execute("INSERT INTO nodes(id, universe, title, body, created, updated, accessed) "
                        "VALUES ('aaaaaaaaaaaa', 'real', 'Old note', 'from before sessions', 0, 0, 0)")
            raw.commit()
            raw.close()
            with Vault(path) as v:
                self.assertEqual(v.db.execute("PRAGMA user_version").fetchone()[0], 7)
                self.assertEqual(v.get("aaaaaaaaaaaa", touch=False).title, "Old note")
                v.update("aaaaaaaaaaaa", body="edited after the upgrade")
                self.assertEqual([t["kind"] for t in v.trail("aaaaaaaaaaaa")], ["edited"])


class ProjectNameTest(unittest.TestCase):
    def test_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "Moonstem"
            (repo / ".git" / "worktrees" / "base").mkdir(parents=True)
            (repo / "src").mkdir()
            wt = Path(tmp) / "otherapp" / "workspaces" / "Neural" / "base"
            wt.mkdir(parents=True)
            (wt / ".git").write_text(f"gitdir: {repo / '.git' / 'worktrees' / 'base'}\n")
            self.assertEqual(S.project_name(str(repo / "src")), "Moonstem")      # inside a repo
            self.assertEqual(S.project_name(str(wt)), "Moonstem")                # a worktree -> its repo
            loose = Path(tmp) / "x" / "workspaces" / "Neural" / "feature"
            loose.mkdir(parents=True)
            self.assertEqual(S.project_name(str(loose)), "Neural")               # OtherApp layout, no git
        self.assertEqual(S.project_name(r"C:\Users\me\AppData\Local\Claude-Data\scratch-workspaces\a\b\scratch-1"), "scratch")
        self.assertEqual(S.project_name(str(Path.home())), "")
        self.assertEqual(S.project_name(""), "")


class LogHelpers(Base):
    def write_log(self, entries, name="t.jsonl", mode="w"):
        p = Path(self.tmp.name) / name
        with open(p, mode, encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        return p

    def turn(self, sid, t, *tools):
        """One conversation turn: each tool is (tool name, input, result dict or str, is_error)."""
        out = [{"type": "user", "sessionId": sid, "cwd": self.tmp.name, "timestamp": iso(t),
                "message": {"role": "user", "content": "save this"}}]
        for i, (name, inp, res, err) in enumerate(tools):
            uid = f"toolu_{t}_{i}"
            out.append({"type": "assistant", "sessionId": sid, "timestamp": iso(t),
                        "message": {"content": [{"type": "tool_use", "id": uid, "name": "mcp__moonstem__" + name, "input": inp}]}})
            text = res if isinstance(res, str) else json.dumps(res)
            out.append({"type": "user", "sessionId": sid, "timestamp": iso(t),
                        "message": {"content": [{"type": "tool_result", "tool_use_id": uid, "is_error": err,
                                                 "content": [{"type": "text", "text": text}]}]}})
        return out


class TranscriptTest(LogHelpers):
    def test_parse_finds_only_written_notes(self):
        t = time.time()
        log = self.write_log([
            {"type": "custom-title", "customTitle": "Bakery planning", "sessionId": "S1"},
            *self.turn("S1", t,
                       ("memory_remember", {"title": "A"}, {"id": "a" * 12, "title": "A",
                                                            "warnings": [{"id": "f" * 12}]}, False),
                       ("memory_remember_many", {"notes": []}, {"saved": 2, "notes": ["B [id:" + "b" * 12 + "]", "C [id:" + "c" * 12 + "]"],
                                                                 "possible_duplicates": ["B [id:bbbbbbbbbbbb] ~ D [id:dddddddddddd]"]}, False),
                       ("memory_update", {"id": "e" * 12, "body": "x"}, {"id": "e" * 12}, False),
                       ("memory_merge", {"keep_id": "1" * 12, "drop_id": "2" * 12}, {"id": "1" * 12}, False),
                       ("memory_remember", {"title": "secret"}, "Error: looks like a password", True),
                       ("memory_get", {"id": "9" * 12}, {"id": "9" * 12}, False)),
        ])
        info = S.parse_transcript(log)
        self.assertEqual(info["sid"], "S1")
        self.assertEqual(info["title"], "Bakery planning")
        self.assertEqual(info["written"], ["a" * 12, "b" * 12, "c" * 12, "e" * 12, "1" * 12])
        self.assertEqual(info["pos"], log.stat().st_size)

    def test_parse_is_incremental_and_waits_for_a_partial_line(self):
        t = time.time()
        log = self.write_log(self.turn("S1", t, ("memory_remember", {}, {"id": "a" * 12}, False)))
        first = S.parse_transcript(log)
        with open(log, "a", encoding="utf-8") as f:
            f.write('{"type": "user", "sessionId": "S1"')        # a line still being written
        again = S.parse_transcript(log, first["pos"])
        self.assertEqual((again["written"], again["pos"]), ([], first["pos"]))
        with open(log, "a", encoding="utf-8") as f:
            f.write("}\n")
        self.write_log(self.turn("S1", t + 1, ("memory_remember", {}, {"id": "b" * 12}, False)), mode="a")
        third = S.parse_transcript(log, first["pos"])
        self.assertEqual(third["written"], ["b" * 12])          # only what's new

    def test_ingest_adopts_the_notes_this_conversation_saved(self):
        self.v.session_info.update(source="mcp")
        a = self.v.remember("Bakery job", "Starts Saturday, see [[Bakery]]")   # also makes a stub
        stub = self.v.db.execute("SELECT id FROM nodes WHERE kind = 'stub'").fetchone()[0]
        other = Vault(self.path)
        try:
            b = other.remember("Unrelated note", "from another conversation")
        finally:
            other.close()
        t = time.time()
        log = self.write_log([{"type": "custom-title", "customTitle": "Job stuff", "sessionId": "real-1"},
                              *self.turn("real-1", t, ("memory_remember", {}, {"id": a.id}, False))])
        out = S.ingest(self.v.db, {"session_id": "real-1", "transcript_path": str(log)})
        self.assertGreaterEqual(out["moved"], 2)
        self.assertEqual({r[0] for r in events(self.v, a.id)}, {"real-1"})
        self.assertEqual({r[0] for r in events(self.v, stub)}, {"real-1"})      # stub made in the same turn
        self.assertEqual({r[0] for r in events(self.v, b.id)}, {"p:" + other.session})   # untouched
        s = self.v.get_session("real-1")
        self.assertEqual((s["source"], s["title"]), ("claude-code", "Job stuff"))
        self.assertIsNone(S.find(self.v.db, "p:" + self.v.session))          # emptied process session is gone
        # running again (the next turn) reads nothing new and changes nothing
        self.assertEqual(S.ingest(self.v.db, {"session_id": "real-1", "transcript_path": str(log)})["moved"], 0)

    def test_reading_a_note_does_not_adopt_it(self):
        other = Vault(self.path)
        try:
            b = other.remember("Someone else's note")
        finally:
            other.close()
        log = self.write_log(self.turn("real-2", time.time(), ("memory_get", {"id": b.id}, {"id": b.id}, False)))
        S.ingest(self.v.db, {"session_id": "real-2", "transcript_path": str(log)})
        self.assertEqual({r[0] for r in events(self.v, b.id)}, {"p:" + other.session})

    def test_stop_hook_records_the_session_but_never_creates_a_db(self):
        a = self.v.remember("Bakery job")
        self.v.close()
        log = self.write_log(self.turn("real-3", time.time(), ("memory_remember", {}, {"id": a.id}, False)))
        data = {"session_id": "real-3", "transcript_path": str(log)}
        missing = os.path.join(self.tmp.name, "nope", "none.db")
        with mock.patch.dict(os.environ, {"MOONSTEM_DB": missing}):
            self.assertEqual(stophook.record_session(data), {})
        self.assertFalse(os.path.exists(missing))
        with mock.patch.dict(os.environ, {"MOONSTEM_DB": self.path}):
            self.assertEqual(stophook.record_session(data)["written"], 1)
        self.v = Vault(self.path)
        self.assertEqual({r[0] for r in events(self.v, a.id)}, {"real-3"})


class ReviewFixesTest(LogHelpers):
    def saved(self, sid, t, nid, title=None):
        entries = ([{"type": "custom-title", "customTitle": title, "sessionId": sid}] if title else [])
        return self.write_log(entries + self.turn(sid, t, ("memory_remember", {}, {"id": nid}, False)),
                              name=f"{sid}.jsonl")

    def test_recording_after_everything_was_adopted_uses_a_live_session(self):
        a = self.v.remember("Bakery job")
        old_row = S.find(self.v.db, "p:" + self.v.session)["id"]
        S.ingest(self.v.db, {"session_id": "real-1", "transcript_path": str(self.saved("real-1", time.time(), a.id))})
        self.assertIsNone(S.find(self.v.db, "p:" + self.v.session))
        b = self.v.remember("Later note")
        rows = events(self.v, b.id)
        self.assertEqual([r[0] for r in rows], ["p:" + self.v.session])
        self.assertGreater(S.find(self.v.db, "p:" + self.v.session)["id"], old_row)      # ids are never reused
        self.assertEqual(self.v.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_an_older_sessions_history_of_a_note_is_not_stolen(self):
        n = self.v.remember("Plan X")
        with self.v.db:
            old = S.ensure(self.v.db, "p:" + "0" * 16, started=1000, ended=1000)
            self.v.db.execute("UPDATE session_events SET session = ?, first = 1000, last = 1000 WHERE kind = 0", (old,))
        self.v.update(n.id, body="changed today")
        S.ingest(self.v.db, {"session_id": "real-1", "transcript_path": str(self.write_log(
            self.turn("real-1", time.time(), ("memory_update", {"id": n.id, "body": "x"}, {"id": n.id}, False))))})
        got = {(r[0], r[2]) for r in events(self.v, n.id)}
        self.assertEqual(got, {("p:" + "0" * 16, S.CREATED), ("real-1", S.EDITED)})

    def test_many_process_sessions_do_not_break_adoption(self):
        a = self.v.remember("Bakery job")
        with self.v.db:
            for i in range(600):
                S.ensure(self.v.db, f"p:{i:016x}", started=1000, ended=1000)
        out = S.ingest(self.v.db, {"session_id": "real-1", "transcript_path": str(self.saved("real-1", time.time(), a.id))})
        self.assertEqual(out["moved"], 1)

    def test_a_failing_bookkeeping_step_never_loses_the_save(self):
        with mock.patch.object(S, "add_events", side_effect=RuntimeError("boom")):
            n = self.v.remember("Precious note", "must survive")
        self.assertEqual(self.v.get(n.id, touch=False).title, "Precious note")
        self.assertEqual(events(self.v, n.id), [])

    def test_a_failure_that_rolled_back_everything_is_not_hidden(self):
        def wreck(*a, **k):
            self.v.db.execute("ROLLBACK")
            raise sqlite3.OperationalError("disk I/O error")
        with mock.patch.object(S, "add_events", side_effect=wreck):
            with self.assertRaises(sqlite3.Error):
                self.v.remember("Lost note")
        self.assertIsNone(self.v.db.execute("SELECT 1 FROM nodes WHERE title = 'Lost note'").fetchone())

    def test_merge_survives_a_failing_trail_move(self):
        keep = self.v.remember("Mercury planet", "closest to the sun")
        other = self.v.remember("Zebra crossing", "stripes")
        with mock.patch.object(S, "move_events", side_effect=RuntimeError("boom")):
            self.v.merge(keep.id, other.id)
        self.assertEqual(self.v.get(keep.id, touch=False).title, "Mercury planet")

    def test_custom_title_wins_over_the_last_prompt_in_either_order(self):
        def log(name, entries):
            return self.write_log(entries, name=name, mode="a")
        p = Path(self.tmp.name) / "c.jsonl"
        log("c.jsonl", [{"type": "last-prompt", "lastPrompt": "fix the thing", "sessionId": "c1"}])
        S.ingest(self.v.db, {"session_id": "c1", "transcript_path": str(p)})
        self.assertEqual(S.find(self.v.db, "c1")["title"], "fix the thing")
        log("c.jsonl", [{"type": "custom-title", "customTitle": "My title", "sessionId": "c1"}])
        S.ingest(self.v.db, {"session_id": "c1", "transcript_path": str(p)})
        self.assertEqual(S.find(self.v.db, "c1")["title"], "My title")
        log("c.jsonl", [{"type": "last-prompt", "lastPrompt": "something later", "sessionId": "c1"}])
        S.ingest(self.v.db, {"session_id": "c1", "transcript_path": str(p)})
        self.assertEqual(S.find(self.v.db, "c1")["title"], "My title")
        with self.v.db:                                   # and a new custom title replaces the old one
            S.ensure(self.v.db, "c1", title="Renamed", force_title=True)
        self.assertEqual(S.find(self.v.db, "c1")["title"], "Renamed")

    def test_replaced_transcript_of_larger_size_is_read_from_the_start(self):
        # (A replacement of exactly the same size that also ends on a line break can't be told apart.)
        t = time.time()
        p = self.write_log(self.turn("S1", t, ("memory_remember", {}, {"id": "a" * 12}, False)), name="r.jsonl")
        first = S.parse_transcript(p)
        entries = [{"type": "custom-title", "customTitle": "t" * 300, "sessionId": "S1"}] +             self.turn("S1", t, ("memory_remember", {}, {"id": "b" * 12}, False))
        self.write_log(entries, name="r.jsonl")
        self.assertGreater(p.stat().st_size, first["pos"])
        again = S.parse_transcript(p, first["pos"])             # the old position lands in the middle of a line
        self.assertEqual(again["written"], ["b" * 12])
        shorter = self.write_log(self.turn("S1", t, ("memory_remember", {}, {"id": "c" * 12}, False))[:3], name="r.jsonl")
        self.assertEqual(S.parse_transcript(shorter, 10 ** 6)["written"], ["c" * 12])

    def test_crlf_lines_parse(self):
        p = Path(self.tmp.name) / "crlf.jsonl"
        lines = self.turn("S1", time.time(), ("memory_remember", {}, {"id": "a" * 12}, False))
        p.write_bytes("".join(json.dumps(e) + "\r\n" for e in lines).encode("utf-8"))
        info = S.parse_transcript(p)
        self.assertEqual(info["written"], ["a" * 12])
        self.assertEqual(info["pos"], p.stat().st_size)

    def test_small_reads_with_utf8_and_an_oversized_line_make_progress(self):
        t = time.time()
        p = Path(self.tmp.name) / "big.jsonl"
        pre = [{"type": "custom-title", "customTitle": "é日本語 " * 20, "sessionId": "S1"} for _ in range(10)]
        monster = {"type": "user", "sessionId": "S1", "message": {"content": "x" * 5000}}
        tail = self.turn("S1", t, ("memory_remember", {}, {"id": "a" * 12}, False))
        p.write_bytes("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in pre + [monster] + tail).encode("utf-8"))
        pos, written = 0, []
        with mock.patch.object(S, "MAX_READ", 3000):
            for _ in range(50):
                info = S.parse_transcript(p, pos)
                written += info["written"]
                if info["pos"] == p.stat().st_size:
                    break
                self.assertGreater(info["pos"], pos)
                pos = info["pos"]
        self.assertEqual(info["pos"], p.stat().st_size)
        self.assertEqual(written, ["a" * 12])

    def test_undo_of_an_edit_keeps_the_edited_row(self):
        n = self.v.remember("Gym plan", "Mondays")
        self.v.update(n.id, body="Tuesdays")
        self.v.undo()
        self.assertEqual(self.v.get(n.id, touch=False).body, "Mondays")
        self.assertEqual([t["kind"] for t in self.v.trail(n.id)], ["created", "edited"])      # the edit did happen

    def test_hook_skips_a_database_that_is_not_upgraded_yet(self):
        old = os.path.join(self.tmp.name, "old.db")
        raw = sqlite3.connect(old)
        raw.execute("PRAGMA user_version = 6")
        raw.commit()
        raw.close()
        log = self.saved("real-9", time.time(), "a" * 12)
        with mock.patch.dict(os.environ, {"MOONSTEM_DB": old}):
            self.assertEqual(stophook.record_session({"session_id": "real-9", "transcript_path": str(log)}), {})
        raw = sqlite3.connect(old)
        self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 6)
        self.assertEqual(raw.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0], 0)
        raw.close()

    def test_empty_sessions_are_hidden_by_default(self):
        n = self.v.remember("Bakery job")
        with self.v.db:
            S.ensure(self.v.db, "empty-one")
        self.assertEqual([s["sid"] for s in self.v.sessions()], ["p:" + self.v.session])
        self.assertEqual(len(self.v.sessions(include_empty=True)), 2)

    def test_one_action_records_each_note_once_and_created_beats_edited(self):
        with self.v._op():
            n = self.v.remember("Bakery job")
            self.v.update(n.id, body="more")
            self.v.update(n.id, body="even more")
        self.assertEqual([r[2:] for r in events(self.v, n.id)], [(S.CREATED, 1)])
        self.assertEqual(len(self.v.session), 16)

    def test_sync_records_no_session_events_and_deleting_cascades(self):
        from moonstem import backup, sync
        n = self.v.remember("Bakery job", "Saturdays")
        self.v.db.commit()
        local = backup.export(self.v)
        merged = {**local, "nodes": [{**x, "body": "changed elsewhere", "updated": x["updated"] + 5} for x in local["nodes"]]}
        before = events(self.v)
        sync.apply(self.v, merged, local)
        self.assertEqual(events(self.v), before)                          # nothing new was recorded
        now_local = backup.export(self.v)
        sync.apply(self.v, {**now_local, "nodes": [], "edges": [], "associations": [], "named_clusters": []}, now_local)
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM session_events").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
