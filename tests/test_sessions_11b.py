"""Phase 11b tests: correlation, session summaries, SessionEnd, recall events, origin. Run with:  python -m unittest -v"""
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from moonstem import Vault
from moonstem import hook, stophook
from moonstem import recall as R
from moonstem import sessions as S
from moonstem.install import END_MARK, HOOK_MARK, STOP_MARK, add_hook, remove_hook
from moonstem.vault import MoonstemError, SecretError

from .test_sessions import Base, LogHelpers, events, iso

DAY = 86400
NOW = int(time.time())


class Graph(Base):
    """A vault whose own process session is wiped, so only the sessions a test builds exist."""

    def setUp(self):
        super().setUp()
        self.notes = {}

    def note(self, title):
        n = self.v.remember(title, f"{title} body")
        self.notes[title] = n.id
        self.v.db.execute("DELETE FROM sessions")          # drop the process session the save just made
        self.v.db.commit()
        return n.id

    def session(self, name, touches, *, project="", start=NOW, hours=1, kind=S.EDITED):
        """A session with events on the named notes; `touches` items are titles or (title, kind)."""
        row = S.ensure(self.v.db, name, project=project, title=name, started=start, ended=start + hours * 3600)
        with self.v.db:
            for t in touches:
                title, k = (t, kind) if isinstance(t, str) else t
                S.add_events(self.v.db, row, [(self.notes[title], k)], start)
            self.v.db.execute("UPDATE sessions SET started = ?, ended = ? WHERE id = ?",
                              (start, start + hours * 3600, row))
        return row

    def order(self, row):
        return [(r["sid"], round(score, 3), shared) for r, score, shared in S.related(self.v.db, row)]


class RelatedTest(Graph):
    def test_rare_shared_note_beats_common_one(self):
        for t in ("rare", "common"):
            self.note(t)
        far = lambda i: NOW - 60 * i * DAY - 60 * DAY           # months apart: the time term is ~0
        me = self.session("me", ["rare", "common"], start=far(0))
        self.session("with-rare", ["rare"], start=far(1))
        self.session("with-common", ["common"], start=far(2))
        for i in range(3, 7):                                   # four more sessions on the common note
            self.session(f"c{i}", ["common"], start=far(i * 5))
        got = self.order(me)
        self.assertEqual([g[0] for g in got][:2], ["with-rare", "with-common"])
        score = {g[0]: g[1] for g in got}
        self.assertAlmostEqual(score["with-rare"], 0.631, places=2)          # 1/log2(3)
        self.assertAlmostEqual(score["with-common"], 0.356, places=2)        # 1/log2(7): six sessions touched it

    def test_same_project_and_closeness_break_ties(self):
        self.note("shared")
        me = self.session("me", ["shared"], project="moon", start=NOW - 50 * DAY)
        self.session("near-same", ["shared"], project="moon", start=NOW - 50 * DAY + 2 * 3600)
        self.session("far-same", ["shared"], project="moon", start=NOW - 80 * DAY)
        self.session("far-other", ["shared"], project="other", start=NOW - 80 * DAY)
        self.session("near-other", ["shared"], project="other", start=NOW - 50 * DAY + 2 * 3600)
        self.assertEqual([g[0] for g in self.order(me)],
                         ["near-same", "far-same", "near-other", "far-other"])

    def test_unrelated_sessions_are_excluded(self):
        for t in ("a", "b"):
            self.note(t)
        me = self.session("me", ["a"], project="moon", start=NOW - 10 * DAY)
        self.session("elsewhere", ["b"], project="moon", start=NOW - 10 * DAY + 3 * DAY)    # same project, 3 days off
        self.session("other-proj", ["b"], project="zzz", start=NOW - 10 * DAY)               # close, but different project
        self.session("same-day", ["b"], project="moon", start=NOW - 10 * DAY + 5 * 3600)     # same project, hours apart
        got = self.order(me)
        self.assertEqual([(g[0], g[2]) for g in got], [("same-day", 0)])          # no shared notes, listed for proximity only

    def test_recalled_counts_half_of_touched(self):
        self.note("n")
        me = self.session("me", [("n", S.CREATED)], start=NOW - 90 * DAY)
        self.session("wrote", [("n", S.EDITED)], start=NOW - 600 * DAY)
        self.session("only-saw", [("n", S.RECALLED)], start=NOW - 600 * DAY)
        got = {g[0]: g[1] for g in self.order(me)}
        self.assertAlmostEqual(got["only-saw"] * 2, got["wrote"], places=2)

    def test_own_notes_are_capped(self):
        for t in ("old", "new"):
            self.note(t)
        row = S.ensure(self.v.db, "me", started=NOW - 30 * DAY)
        S.add_events(self.v.db, row, [(self.notes["old"], S.EDITED)], NOW - 30 * DAY)
        S.add_events(self.v.db, row, [(self.notes["new"], S.EDITED)], NOW - 29 * DAY)
        self.session("shares-old", ["old"], start=NOW - 200 * DAY)
        self.session("shares-new", ["new"], start=NOW - 200 * DAY)
        with mock.patch.object(S, "RELATED_NOTES_CAP", 1):         # only the most recent note is looked at
            self.assertEqual([g[0] for g in self.order(row)], ["shares-new"])

    def test_limit_and_vault_api(self):
        self.note("n")
        me = self.session("me", ["n"], start=NOW - 40 * DAY)
        for i in range(8):
            self.session(f"s{i}", ["n"], start=NOW - (50 + i) * DAY)
        self.assertEqual(len(S.related(self.v.db, me, limit=3)), 3)
        rel = self.v.related_sessions("me", limit=2)
        self.assertEqual(len(rel), 2)
        self.assertEqual(rel[0]["shared"], 1)
        self.assertEqual(len(self.v.get_session("me")["related"]), 5)
        self.assertEqual(S.related(self.v.db, 99999), [])

    def test_big_session_costs_a_bounded_number_of_queries(self):
        self.note("seed")
        rows = [(f"{i:012x}",) for i in range(600)]
        self.v.db.executemany(
            "INSERT INTO nodes(id, universe, title, created, updated, accessed) VALUES (?, 'real', 'n', 0, 0, 0)", rows)
        me = S.ensure(self.v.db, "big-me", started=NOW - DAY, ended=NOW)
        other = S.ensure(self.v.db, "big-other", started=NOW - 3 * DAY, ended=NOW - 2 * DAY)
        for i, r in enumerate(rows):
            S.add_events(self.v.db, me, [(r[0], S.EDITED)], NOW - 600 + i)
        S.add_events(self.v.db, other, [(rows[10][0], S.EDITED), (rows[590][0], S.EDITED)], NOW - 2 * DAY)
        self.v.db.commit()
        queries = []
        self.v.db.set_trace_callback(queries.append)
        try:
            got = S.related(self.v.db, me)
        finally:
            self.v.db.set_trace_callback(None)
        self.assertEqual([(g[0]["sid"], g[2]) for g in got], [("big-other", 1)])    # only the 500 most recent notes count
        self.assertLessEqual(len(queries), 6)                                         # chunked IN lists, not one query per note


class MoreSessionFixesTest(Graph):
    def test_rollover_resets_the_summary_note(self):
        self.v.remember("Bakery job", "x")
        first = self.v.session_summary("First session.")
        self.v._plast -= S.IDLE_ROLLOVER + 10                       # a long quiet gap
        self.v.remember("Gym plan", "y")
        second = self.v.session_summary("Second session.")
        self.assertNotEqual(first.id, second.id)
        rows = dict(self.v.db.execute("SELECT sid, summary_node FROM sessions WHERE summary_node IS NOT NULL").fetchall())
        self.assertEqual(sorted(rows.values()), sorted([first.id, second.id]))
        self.assertEqual(len(rows), 2)

    def test_adopt_carries_only_a_summary_written_this_turn(self):
        a = self.v.remember("Bakery job", "x")
        n = self.v.session_summary("Did stuff.")
        real = S.ensure(self.v.db, "real-x", started=NOW - 10, ended=NOW)
        S.adopt(self.v.db, real, [a.id])                              # the summary note wasn't written this turn
        self.assertIsNone(self.v.db.execute("SELECT summary_node FROM sessions WHERE id = ?", (real,)).fetchone()[0])
        S.adopt(self.v.db, real, [a.id, n.id])
        self.assertEqual(self.v.db.execute("SELECT summary_node FROM sessions WHERE id = ?", (real,)).fetchone()[0], n.id)

    def test_prune_drops_old_recall_events_then_empty_sessions(self):
        for t in ("old", "fresh", "edit"):
            self.note(t)
        row = S.ensure(self.v.db, "pr", started=NOW - 200 * DAY, ended=NOW - 200 * DAY)
        S.add_events(self.v.db, row, [(self.notes["old"], S.RECALLED), (self.notes["edit"], S.EDITED)], NOW - 100 * DAY)
        S.add_events(self.v.db, row, [(self.notes["fresh"], S.RECALLED)], NOW - 10 * DAY)
        lone = S.ensure(self.v.db, "lone", started=NOW - 100 * DAY, ended=NOW - 100 * DAY)
        S.add_events(self.v.db, lone, [(self.notes["old"], S.RECALLED)], NOW - 100 * DAY)
        S.prune(self.v.db)
        kinds = sorted((r[0], r[1]) for r in self.v.db.execute(
            "SELECT s.sid, e.kind FROM session_events e JOIN sessions s ON s.id = e.session"))
        self.assertEqual(kinds, [("pr", S.EDITED), ("pr", S.RECALLED)])        # only the fresh recall survives
        self.assertIsNone(self.v.db.execute("SELECT 1 FROM sessions WHERE sid = 'lone'").fetchone())

    def test_secrets_never_reach_the_fallback_summary(self):
        key = "sk-ant-api03-" + "A1b2C3d4" * 6
        note = self.v.remember("Bakery job", "x")
        row = S.ensure(self.v.db, "sec", title=f"use {key} please", project="moon", started=NOW - 9, ended=NOW)
        S.add_events(self.v.db, row, [(note.id, S.CREATED)], NOW)
        text = S.fallback_summary(self.v.db, self.v.db.execute("SELECT * FROM sessions WHERE id = ?", (row,)).fetchone(),
                                  ["fine prompt"])
        self.assertNotIn("sk-ant", text)
        self.assertTrue(text.startswith("moon. Asked: fine prompt."), text)
        log = Path(self.tmp.name) / "s.jsonl"
        log.write_text("\n".join(json.dumps({"type": "user", "message": {"content": c}})
                                 for c in (f"my key is {key}", "second", "third", "fourth")), encoding="utf-8")
        self.assertEqual(S.first_prompts(log), ["second", "third", "fourth"])
        title = self.v.session_summary("Done.", ref="sec")                            # the guard would refuse a key in a title
        self.assertNotIn("sk-ant", title.title)

    def test_summary_index_serves_the_origin_lookup(self):
        plan = " ".join(str(r[-1]) for r in self.v.db.execute(
            "EXPLAIN QUERY PLAN SELECT e.node_id, s.project FROM session_events e JOIN sessions s ON s.id = e.session "
            "WHERE e.kind = 0 AND s.project != '' AND e.node_id IN ('a','b') ORDER BY e.first DESC"))
        self.assertIn("session_events_node", plan)
        cols = [r[2] for r in self.v.db.execute("PRAGMA index_info(session_events_node)")]
        self.assertEqual(cols, ["node_id", "kind"])


class SummaryTest(Graph):
    def test_summary_note_shape_and_edges(self):
        self.v.session_info.update(project="moonstem")
        a = self.v.remember("Bakery job", "Starts Saturday")
        b = self.v.remember("Gym plan", "Mondays")
        n = self.v.session_summary("Set up the bakery job and a gym plan. Next: pick shifts.")
        self.assertEqual((n.kind, n.space, n.universe), ("session", "projects", "real"))
        self.assertTrue(n.title.startswith("Session: moonstem ("), n.title)
        self.assertEqual(n.body, "Set up the bakery job and a gym plan. Next: pick shifts.")
        row = self.v.db.execute("SELECT summary_node FROM sessions WHERE sid = ?", ("p:" + self.v.session,)).fetchone()
        self.assertEqual(row[0], n.id)
        out = {r[0] for r in self.v.db.execute("SELECT dst FROM edges WHERE src = ? AND rel = 'summarizes'", (n.id,))}
        self.assertEqual(out, {a.id, b.id})
        w = self.v.db.execute("SELECT MAX(weight) FROM edges WHERE src = ? AND rel = 'summarizes'", (n.id,)).fetchone()[0]
        self.assertLessEqual(w, 0.3)

    def test_calling_again_updates_the_same_note(self):
        self.v.remember("Bakery job", "Starts Saturday")
        first = self.v.session_summary("First version.")
        c = self.v.remember("Gym plan", "Mondays")
        second = self.v.session_summary("Second version, with the gym plan.")
        self.assertEqual(first.id, second.id)
        kinds = self.v.db.execute("SELECT COUNT(*) FROM nodes WHERE kind = 'session'").fetchone()[0]
        self.assertEqual(kinds, 1)
        self.assertEqual(self.v.get(first.id, touch=False).body, "Second version, with the gym plan.")
        dst = {r[0] for r in self.v.db.execute("SELECT dst FROM edges WHERE src = ? AND rel = 'summarizes'", (first.id,))}
        self.assertIn(c.id, dst)

    def test_edges_are_capped_at_twenty(self):
        for i in range(25):
            self.v.remember(f"Distinct topic {i}", f"unique fact number {i} zebra{i}")
        n = self.v.session_summary("A busy session.")
        cnt = self.v.db.execute("SELECT COUNT(*) FROM edges WHERE src = ? AND rel = 'summarizes'", (n.id,)).fetchone()[0]
        self.assertEqual(cnt, 20)

    def test_title_is_trimmed_and_guard_applies(self):
        self.v.session_info.update(title="x" * 200)
        self.v.remember("Something", "body")
        n = self.v.session_summary("Done.")
        self.assertLessEqual(len(n.title), len("Session: ") + 60 + len(" (Mon 31)"))
        with self.assertRaises(SecretError):
            self.v.session_summary("the wifi password is bluefish99")
        with self.assertRaises(MoonstemError):
            self.v.session_summary("   ")
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM nodes WHERE kind = 'session'").fetchone()[0], 1)

    def test_summary_is_one_undo_step(self):
        self.v.remember("Bakery job", "Starts Saturday")
        self.v.session_summary("Did the bakery thing.")
        self.v.undo(1)
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM nodes WHERE kind = 'session'").fetchone()[0], 0)
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM edges WHERE rel = 'summarizes'").fetchone()[0], 0)

    def test_explicit_session_ref(self):
        self.note("n")
        self.session("real-1", ["n"], project="proj", start=NOW - 3 * DAY)
        n = self.v.session_summary("Worked on n.", ref="real-1")
        self.assertEqual(self.v.get_session("real-1")["summary_node"], n.id)
        dst = [r[0] for r in self.v.db.execute("SELECT dst FROM edges WHERE src = ?", (n.id,)) if r[0] == self.notes["n"]]
        self.assertTrue(dst)
        with self.assertRaises(MoonstemError):
            self.v.session_summary("x", ref="nope-nope")

    def test_adopting_a_process_session_carries_the_summary(self):
        a = self.v.remember("Bakery job", "Starts Saturday")
        n = self.v.session_summary("Did stuff.")
        real = S.ensure(self.v.db, "real-5", source="claude-code", started=NOW - 10, ended=NOW)
        S.adopt(self.v.db, real, [a.id, n.id])
        self.assertEqual(self.v.db.execute("SELECT summary_node FROM sessions WHERE id = ?", (real,)).fetchone()[0], n.id)
        # ...and writing it again in the same process updates the note instead of creating a second one
        again = self.v.session_summary("Did stuff, better.")
        self.assertEqual(again.id, n.id)
        self.assertEqual(self.v.db.execute("SELECT COUNT(*) FROM nodes WHERE kind = 'session'").fetchone()[0], 1)

    def test_adopt_keeps_a_real_sessions_own_summary(self):
        a = self.v.remember("Bakery job", "Starts Saturday")
        mine = self.v.remember("Mine", "a different summary note", kind="session")
        n = self.v.session_summary("Did stuff.")
        real = S.ensure(self.v.db, "real-6", started=NOW - 10, ended=NOW)
        self.v.db.execute("UPDATE sessions SET summary_node = ? WHERE id = ?", (mine.id, real))
        S.adopt(self.v.db, real, [a.id, n.id])
        self.assertEqual(self.v.db.execute("SELECT summary_node FROM sessions WHERE id = ?", (real,)).fetchone()[0], mine.id)

    def test_summary_tool_result_counts_as_a_write_in_the_transcript(self):
        n = self.v.session_summary("Did stuff.")
        log = LogHelpers.write_log(self, [e for e in LogHelpers.turn(self, "real-7", time.time(),
                                                                   ("memory_session_summary", {"summary": "x"}, {"id": n.id}, False))])
        S.ingest(self.v.db, {"session_id": "real-7", "transcript_path": str(log)})
        self.assertEqual({r[0] for r in events(self.v, n.id) if r[2] == S.CREATED}, {"real-7"})
        self.assertEqual(self.v.db.execute("SELECT summary_node FROM sessions WHERE sid = 'real-7'").fetchone()[0], n.id)

    def test_summary_column_exists_and_is_in_get_session(self):
        cols = [r[1] for r in self.v.db.execute("PRAGMA table_info(sessions)")]
        self.assertIn("summary", cols)
        self.v.remember("x", "y")
        s = self.v.sessions()[0]
        self.assertEqual(self.v.get_session(s["id"])["summary_text"], "")


class EndHookTest(LogHelpers):
    def prompts_log(self, sid, prompts, extra=()):
        entries = [{"type": "user", "sessionId": sid, "cwd": self.tmp.name, "timestamp": iso(NOW - 100 + i),
                    "message": {"role": "user", "content": p}} for i, p in enumerate(prompts)]
        return self.write_log([*entries, *extra], name=f"{sid}.jsonl")

    def run_end(self, data, db=None):
        with mock.patch.dict(os.environ, {"MOONSTEM_DB": db or self.path}):
            return stophook.session_end(data)

    def summary_of(self, sid):
        self.v = Vault(self.path)
        return self.v.db.execute("SELECT summary FROM sessions WHERE sid = ?", (sid,)).fetchone()

    def test_notes_alone_are_enough(self):
        a = self.v.remember("Bakery job", "Starts Saturday")
        self.v.update(a.id, body="Starts Sunday")
        b = self.v.remember("Gym plan", "Mondays")
        log = self.write_log(self.turn("end-1", time.time(), ("memory_remember", {}, {"id": a.id}, False),
                                       ("memory_remember", {}, {"id": b.id}, False)))
        self.v.close()
        self.assertTrue(self.run_end({"session_id": "end-1", "transcript_path": str(log), "reason": "other"}))
        text = self.summary_of("end-1")[0]
        self.assertIn("Notes: Bakery job, Gym plan", text)
        self.assertIn("Asked: save this", text)

    def test_three_prompts_are_enough_two_are_not(self):
        self.v.close()
        log2 = self.prompts_log("two", ["first   thing\nwith  spaces", "second"])
        self.assertFalse(self.run_end({"session_id": "two", "transcript_path": str(log2)}))
        log3 = self.prompts_log("three", ["first   thing\nwith  spaces", "second", "third " + "x" * 200, "fourth"],
                                extra=[{"type": "custom-title", "customTitle": "Plan the trip", "sessionId": "three"}])
        self.assertTrue(self.run_end({"session_id": "three", "transcript_path": str(log3)}))
        text = self.summary_of("three")[0]
        self.assertTrue(text.startswith("Plan the trip. Asked: first thing with spaces; second; third "), text)
        self.assertNotIn("fourth", text)
        asked = text.split("Asked: ")[1].rstrip(".").split("; ")
        self.assertTrue(all(len(p) <= 80 for p in asked), asked)
        self.assertIsNone(self.v.db.execute("SELECT summary FROM sessions WHERE sid = 'two'").fetchone()[0])

    def test_system_messages_and_tool_results_are_not_prompts(self):
        self.v.close()
        noise = [{"type": "user", "sessionId": "q", "timestamp": iso(NOW), "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t", "content": "result"}]}},
            {"type": "user", "sessionId": "q", "timestamp": iso(NOW), "isMeta": True, "message": {"content": "meta"}}]
        log = self.prompts_log("q", ["<command-name>/clear</command-name>", "one", "two"], extra=noise)
        self.assertEqual(S.first_prompts(log), ["one", "two"])
        self.assertFalse(self.run_end({"session_id": "q", "transcript_path": str(log)}))

    def test_skips_when_claude_wrote_a_summary(self):
        a = self.v.remember("Bakery job", "Starts Saturday")
        log = self.write_log(self.turn("end-2", time.time(), ("memory_remember", {}, {"id": a.id}, False)))
        n = self.v.session_summary("Written by Claude.")
        S.ensure(self.v.db, "end-2", started=NOW - 5, ended=NOW)
        self.v.db.execute("UPDATE sessions SET summary_node = ? WHERE sid = 'end-2'", (n.id,))
        self.v.db.commit()
        self.v.close()
        self.assertFalse(self.run_end({"session_id": "end-2", "transcript_path": str(log)}))
        self.assertIsNone(self.summary_of("end-2")[0])

    def test_skips_when_a_summary_exists_and_never_overwrites(self):
        a = self.v.remember("Bakery job", "Starts Saturday")
        log = self.write_log(self.turn("end-3", time.time(), ("memory_remember", {}, {"id": a.id}, False)))
        self.v.close()
        self.assertTrue(self.run_end({"session_id": "end-3", "transcript_path": str(log)}))
        first = self.summary_of("end-3")[0]
        self.v.close()
        self.assertFalse(self.run_end({"session_id": "end-3", "transcript_path": str(log)}))
        self.assertEqual(self.summary_of("end-3")[0], first)

    def test_summary_is_capped(self):
        for i in range(8):
            self.v.remember(f"Topic number {i} " + "word " * 12, f"fact {i}")
        row = S.ensure(self.v.db, "big", title="T" * 120, started=NOW - 100, ended=NOW)
        S.add_events(self.v.db, row, [(r[0], S.CREATED) for r in self.v.db.execute("SELECT id FROM nodes")], NOW - 50)
        self.v.db.commit()
        log = self.prompts_log("big", ["p" * 300, "q" * 300, "r" * 300])
        self.v.close()
        self.assertTrue(self.run_end({"session_id": "big", "transcript_path": str(log)}))
        self.assertLessEqual(len(self.summary_of("big")[0]), 600)

    def test_old_schema_is_left_alone(self):
        a = self.v.remember("Bakery job", "Starts Saturday")
        log = self.write_log(self.turn("end-4", time.time(), ("memory_remember", {}, {"id": a.id}, False)))
        self.v.close()
        raw = sqlite3.connect(self.path)
        raw.execute("PRAGMA user_version = 6")
        raw.commit()
        raw.close()
        self.assertFalse(self.run_end({"session_id": "end-4", "transcript_path": str(log)}))
        raw = sqlite3.connect(self.path)
        self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 6)           # not migrated
        raw.close()

    def test_summary_is_written_even_if_filing_the_transcript_fails(self):
        a = self.v.remember("Bakery job", "Starts Saturday")
        log = self.write_log(self.turn("end-6", time.time(), ("memory_remember", {}, {"id": a.id}, False)))
        row = S.ensure(self.v.db, "end-6", started=NOW - 5, ended=NOW)
        S.add_events(self.v.db, row, [(a.id, S.CREATED)], NOW)
        self.v.db.commit()
        self.v.close()
        with mock.patch.object(stophook, "record_session", side_effect=RuntimeError("boom")):
            self.assertTrue(self.run_end({"session_id": "end-6", "transcript_path": str(log)}))
        self.assertIn("Bakery job", self.summary_of("end-6")[0])

    def test_never_creates_a_database(self):
        self.v.close()
        missing = os.path.join(self.tmp.name, "nope", "none.db")
        log = self.prompts_log("m", ["a", "b", "c"])
        self.assertFalse(self.run_end({"session_id": "m", "transcript_path": str(log)}, db=missing))
        self.assertFalse(os.path.exists(missing))
        self.assertFalse(os.path.exists(os.path.dirname(missing)))
        self.assertFalse(self.run_end({"transcript_path": str(log)}))           # no session id at all

    def test_command_line_entry_point(self):
        a = self.v.remember("Bakery job", "Starts Saturday")
        log = self.write_log(self.turn("end-5", time.time(), ("memory_remember", {}, {"id": a.id}, False)))
        self.v.close()
        env = {**os.environ, "MOONSTEM_DB": self.path}
        t0 = time.time()
        r = subprocess.run([sys.executable, "-m", "moonstem", "session-end"], env=env, timeout=30,
                           input=json.dumps({"session_id": "end-5", "transcript_path": str(log)}).encode(),
                           capture_output=True)
        self.assertEqual((r.returncode, r.stdout), (0, b""))
        self.assertLess(time.time() - t0, 10)
        self.assertIn("Bakery job", self.summary_of("end-5")[0])
        bad = subprocess.run([sys.executable, "-m", "moonstem", "session-end"], env=env, timeout=30,
                             input=b"not json", capture_output=True)
        self.assertEqual(bad.returncode, 0)                                       # never blocks Claude Code


class SpoolClaimTest(Base):
    def setUp(self):
        super().setUp()
        self.dir = Path(self.tmp.name) / "spool"
        self.dir.mkdir()

    def test_claimed_file_is_fresh_so_a_second_hook_does_not_refile_it(self):
        a = self.v.remember("Bakery job", "x")
        S.spool_recall(self.dir, "s", [a.id])
        old = time.time() - 3600
        os.utime(self.dir / S.SPOOL, (old, old))                       # the spool itself is old
        seen = []
        real = S.add_events

        def spy(db, row, items, at=None):
            seen.append(list(items))
            return real(db, row, items, at)

        with mock.patch.object(S, "add_events", spy):
            self.assertEqual(S.ingest_spool(self.v.db, self.dir), 1)
            self.assertEqual(S.ingest_spool(self.v.db, self.dir), 0)
        self.assertEqual(len(seen), 1)
        self.assertEqual([r[3] for r in events(self.v, a.id) if r[2] == S.RECALLED], [1])

    def test_stale_file_is_claimed_before_reading_and_only_once(self):
        a = self.v.remember("Bakery job", "x")
        stale = self.dir / f"{S.SPOOL}.999-abcd.work"
        stale.write_text(json.dumps({"sid": "dead", "t": NOW, "ids": [a.id]}) + "\n")
        old = time.time() - S.STALE_WORK - 60
        os.utime(stale, (old, old))
        self.assertEqual(S.ingest_spool(self.v.db, self.dir), 1)
        self.assertEqual(S.ingest_spool(self.v.db, self.dir), 0)
        self.assertEqual([r[3] for r in events(self.v, a.id) if r[2] == S.RECALLED], [1])
        stale.write_text(json.dumps({"sid": "dead2", "t": NOW, "ids": [a.id]}) + "\n")
        os.utime(stale, (old, old))
        with mock.patch("os.replace", side_effect=PermissionError):          # someone else holds it: skipped, not read
            self.assertEqual(S.ingest_spool(self.v.db, self.dir), 0)
        self.assertTrue(stale.exists())

    def test_work_names_are_unique(self):
        names = set()
        real = os.replace

        def spy(src, dst):
            names.add(Path(dst).name)
            return real(src, dst)

        a = self.v.remember("Bakery job", "x")
        with mock.patch("os.replace", spy):
            for _ in range(3):
                S.spool_recall(self.dir, "s", [a.id])
                S.ingest_spool(self.v.db, self.dir)
        self.assertEqual(len(names), 3)

    def test_more_pointers_are_not_logged_as_recalled(self):
        block = ("Memory (real)\n\n## Bakery job [id:aaaaaaaaaaaa, 2026-11-30]\nbody\n\n"
                 "More (open with get): Other [id:cccccccccccc]")
        hook.note_recall({"session_id": "s"}, block, self.dir)
        self.assertEqual(json.loads((self.dir / S.SPOOL).read_text())["ids"], ["aaaaaaaaaaaa"])

    def test_pack_reports_only_packed_hits(self):
        for i in range(12):
            self.v.remember(f"Espresso grinder topic {i}", "Espresso grinder notes " + "words " * 30)
        res = self.v.recaller.run("espresso grinder", "real", k=12)
        text = self.v.recaller.pack(res, 100, "real")
        body = text.split("More (open with get):")[0]
        for nid in res["packed"]:
            self.assertIn(f"[id:{nid}", body)                       # recorded only if it stands in the text itself
        for h in res["hits"]:
            if f"[id:{h.node.id}" not in body:
                self.assertNotIn(h.node.id, res["packed"])
        self.assertTrue(res["packed"])


class SpoolTest(Base):
    def setUp(self):
        super().setUp()
        self.dir = Path(self.tmp.name) / "spool"
        self.dir.mkdir()

    def test_append_and_skip_rules(self):
        self.assertFalse(S.spool_recall(self.dir, "s1", []))                     # nothing to say
        self.assertFalse(S.spool_recall(self.dir, "", ["a" * 12]))              # no session
        self.assertTrue(S.spool_recall(self.dir, "s1", ["a" * 12, "a" * 12, "b" * 12]))
        self.assertTrue(S.spool_recall(self.dir, "s2", ["c" * 12]))
        lines = (self.dir / S.SPOOL).read_text().splitlines()
        self.assertEqual(len(lines), 2)
        first = json.loads(lines[0])
        self.assertEqual((first["sid"], first["ids"]), ("s1", ["a" * 12, "b" * 12]))
        self.assertAlmostEqual(first["t"], time.time(), delta=5)

    def test_size_cap(self):
        (self.dir / S.SPOOL).write_bytes(b"x" * S.SPOOL_MAX)
        self.assertFalse(S.spool_recall(self.dir, "s1", ["a" * 12]))
        self.assertEqual((self.dir / S.SPOOL).stat().st_size, S.SPOOL_MAX)

    def test_missing_directory_is_not_created(self):
        gone = Path(self.tmp.name) / "no" / "such"
        self.assertFalse(S.spool_recall(gone, "s1", ["a" * 12]))
        self.assertFalse(gone.exists())

    def test_ingest_adds_recall_events_and_clears_files(self):
        a, b = self.v.remember("Bakery job", "x"), self.v.remember("Gym plan", "y")
        S.spool_recall(self.dir, "real-1", [a.id, b.id, "f" * 12])             # the last one never existed
        S.spool_recall(self.dir, "real-1", [a.id])
        S.spool_recall(self.dir, "real-2", [b.id])
        self.assertEqual(S.ingest_spool(self.v.db, self.dir), 4)
        ev = {(r[0], r[1]): r[3] for r in events(self.v) if r[2] == S.RECALLED}
        self.assertEqual(ev, {("real-1", a.id): 2, ("real-1", b.id): 1, ("real-2", b.id): 1})
        self.assertEqual(list(self.dir.iterdir()), [])
        self.assertEqual(S.ingest_spool(self.v.db, self.dir), 0)                # nothing left: nothing to do

    def test_torn_lines_are_skipped(self):
        a = self.v.remember("Bakery job", "x")
        (self.dir / S.SPOOL).write_text(
            json.dumps({"sid": "s", "t": NOW, "ids": [a.id]}) + "\nnot json\n" + '{"sid": "s", "t": 1, "ids"\n'
            + json.dumps({"sid": "s", "t": NOW}) + "\n", encoding="utf-8")
        self.assertEqual(S.ingest_spool(self.v.db, self.dir), 1)

    def test_a_hook_appending_during_the_claim_is_not_lost(self):
        a = self.v.remember("Bakery job", "x")
        S.spool_recall(self.dir, "s", [a.id])
        real_replace = os.replace

        def replace_then_append(src, dst):
            real_replace(src, dst)
            S.spool_recall(self.dir, "late", [a.id])                           # lands in a fresh spool file

        with mock.patch("os.replace", replace_then_append):
            self.assertEqual(S.ingest_spool(self.v.db, self.dir), 1)
        self.assertEqual(json.loads((self.dir / S.SPOOL).read_text())["sid"], "late")
        self.assertEqual(S.ingest_spool(self.v.db, self.dir), 1)

    def test_stale_work_files_are_finished_but_fresh_ones_are_left(self):
        a = self.v.remember("Bakery job", "x")
        line = json.dumps({"sid": "dead", "t": NOW, "ids": [a.id]}) + "\n"
        stale, fresh = self.dir / f"{S.SPOOL}.111.work", self.dir / f"{S.SPOOL}.222.work"
        stale.write_text(line)
        fresh.write_text(line.replace("dead", "alive"))
        old = time.time() - S.STALE_WORK - 60
        os.utime(stale, (old, old))
        self.assertEqual(S.ingest_spool(self.v.db, self.dir), 1)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())                                          # another Stop hook may still be reading it
        self.assertEqual({r[0] for r in events(self.v, a.id) if r[2] == S.RECALLED}, {"dead"})

    def test_failures_never_raise(self):
        a = self.v.remember("Bakery job", "x")
        S.spool_recall(self.dir, "s", [a.id])
        with mock.patch("os.replace", side_effect=PermissionError):
            self.assertEqual(S.ingest_spool(self.v.db, self.dir), 0)
        self.assertEqual(S.ingest_spool(self.v.db, self.dir), 1)               # the spool was still there

    def test_stop_hook_files_the_spool(self):
        a = self.v.remember("Bakery job", "x")
        self.v.close()
        db_dir = Path(self.path).parent
        S.spool_recall(db_dir, "real-9", [a.id])
        with mock.patch.dict(os.environ, {"MOONSTEM_DB": self.path}):
            out = stophook.record_session({"session_id": "real-9"})
        self.assertEqual(out["recalled"], 1)
        self.v = Vault(self.path)
        self.assertEqual([r[:3] for r in events(self.v, a.id) if r[2] == S.RECALLED], [("real-9", a.id, S.RECALLED)])
        self.assertFalse((db_dir / S.SPOOL).exists())

    def test_note_recall_reads_ids_from_the_block(self):
        block = ("Moonstem memory...\n\n## Bakery job [id:aaaaaaaaaaaa, projects, 2026-11-30, moon]\nbody\n\n"
                 "- Gym plan [id:bbbbbbbbbbbb]\n\nMore (open with get): Other [id:cccccccccccc]")
        self.assertTrue(hook.note_recall({"session_id": "s9"}, block, self.dir))
        self.assertEqual(json.loads((self.dir / S.SPOOL).read_text())["ids"], ["aaaaaaaaaaaa", "bbbbbbbbbbbb"])
        self.assertFalse(hook.note_recall({}, block, self.dir))                   # no session id
        self.assertFalse(hook.note_recall({"session_id": "s9"}, None, self.dir))   # nothing attached

    def test_hook_process_leaves_a_spool_line_and_does_not_touch_the_database(self):
        self.v.remember("Biology test", "Unit test Friday on cellular respiration.", space="school")
        self.v.close()
        env = {**os.environ, "MOONSTEM_DB": self.path, "MOONSTEM_DAEMON_PORT": "47997"}
        payload = {"prompt": "when is my biology test?", "session_id": "hook-sess", "cwd": self.tmp.name}
        r = subprocess.run([sys.executable, "-m", "moonstem", "hook"], input=json.dumps(payload).encode(),
                           capture_output=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Biology test", r.stdout.decode("utf-8"))
        line = json.loads((Path(self.path).parent / S.SPOOL).read_text().splitlines()[0])
        self.assertEqual(line["sid"], "hook-sess")
        self.assertEqual(len(line["ids"]), 1)
        self.v = Vault(self.path)
        self.assertEqual([r for r in events(self.v) if r[2] == S.RECALLED], [])      # still only in the spool


class OriginTest(Base):
    """Notes written under two projects, found with a query that matches them about equally."""

    def setUp(self):
        super().setUp()
        self.v.close()
        self.alpha, self.beta = Vault(self.path), Vault(self.path)
        self.alpha.session_info.update(project="alpha")
        self.beta.session_info.update(project="beta")
        self.a = self.alpha.remember("Espresso grinder settings", "Grind the espresso beans at setting 12 for the grinder.")
        self.b = self.beta.remember("Espresso machine cleaning", "Clean the espresso machine and grinder weekly.")
        self.c = self.alpha.remember("Quantum grinder espresso grinder espresso", "Espresso grinder espresso grinder notes.")
        self.reader = Vault(self.path, readonly=True)
        self.v = self.reader

    def tearDown(self):
        for x in (self.alpha, self.beta):
            x.close()
        super().tearDown()

    def test_origin_shown_only_when_known_and_different(self):
        res = self.reader.recaller.run("espresso grinder", "real", project="beta")
        text = self.reader.recaller.pack(res, 1500, "real", "beta")
        head = {l.split(" [id:")[0][3:]: l for l in text.splitlines() if l.startswith("## ")}
        self.assertTrue(head["Espresso grinder settings"].endswith(", alpha]"), head)
        self.assertTrue(head["Espresso machine cleaning"].endswith("]") and ", beta" not in head["Espresso machine cleaning"])
        res = self.reader.recaller.run("espresso grinder", "real")                 # no current project: show where it is from
        text = self.reader.recaller.pack(res, 1500, "real")
        self.assertIn(", alpha]", text)
        self.assertIn(", beta]", text)

    def test_unknown_origin_adds_nothing(self):
        plain = Vault(Path(self.tmp.name) / "plain.db")
        plain.db.execute("DELETE FROM sessions")
        plain.remember("Espresso grinder settings", "Grind the espresso beans at setting 12.")
        plain.db.execute("DELETE FROM sessions")
        plain.db.commit()
        text = plain.context("espresso grinder")
        plain.close()
        self.assertRegex(text, r"\[id:[0-9a-f]{12}, \d{4}-\d{2}-\d{2}\]")

    def test_scratch_is_never_a_label_and_small_budgets_skip_labels(self):
        scratch = Vault(self.path)
        scratch.session_info.update(project="scratch")
        n = scratch.remember("Espresso scratch note", "Espresso grinder scratch espresso grinder.")
        scratch.close()
        res = self.reader.recaller.run("espresso grinder", "real", project="beta")
        self.assertIn(n.id, [h.node.id for h in res["hits"]])
        self.assertNotIn("scratch]", self.reader.recaller.pack(res, 1500, "real", "beta"))
        self.assertIn(", alpha]", self.reader.recaller.pack(res, 1500, "real", "beta"))
        res = self.reader.recaller.run("espresso grinder", "real")
        self.assertIn(", alpha]", self.reader.recaller.pack(res, 1500, "real"))
        small = self.reader.recaller.pack(res, 499, "real")
        self.assertNotIn(", alpha", small)
        self.assertNotIn(", beta", small)
        res = self.reader.recaller.run("espresso grinder", "real", project="beta")
        self.assertIn(", alpha]", self.reader.recaller.pack(res, 499, "real", "beta"))      # a known project: labels stay

    def test_the_hook_still_finds_titles_with_an_origin(self):
        ctx = "## Espresso grinder settings [id:aaaaaaaaaaaa, projects, 2026-11-30, alpha]\nbody\n\n- Other [id:bbbbbbbbbbbb]"
        out = json.loads(hook.hook_output(ctx, "hello there friend"))
        self.assertEqual(out["systemMessage"], "🌙 Moonstem recalled: Espresso grinder settings · Other")

    def test_project_boost_is_small_and_only_for_the_matching_project(self):
        run = lambda p: {h.node.id: h.score for h in self.reader.recaller.run("espresso grinder", "real", k=10, project=p)["hits"]}
        base, boosted = run(None), run("alpha")
        self.assertEqual(set(base), set(boosted))
        for nid in base:
            expected = R.PROJECT_W if nid in (self.a.id, self.c.id) else 0.0
            self.assertAlmostEqual(boosted[nid] - base[nid], expected, places=3, msg=nid)
        self.assertEqual(R.PROJECT_W, 0.05)

    def test_boost_never_reorders_notes_that_are_clearly_apart(self):
        run = lambda p: [h.node.id for h in self.reader.recaller.run("espresso grinder", "real", k=10, project=p)["hits"]]
        base = {h.node.id: h.score for h in self.reader.recaller.run("espresso grinder", "real", k=10)["hits"]}
        for project in ("alpha", "beta"):
            order = run(project)
            for i, x in enumerate(order):
                for y in order[i + 1:]:
                    self.assertGreaterEqual(base[x] + R.PROJECT_W + 1e-6, base[y], (project, x, y))

    def test_origin_lookup_is_batched_and_chunked(self):
        ids = [self.a.id, self.b.id] + [f"{i:012x}" for i in range(1000)]
        queries = []
        self.reader.db.set_trace_callback(queries.append)
        try:
            got = self.reader.recaller.origins(ids)
        finally:
            self.reader.db.set_trace_callback(None)
        self.assertEqual(got, {self.a.id: "alpha", self.b.id: "beta"})
        self.assertEqual(len([q for q in queries if "session_events" in q]), 3)                                       # 1002 ids = three chunks of <= 400


class McpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        import moonstem.mcp_server as srv
        self.srv = srv
        srv._vault = Vault(Path(self.tmp.name) / "m.db")
        srv._vault.session_info.update(source="mcp", project="moonstem")

    def tearDown(self):
        self.srv._vault.close()
        self.srv._vault = None
        self.tmp.cleanup()

    def call(self, _tool, **args):
        r = asyncio.run(self.srv.server.call_tool(_tool, args))
        text = r.content[0].text
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    def recalled(self):
        v = self.srv._vault
        return {(r[0], r[1]): r[2] for r in v.db.execute(
            "SELECT e.node_id, e.kind, e.n FROM session_events e WHERE e.kind = ?", (S.RECALLED,))}

    def test_context_and_get_many_record_recalls(self):
        a = self.call("memory_remember", title="Mitochondria", body="Makes ATP for the cell.", space="school")
        b = self.call("memory_remember", title="Gym plan", body="Lift on Mondays.", space="habits")
        self.assertEqual(self.recalled(), {})
        self.assertIn("Mitochondria", self.call("memory_context", query="how do cells make ATP"))
        self.assertEqual(set(k[0] for k in self.recalled()), {a["id"]})
        self.call("memory_get_many", ids=[a["id"], b["id"], "000000000000"])       # the bad id is just reported
        rec = self.recalled()
        self.assertEqual({k[0] for k in rec}, {a["id"], b["id"]})
        self.assertEqual(rec[(a["id"], S.RECALLED)], 2)                              # coalesced: one row, counter 2

    def test_empty_recall_records_nothing(self):
        self.call("memory_remember", title="Gym plan", body="Lift on Mondays.", space="habits")
        self.call("memory_context", query="zzzz qqqq xxxx")
        self.assertEqual(self.recalled(), {})

    def test_summary_and_session_tools(self):
        self.call("memory_remember", title="Bakery job", body="Starts Saturday", space="projects")
        r = self.call("memory_session_summary", summary="Planned the bakery job. Next: pick shifts.")
        self.assertEqual((r["title"][:9], r["space"]), ("Session: ", "projects"))
        again = self.call("memory_session_summary", summary="Planned the bakery job and shifts.")
        self.assertEqual(again["id"], r["id"])
        listing = self.call("memory_sessions")
        self.assertRegex(listing, r"#\d+ \w{3} \d+ \d\d:\d\d \[moonstem\]")
        self.assertIn("2 new/1 edited", listing)
        sid = listing.split()[0].lstrip("#")
        detail = self.call("memory_session_get", ref=sid)
        self.assertIn("Summary: Planned the bakery job and shifts.", detail)
        self.assertIn("Bakery job [id:", detail)
        self.assertNotIn("automatic summary", detail)
        self.assertEqual(self.call("memory_sessions", project="nope"), "(no sessions recorded yet)")
        self.assertIn("moonstem", self.call("memory_sessions", project="moonstem"))

    def test_session_get_shows_fallback_and_related(self):
        v = self.srv._vault
        a = v.remember("Shared note", "x")
        v.db.execute("DELETE FROM sessions")
        one = S.ensure(v.db, "s-one", project="moonstem", title="First", started=NOW - 5 * DAY, ended=NOW - 5 * DAY + 60)
        two = S.ensure(v.db, "s-two", project="moonstem", title="Second", started=NOW - 4 * DAY, ended=NOW - 4 * DAY + 60)
        S.add_events(v.db, one, [(a.id, S.EDITED)], NOW - 5 * DAY)
        S.add_events(v.db, two, [(a.id, S.EDITED)], NOW - 4 * DAY)
        v.db.execute("UPDATE sessions SET summary = 'First. Asked: do it.' WHERE id = ?", (one,))
        v.db.commit()
        detail = self.call("memory_session_get", ref="s-one")
        self.assertIn("Summary: First. Asked: do it.", detail)
        self.assertIn("(automatic summary: no written one yet)", detail)
        self.assertRegex(detail, r"Related sessions:\n- #\d+ .*\[moonstem\] Second: 1 shared note\(s\)")
        from mcp.server.mcpserver.exceptions import ToolError
        with self.assertRaises(ToolError):
            self.call("memory_session_get", ref="does-not-exist")

    def test_tool_annotations(self):
        tools = {t.name: t for t in asyncio.run(self.srv.server.list_tools())}
        self.assertTrue(tools["memory_sessions"].annotations.read_only_hint)
        self.assertTrue(tools["memory_session_get"].annotations.read_only_hint)
        self.assertFalse(tools["memory_session_summary"].annotations.read_only_hint)
        self.assertIn("memory_session_summary", self.srv.MANUAL)
        self.assertIn("thanks", self.srv.MANUAL)


class InstallEndHookTest(unittest.TestCase):
    CMD = f'"py" {END_MARK}'

    def test_add_is_idempotent_with_its_own_timeout_and_no_matcher(self):
        s = {}
        self.assertTrue(add_hook(s, self.CMD, "SessionEnd", END_MARK, timeout=5))
        self.assertFalse(add_hook(s, self.CMD, "SessionEnd", END_MARK, timeout=5))
        group = s["hooks"]["SessionEnd"][0]
        self.assertNotIn("matcher", group)
        self.assertEqual(group["hooks"][0]["timeout"], 5)
        self.assertTrue(add_hook(s, f'"newpy" {END_MARK}', "SessionEnd", END_MARK, timeout=5))   # python moved
        self.assertEqual(len(s["hooks"]["SessionEnd"]), 1)
        self.assertEqual(s["hooks"]["SessionEnd"][0]["hooks"][0]["command"], f'"newpy" {END_MARK}')

    def test_default_timeout_is_unchanged_for_the_other_hooks(self):
        s = {}
        add_hook(s, f'"py" {STOP_MARK}', "Stop", STOP_MARK)
        self.assertEqual(s["hooks"]["Stop"][0]["hooks"][0]["timeout"], 10)

    def test_marks_do_not_collide(self):
        for a, b in ((END_MARK, STOP_MARK), (END_MARK, HOOK_MARK), (STOP_MARK, HOOK_MARK)):
            self.assertNotIn(a, f'"py" {b}')
            self.assertNotIn(b, f'"py" {a}')

    def test_remove_only_ours_and_keeps_other_session_end_hooks(self):
        s = {"hooks": {"SessionEnd": [{"hooks": [{"type": "command", "command": "other-tool end", "timeout": 10}]}],
                       "Stop": [{"hooks": [{"type": "command", "command": f'"py" {STOP_MARK}'}]}]}}
        add_hook(s, self.CMD, "SessionEnd", END_MARK, timeout=5)
        self.assertTrue(remove_hook(s, "SessionEnd", END_MARK))
        self.assertEqual(s["hooks"]["SessionEnd"][0]["hooks"][0]["command"], "other-tool end")
        self.assertEqual(len(s["hooks"]["SessionEnd"]), 1)
        self.assertIn("Stop", s["hooks"])                                              # untouched
        self.assertFalse(remove_hook(s, "SessionEnd", END_MARK))
        add_hook(s2 := {}, self.CMD, "SessionEnd", END_MARK, timeout=5)
        self.assertTrue(remove_hook(s2, "SessionEnd", END_MARK))
        self.assertNotIn("SessionEnd", s2["hooks"])                                    # our own empty group is dropped

    def test_installer_registers_and_removes_it(self):
        from moonstem import daemon, desktop, install, opencode, semantic
        other = {"hooks": {"SessionEnd": [{"hooks": [{"type": "command", "command": "other-tool end", "timeout": 10}]}],
                           "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "otherapp-hook", "timeout": 10}]}]},
                 "theme": "dark"}
        ok = subprocess.CompletedProcess([], 0, "", "")
        with tempfile.TemporaryDirectory() as home:
            settings = Path(home) / ".claude" / "settings.json"
            settings.parent.mkdir()
            settings.write_text(json.dumps(other), encoding="utf-8")
            with mock.patch.object(install, "settings_path", return_value=settings), \
                    mock.patch.object(install, "_claude", return_value=ok), \
                    mock.patch.object(semantic, "numpy_available", return_value=False), \
                    mock.patch.object(daemon, "start_in_background"), mock.patch.object(daemon, "stop", return_value=False), \
                    mock.patch.object(opencode, "install"), mock.patch.object(opencode, "uninstall"), \
                    mock.patch.object(desktop, "install"), mock.patch.object(desktop, "uninstall"), \
                    mock.patch("builtins.print"):
                self.assertEqual(install.main(["install"]), 0)
                got = json.loads(settings.read_text(encoding="utf-8"))
                ends = [h for g in got["hooks"]["SessionEnd"] for h in g["hooks"]]
                mine = [h for h in ends if END_MARK in h["command"]]
                self.assertEqual(len(mine), 1)
                self.assertEqual(mine[0]["timeout"], 5)
                self.assertIn("other-tool end", [h["command"] for h in ends])
                self.assertIn("Stop", got["hooks"])
                self.assertEqual(install.main(["install"]), 0)                               # twice: still one
                again = json.loads(settings.read_text(encoding="utf-8"))
                self.assertEqual(sum(END_MARK in h["command"] for g in again["hooks"]["SessionEnd"] for h in g["hooks"]), 1)
                self.assertEqual(install.main(["uninstall"]), 0)
                gone = json.loads(settings.read_text(encoding="utf-8"))
                self.assertEqual(gone["hooks"]["SessionEnd"], other["hooks"]["SessionEnd"])
                self.assertEqual(gone["hooks"]["UserPromptSubmit"], other["hooks"]["UserPromptSubmit"])
                self.assertNotIn("Stop", gone["hooks"])
                self.assertEqual(gone["theme"], "dark")


if __name__ == "__main__":
    unittest.main()
