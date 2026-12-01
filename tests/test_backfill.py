"""Phase 11c tests: the backfill sweep (old notes get sessions). Run with:  python -m unittest -v"""
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from moonstem import Vault
from moonstem import backfill as B
from moonstem import cli
from moonstem import sessions as S

HOUR = 3600
T0 = 1_700_000_000          # a fixed day, so history grouping is deterministic


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def dump(v):
    s = [tuple(r) for r in v.db.execute(
        "SELECT sid, source, project, title, started, ended, tpos, inferred FROM sessions ORDER BY sid")]
    e = [tuple(r) for r in v.db.execute(
        "SELECT s.sid, e.node_id, e.kind, e.n, e.first, e.last FROM session_events e "
        "JOIN sessions s ON s.id = e.session ORDER BY s.sid, e.node_id, e.kind")]
    return s, e


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "projects"
        self.proj = self.root / "proj-a"
        self.proj.mkdir(parents=True)
        self.work = Path(self.tmp.name) / "work" / "Bakery"      # the folder the "conversation" ran in
        self.work.mkdir(parents=True)
        self.v = Vault(os.path.join(self.tmp.name, "test.db"))

    def tearDown(self):
        self.v.close()
        self.tmp.cleanup()

    def note(self, title, created=None):
        n = self.v.remember(title, "body of " + title)
        if created is not None:
            self.v.db.execute("UPDATE nodes SET created = ? WHERE id = ?", (created, n.id))
            self.v.db.commit()
        return n.id

    def forget_trail(self):
        """Make notes look old: no session knows about them."""
        self.v.db.execute("DELETE FROM session_events")
        self.v.db.execute("DELETE FROM sessions")
        self.v.db.commit()

    def lines(self, sid, t, *tools, prompt="plan the bakery"):
        out = [{"type": "user", "sessionId": sid, "cwd": str(self.work), "timestamp": iso(t),
                "message": {"role": "user", "content": prompt}}]
        for i, (name, inp, res) in enumerate(tools):
            uid = f"toolu_{sid}_{t}_{i}"
            out.append({"type": "assistant", "sessionId": sid, "timestamp": iso(t),
                        "message": {"content": [{"type": "tool_use", "id": uid, "name": name, "input": inp}]}})
            out.append({"type": "user", "sessionId": sid, "timestamp": iso(t + 1),
                        "message": {"content": [{"type": "tool_result", "tool_use_id": uid, "is_error": False,
                                                 "content": [{"type": "text", "text": res if isinstance(res, str) else json.dumps(res)}]}]}})
        return out

    def write(self, sid, entries, eol="\n", tail=b"", spaced=False):
        p = self.proj / f"{sid}.jsonl"
        with open(p, "wb") as f:
            for e in entries:
                f.write(json.dumps(e, separators=None if spaced else (",", ":")).encode() + eol.encode())
            f.write(tail)
        return p

    def run_bf(self, **kw):
        return B.run(self.v.db, self.root, **kw)


class TranscriptPassTest(Base):
    def test_session_from_writes_edits_and_opens(self):
        a, b, c = self.note("Bread"), self.note("Flour"), self.note("Oven")
        self.forget_trail()
        self.write("S1", self.lines(
            "S1", T0,
            ("mcp__moonstem__memory_remember", {"title": "Bread"}, {"id": a}),
            ("mcp__moonstem__memory_update", {"id": b, "body": "x"}, {"id": b}),
            ("mcp__moonstem__memory_update", {"id": b, "body": "y"}, {"id": b}),
            ("mcp__moonstem__memory_get", {"id": c}, {"id": c}),
            ("Bash", {"command": "ls"}, "files")))
        out = self.run_bf()
        self.assertEqual((out["sessions_from_transcripts"], out["transcripts_scanned"]), (1, 1))
        s, e = dump(self.v)
        self.assertEqual(len([x for x in s if x[0] == "S1"]), 1)
        row = s[0]
        self.assertEqual((row[0], row[1], row[2], row[3], row[7]),
                         ("S1", "claude-code", S.project_name(str(self.work)), "plan the bakery", 0))
        self.assertEqual((row[4], row[5]), (T0, T0 + 1))
        self.assertEqual({(x[1], x[2]): x[3] for x in e if x[0] == "S1"}, {(a, 0): 1, (b, 1): 2, (c, 2): 1})

    def test_remember_many_and_merge(self):
        a, b, k = self.note("A"), self.note("B"), self.note("K")
        self.forget_trail()
        self.write("S1", self.lines(
            "S1", T0,
            ("mcp__moonstem__memory_remember_many", {"notes": []}, {"notes": [f"A [id:{a}]", f"B [id:{b}]"]}),
            ("mcp__moonstem__memory_merge", {"keep_id": k, "drop_id": "f" * 12}, {"ok": True}),
            ("mcp__moonstem__memory_get_many", {"ids": [a, b]}, [{"id": a}, {"id": b}])))
        self.run_bf()
        _, e = dump(self.v)
        self.assertEqual({(x[1], x[2]) for x in e if x[0] == "S1"}, {(a, 0), (b, 0), (k, 1), (a, 2), (b, 2)})

    def test_deleted_notes_make_no_session(self):
        a = self.note("Gone")
        self.write("S1", self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": a}),
                                    ("mcp__moonstem__memory_update", {"id": "e" * 12}, {"id": "e" * 12})))
        self.v.forget(a)
        self.forget_trail()
        out = self.run_bf()
        self.assertEqual(out["sessions_from_transcripts"], 0)
        self.assertIsNone(self.v.db.execute("SELECT 1 FROM sessions WHERE sid = 'S1'").fetchone())

    def test_logs_without_moonstem_tools_make_no_session(self):
        self.note("Lonely")
        self.forget_trail()
        self.write("S1", self.lines("S1", T0, ("Bash", {"command": "ls"}, "x")))
        self.run_bf()
        self.assertIsNone(self.v.db.execute("SELECT 1 FROM sessions WHERE sid = 'S1'").fetchone())

    def test_crlf_torn_tail_and_bad_bytes(self):
        a, b = self.note("A"), self.note("B")
        self.forget_trail()
        entries = self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": a}))
        p = self.write("S1", entries, eol="\r\n", tail=b'{"type": "user", "timest')
        with open(p, "ab") as f:                                  # torn tail, then finish it with garbage lines
            pass
        # a non-UTF8 line in the middle must not stop the scan
        raw = p.read_bytes()
        head, tail = raw.rsplit(b'{"type": "user", "timest', 1)
        more = self.lines("S1", T0 + 5, ("mcp__moonstem__memory_remember", {}, {"id": b}))[1:]
        body = head + b"\xff\xfe not json at all \x80\r\n" + b"".join(json.dumps(x).encode() + b"\r\n" for x in more)
        p.write_bytes(body + b'{"type": "user", "timest')
        self.run_bf()
        s, e = dump(self.v)
        self.assertEqual({(x[1], x[2]) for x in e}, {(a, 0), (b, 0)})
        complete = len(body)
        self.assertEqual(s[0][6], complete)                       # tpos stops before the torn line
        self.assertLess(complete, p.stat().st_size)

    def test_monster_line_is_skipped_not_loaded(self):
        a, b = self.note("A"), self.note("B")
        self.forget_trail()
        first = self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": a}))
        monster = {"type": "assistant", "pad": "x" * 5000}
        last = self.lines("S1", T0 + 9, ("mcp__moonstem__memory_remember", {}, {"id": b}))[1:]
        self.write("S1", first + [monster] + last)
        with mock.patch.object(B, "MAX_LINE", 1000):
            self.run_bf()
        _, e = dump(self.v)
        self.assertEqual({x[1] for x in e}, {a, b})

    def test_custom_title_wins_over_first_prompt(self):
        a = self.note("A")
        self.forget_trail()
        self.write("S1", [{"type": "custom-title", "customTitle": "My bakery", "sessionId": "S1"},
                          *self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": a}))])
        self.run_bf()
        self.assertEqual(dump(self.v)[0][0][3], "My bakery")

    def test_rerun_is_identical_and_skips_finished_logs(self):
        a, b = self.note("A"), self.note("B")
        self.forget_trail()
        self.write("S1", self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": a}),
                                    ("mcp__moonstem__memory_update", {"id": b}, {"id": b})))
        first = self.run_bf()
        state = dump(self.v)
        second = self.run_bf()
        self.assertEqual(dump(self.v), state)
        self.assertEqual((second["transcripts_scanned"], second["transcripts_skipped"]), (0, 1))
        self.assertEqual((second["sessions_added"], second["events_added"]), (0, 0))
        self.assertGreater(first["events_added"], 0)

    def test_rerun_with_torn_tail_still_identical(self):
        a = self.note("A")
        self.forget_trail()
        self.write("S1", self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": a})), tail=b'{"torn')
        self.run_bf()
        state = dump(self.v)
        out = self.run_bf()
        self.assertEqual(out["transcripts_scanned"], 1)           # not finished, so looked at again
        self.assertEqual(dump(self.v), state)

    def test_live_recorded_session_is_merged_not_damaged(self):
        a = self.note("A")
        self.forget_trail()
        row = S.ensure(self.v.db, "S1", source="claude-code", project="Live", title="Live title",
                       started=T0 - 100, ended=T0 + 500)
        S.add_events(self.v.db, row, [(a, S.CREATED)] * 4, T0 + 300)      # live counted 4
        self.v.db.execute("UPDATE sessions SET tpos = 7 WHERE id = ?", (row,))
        self.v.db.commit()
        self.write("S1", self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": a})))
        self.run_bf()
        s, e = dump(self.v)
        self.assertEqual((s[0][2], s[0][3]), (S.project_name(str(self.work)), "Live title"))   # a chosen title is kept
        self.assertEqual((s[0][4], s[0][5]), (T0 - 100, T0 + 500))           # range only widens
        self.assertEqual(e[0][3:], (4, T0 + 1, T0 + 300))                        # n = max, first = min, last = max
        self.assertGreater(s[0][6], 7)                                       # live hook continues from here

    def test_notes_saved_under_a_process_session_are_adopted(self):
        a = self.note("A")                                                   # live event under p:<hex>
        now = int(time.time())
        self.write("S1", self.lines("S1", now, ("mcp__moonstem__memory_remember", {}, {"id": a})))
        self.run_bf()
        sids = [r[0] for r in self.v.db.execute(
            "SELECT s.sid FROM session_events e JOIN sessions s ON s.id = e.session WHERE e.node_id = ? AND e.kind = 0", (a,))]
        self.assertEqual(sids, ["S1"])

    def test_dry_run_writes_nothing_and_matches_real_counts(self):
        a, b = self.note("A", T0), self.note("B", T0 + 10 * HOUR)
        self.forget_trail()
        c = self.note("C", T0 + 20 * HOUR)
        self.write("S1", self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": c})))
        self.v.db.execute("DELETE FROM session_events WHERE node_id = ?", (c,))
        self.v.db.commit()
        before = dump(self.v)
        dry = self.run_bf(dry_run=True)
        self.assertEqual(dump(self.v), before)
        self.assertFalse(self.v.db.in_transaction)
        self.assertTrue(dry["dry_run"])
        real = self.run_bf()
        for k in ("transcripts_scanned", "sessions_added", "events_added", "history_groups", "size_estimate_bytes"):
            self.assertEqual(dry[k], real[k], k)
        self.assertGreater(real["size_estimate_bytes"], 0)
        self.assertNotEqual(dump(self.v), before)

    def test_missing_directory_is_fine(self):
        out = B.run(self.v.db, Path(self.tmp.name) / "nope")
        self.assertEqual(out["transcripts_found"], 0)


class HistoryPassTest(Base):
    def test_groups_split_on_gaps_over_two_hours(self):
        ids = [self.note(f"N{i}", T0 + off) for i, off in enumerate(
            [0, 1800, 2 * HOUR + 1800, 5 * HOUR, 5 * HOUR + 60])]       # gaps: 0.5h, 2h (joined), 2.5h (split), 1m
        self.forget_trail()
        out = self.run_bf()
        self.assertEqual((out["history_groups"], out["history_notes"]), (2, 5))
        rows = self.v.db.execute("SELECT sid, source, inferred, project, started, ended FROM sessions ORDER BY started").fetchall()
        day = datetime.fromtimestamp(T0, timezone.utc).strftime("%Y%m%d")
        self.assertEqual(rows[0]["sid"], f"h:{day}-{ids[0][:8]}")
        self.assertEqual((rows[0]["source"], rows[0]["inferred"], rows[0]["started"], rows[0]["ended"]),
                         ("history", 1, T0, T0 + 2 * HOUR + 1800))
        self.assertEqual(len(rows), 2)
        _, e = dump(self.v)
        self.assertEqual(sorted((x[1], x[2], x[3], x[4]) for x in e), sorted((ids[i], 0, 1, T0 + o) for i, o in enumerate(
            [0, 1800, 2 * HOUR + 1800, 5 * HOUR, 5 * HOUR + 60])))

    def test_rerun_creates_no_duplicates(self):
        for i in range(3):
            self.note(f"N{i}", T0 + i * 5 * HOUR)
        self.forget_trail()
        self.run_bf()
        state = dump(self.v)
        out = self.run_bf()
        self.assertEqual(dump(self.v), state)
        self.assertEqual((out["history_groups"], out["sessions_added"], out["events_added"]), (0, 0, 0))

    def test_notes_already_in_a_session_are_left_alone(self):
        a = self.note("A", T0)
        b = self.note("B", T0 + 10 * HOUR)
        self.v.db.execute("DELETE FROM session_events WHERE node_id = ?", (b,))
        self.v.db.commit()
        n = self.v.db.execute("SELECT COUNT(*) FROM session_events WHERE node_id = ?", (a,)).fetchone()[0]
        self.run_bf()
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM session_events WHERE node_id = ?", (a,)).fetchone()[0], n)
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM session_events WHERE node_id = ? AND kind = 0", (b,)).fetchone()[0], 1)

    def _proj_session(self, sid, project, start, end):
        S.ensure(self.v.db, sid, source="claude-code", project=project, started=start, ended=end)
        self.v.db.commit()

    def _history_project(self):
        return self.v.db.execute("SELECT project FROM sessions WHERE source = 'history'").fetchone()[0]

    def test_project_guess_prefers_an_overlapping_session(self):
        self.note("N", T0)
        self.forget_trail()
        self._proj_session("far", "Other", T0 - 20 * HOUR, T0 - 15 * HOUR)
        self._proj_session("near", "Bakery", T0 - 3 * HOUR, T0 - 30 * 60)     # ended within 1h of the note
        self.run_bf()
        self.assertEqual(self._history_project(), "Bakery")

    def test_project_guess_falls_back_to_commonest_that_day_then_blank(self):
        day_start = T0 - T0 % 86400
        self.note("N", day_start + 20 * HOUR)
        self.forget_trail()
        self._proj_session("a", "Alpha", day_start + HOUR, day_start + 2 * HOUR)
        self._proj_session("b", "Beta", day_start + 3 * HOUR, day_start + 4 * HOUR)
        self._proj_session("c", "Beta", day_start + 5 * HOUR, day_start + 6 * HOUR)
        self.run_bf()
        self.assertEqual(self._history_project(), "Beta")
        # a different day with no sessions: blank
        self.v.db.execute("DELETE FROM sessions")
        self.v.db.execute("DELETE FROM session_events")
        self._proj_session("old", "Alpha", day_start - 5 * 86400, day_start - 5 * 86400 + HOUR)
        self.run_bf()
        self.assertEqual(self._history_project(), "")

    def test_transcript_session_lends_its_project_to_history(self):
        a, b = self.note("A", T0), self.note("B", T0 + 30 * 60)
        self.forget_trail()
        self.write("S1", self.lines("S1", T0 + 10 * 60, ("mcp__moonstem__memory_remember", {}, {"id": a})))
        self.run_bf()
        proj = S.project_name(str(self.work))
        self.assertEqual(self._history_project(), proj)


class ReviewFixesTest(Base):
    def test_compact_and_spaced_json_both_give_timestamps(self):
        a = self.note("A")
        self.forget_trail()
        entries = self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": a}))
        entries.append({"type": "system", "timestamp": iso(T0 + 50)})          # a line with no Moonstem call
        for spaced in (False, True):
            p = self.write("S1", entries, spaced=spaced)
            raw = p.read_bytes()
            self.assertEqual(b'"timestamp": "' in raw, spaced)                 # the form we meant to write
            info = B.scan_file(p)
            self.assertEqual((info["first"], info["last"]), (T0, T0 + 50))
        self.run_bf()
        s, _ = dump(self.v)
        self.assertEqual((s[0][4], s[0][5]), (T0, T0 + 50))

    def test_dry_run_holds_no_transaction_between_logs(self):
        for i in range(3):
            a = self.note(f"N{i}")
            self.write(f"S{i}", self.lines(f"S{i}", T0 + i * 100, ("mcp__moonstem__memory_remember", {}, {"id": a})))
        self.forget_trail()
        seen = []
        real = B.apply_transcript

        def spy(db, *a, **k):
            seen.append(db.in_transaction)          # only the savepoint of this one log may be open
            other = sqlite3.connect(self.v.db.execute("PRAGMA database_list").fetchone()[2], timeout=0)
            try:
                other.execute("BEGIN IMMEDIATE")        # works only if this log holds no write lock yet
                other.rollback()
                seen.append("free")
            except sqlite3.OperationalError:
                seen.append("locked")
            finally:
                other.close()
            return real(db, *a, **k)

        with mock.patch.object(B, "apply_transcript", spy):
            self.run_bf(dry_run=True)
        self.assertEqual([x for x in seen if x in ("free", "locked")], ["free"] * 3)   # old design: locked from log 2 on
        self.assertEqual(dump(self.v), ([], []))
        self.assertFalse(self.v.db.in_transaction)

    def test_adopt_uses_a_window_per_note_not_the_whole_conversation(self):
        a, other = self.note("A"), self.note("Unrelated")
        now = int(time.time())
        # the unrelated note was saved in the same process 3 days ago; the conversation spans 4 days
        self.v.db.execute("UPDATE session_events SET first = ?, last = ? WHERE node_id = ?",
                          (now - 3 * 86400, now - 3 * 86400, other))
        self.v.db.commit()
        entries = self.lines("S1", now - 4 * 86400, ("mcp__moonstem__memory_remember", {}, {"id": a}))
        entries[1:] = self.lines("S1", now, ("mcp__moonstem__memory_remember", {}, {"id": a}))[1:]
        self.write("S1", entries)
        self.run_bf()
        owner = lambda nid: [r[0] for r in self.v.db.execute(
            "SELECT s.sid FROM session_events e JOIN sessions s ON s.id = e.session WHERE e.node_id = ? AND e.kind = 0", (nid,))]
        self.assertEqual(owner(a), ["S1"])
        self.assertTrue(owner(other)[0].startswith("p:") or owner(other)[0].startswith("h:"))
        self.assertNotIn("S1", owner(other))

    def test_failed_calls_are_dropped_and_pending_calls_are_capped(self):
        a = self.note("A")
        scan = S.TranscriptScan()

        def use(i, name="mcp__moonstem__memory_remember"):
            scan.feed(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": f"u{i}", "name": name, "input": {}}]}}).encode())

        use(1)
        scan.feed(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "u1", "is_error": True, "content": "boom"}]}}).encode())
        self.assertEqual(scan.pending(), [])
        self.assertEqual(scan.result()["touched"], {})
        for i in range(S.MAX_PENDING_USES + 50):             # calls whose result never arrives
            use(i + 10)
        self.assertEqual(len(scan.pending()), S.MAX_PENDING_USES)
        self.assertNotIn("u10", scan.pending())              # the oldest were forgotten
        self.assertIn(f"u{S.MAX_PENDING_USES + 59}", scan.pending())


class CliTest(Base):
    def test_cli_dry_run_then_real(self):
        a = self.note("A")
        self.forget_trail()
        self.write("S1", self.lines("S1", T0, ("mcp__moonstem__memory_remember", {}, {"id": a})))
        db = os.path.join(self.tmp.name, "test.db")
        self.v.close()

        def call(*extra):
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(cli.main(["--db", db, "sessions", "backfill", "--dir", str(self.root), *extra]), 0)
            return json.loads(buf.getvalue())

        self.assertTrue(call("--dry-run")["dry_run"])
        with Vault(db) as v:
            self.assertEqual(v.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)
        out = call()
        self.assertFalse(out["dry_run"])
        self.assertEqual(out["sessions_from_transcripts"], 1)
        self.v = Vault(db)                                        # so tearDown can close something


if __name__ == "__main__":
    unittest.main()
