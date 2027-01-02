"""Faithfulness Journal: services/faithfulness.py (scores, read-once scans,
tagging, answers), the connector's six tools, and the /gc-admin/praise and
/gc-admin/faithfulness pages. The database is mocked throughout."""
import json
import os
import unittest
from contextlib import contextmanager
from datetime import date, timedelta
from unittest.mock import patch

import mfa_stub
from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services import faithfulness as faith
from services import mcp_server

TODAY = date(2026, 12, 5)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


def desire(id_, kind="life", override=None, status="praying", title=None):
    return {"id": id_, "title": title or f"Desire {id_}", "kind": kind, "want_override": override,
            "status": status, "answered_at": None}


def mention(desire_id, days_ago, intensity=2, source="morning", ref=0):
    return {"desire_id": desire_id, "mention_date": TODAY - timedelta(days=days_ago), "source": source,
            "source_ref": ref, "intensity": intensity}


class FakeCursor:
    """Records every statement; fetchone answers by the start of the last SQL."""

    def __init__(self, answers=None, lastrowid=99):
        self.answers = answers or {}
        self.calls = []
        self.lastrowid = lastrowid
        self.rowcount = 1

    def execute(self, sql, params=()):
        self.calls.append((" ".join(sql.split()), params))

    def fetchone(self):
        last = self.calls[-1][0]
        for start, value in self.answers.items():
            if last.startswith(start):
                return value(self.calls[-1][1]) if callable(value) else value
        return None

    def fetchall(self):
        return []

    def sql(self, start):
        return [c for c in self.calls if c[0].startswith(start)]


def fake_transaction(cursor):
    @contextmanager
    def run():
        yield cursor
    return run


# ---------- scores ----------

class ScoreTests(unittest.TestCase):
    def score(self, desires, mentions, answers=()):
        return faith.score_desires(desires, mentions, TODAY, answers)

    def test_more_mentions_score_higher(self):
        s = self.score([desire(1), desire(2)], [mention(1, 1), mention(1, 2), mention(1, 3), mention(2, 1)])
        self.assertGreater(s[1]["raw"], s[2]["raw"])
        self.assertEqual(s[1]["times_prayed"], 3)

    def test_recent_mentions_score_higher(self):
        s = self.score([desire(1), desire(2)], [mention(1, 1), mention(2, 200)])
        self.assertGreater(s[1]["raw"], s[2]["raw"])

    def test_half_life_is_45_days(self):
        s = self.score([desire(1)], [mention(1, 45, intensity=2)])
        self.assertAlmostEqual(s[1]["recent"], 1.0)

    def test_pleading_scores_higher_than_passing(self):
        s = self.score([desire(1), desire(2)], [mention(1, 3, intensity=3), mention(2, 3, intensity=1)])
        self.assertGreater(s[1]["raw"], s[2]["raw"])
        self.assertEqual(s[1]["auto_want"], 5)

    def test_override_wins_and_reset_returns_to_automatic(self):
        mentions = [mention(1, 1, 3), mention(2, 1, 1)]
        s = self.score([desire(1), desire(2, override=5)], mentions)
        self.assertEqual(s[2]["want"], 5)
        self.assertLess(s[2]["auto_want"], 5)
        reset = self.score([desire(1), desire(2, override=None)], mentions)
        self.assertEqual(reset[2]["want"], reset[2]["auto_want"])

    def test_empty_data_does_not_crash(self):
        self.assertEqual(self.score([], []), {})
        s = self.score([desire(1)], [])
        self.assertEqual((s[1]["raw"], s[1]["want"], s[1]["first_prayed"]), (0, 1, None))

    def test_only_prayers_count_toward_the_want_level(self):
        s = self.score([desire(1)], [mention(1, 1, source="grateful"), mention(1, 1, source="praise", ref=4)])
        self.assertEqual((s[1]["times_prayed"], s[1]["raw"]), (0, 0))

    def test_answers_are_counted(self):
        s = self.score([desire(1, "daily")], [], [{"desire_id": 1, "is_particular": 1}, {"desire_id": 1, "is_particular": 0}])
        self.assertEqual((s[1]["times_answered"], s[1]["particular_answers"]), (2, 1))

    def test_first_and_last_prayed(self):
        s = self.score([desire(1)], [mention(1, 30), mention(1, 2), mention(1, 10)])
        self.assertEqual((s[1]["first_prayed"], s[1]["last_prayed"]), (TODAY - timedelta(30), TODAY - timedelta(2)))


class ConnectionTests(unittest.TestCase):
    def test_three_shared_texts_make_a_connection_with_two_per_desire_at_most(self):
        mentions = []
        for days in range(3):
            for d in (1, 2, 3, 4):
                mentions.append(mention(d, days))
        mentions += [mention(1, 9), mention(2, 9)]  # 1+2 are the strongest pair
        conns = faith.connections(mentions)
        self.assertIn({"a": 1, "b": 2, "count": 4}, conns)
        for d in (1, 2, 3, 4):
            self.assertLessEqual(sum(1 for c in conns if d in (c["a"], c["b"])), 2)

    def test_two_shared_texts_are_not_enough(self):
        self.assertEqual(faith.connections([mention(1, 1), mention(2, 1), mention(1, 2), mention(2, 2)]), [])


# ---------- read-once scans ----------

class ScanTests(unittest.TestCase):
    TEXTS = [(TODAY - timedelta(2), "morning", 0, "Lord, please a husband"),
             (TODAY - timedelta(1), "grateful", 0, "Thank you for rest"),
             (TODAY, "praise", 7, "God gave me the job!")]

    def test_unread_text_is_handed_out_oldest_first(self):
        items, waiting = faith.pending_items(self.TEXTS, {}, 10)
        self.assertEqual(waiting, 3)
        self.assertEqual([i["source"] for i in items], ["morning", "grateful", "praise"])
        self.assertEqual(items[2], {"date": TODAY.isoformat(), "source": "praise", "praise_report_id": 7,
                                    "text": "God gave me the job!"})

    def test_after_tagging_it_is_not_handed_out_until_edited(self):
        day = TODAY - timedelta(2)
        cursor = FakeCursor({"SELECT morning_prayer_note": {"text": "Lord, please a husband"},
                             "SELECT id, title, status FROM heart_desires WHERE id": {"id": 3, "title": "D", "status": "praying"}})
        with patch("services.faithfulness.transaction", fake_transaction(cursor)):
            faith.tag_item(day, "morning", 0, [{"desire_id": 3, "intensity": 3}])
        scan = cursor.sql("INSERT INTO desire_scans")[0][1]
        scans = {(scan[0], scan[1], scan[2]): scan[3]}
        _, waiting = faith.pending_items(self.TEXTS, scans, 10)
        self.assertEqual(waiting, 2)
        edited = [(day, "morning", 0, "Lord, please a husband. Amen")] + self.TEXTS[1:]
        items, waiting = faith.pending_items(edited, scans, 10)
        self.assertEqual((waiting, items[0]["source"]), (3, "morning"))

    def test_limit_and_byte_cap(self):
        items, waiting = faith.pending_items(self.TEXTS, {}, 2)
        self.assertEqual((len(items), waiting), (2, 3))
        big = [(TODAY, "morning", 0, "x" * 9000), (TODAY, "evening", 0, "y" * 9000)]
        items, _ = faith.pending_items(big, {}, 10, max_bytes=15000)
        self.assertEqual(len(items), 1)
        items, _ = faith.pending_items([(TODAY, "morning", 0, "z" * 20000)], {}, 10, max_bytes=15000)
        self.assertEqual(len(items), 1)  # a long prayer never blocks the queue

    def test_waiting_count_uses_hashes(self):
        texts = [(TODAY, "morning", 0, "Amen")]
        with patch("services.faithfulness._all_texts", return_value=texts), \
             patch("services.faithfulness._scans", return_value={(TODAY, "morning", 0): faith.text_hash("Amen")}):
            self.assertEqual(faith.waiting_count(), 0)
        with patch("services.faithfulness._all_texts", return_value=texts), \
             patch("services.faithfulness._scans", return_value={}):
            self.assertEqual(faith.waiting_count(), 1)


# ---------- tagging ----------

class TagItemTests(unittest.TestCase):
    def tag(self, mentions, answers=None, source="morning", ref=0):
        base = {"SELECT morning_prayer_note": {"text": "Lord, keep me safe"},
                "SELECT body, report_date FROM praise_reports": {"body": "Praise!", "report_date": TODAY}}
        base.update(answers or {})
        cursor = FakeCursor(base)
        with patch("services.faithfulness.transaction", fake_transaction(cursor)):
            return faith.tag_item(TODAY, source, ref, mentions), cursor

    def test_replaces_instead_of_adding(self):
        exists = {"SELECT id, title, status FROM heart_desires WHERE id": {"id": 4, "title": "D", "status": "praying"}}
        for _ in range(2):  # tagging the same text twice never double counts
            result, cursor = self.tag([{"desire_id": 4, "intensity": 2}], exists)
            statements = [c[0].split(" ")[0] + " " + c[0].split(" ")[2] for c in cursor.calls
                          if c[0].startswith(("DELETE", "INSERT"))]
            self.assertEqual(statements, ["DELETE desire_mentions", "INSERT desire_mentions", "INSERT desire_scans"])
            delete = cursor.sql("DELETE FROM desire_mentions")[0]
            self.assertIn("mention_date = %s AND source = %s AND source_ref = %s", delete[0])
            self.assertEqual(delete[1], (TODAY, "morning", 0))
        self.assertEqual(result["mentions"], [{"desire_id": 4, "intensity": 2}])

    def test_same_desire_twice_keeps_the_strongest(self):
        result, cursor = self.tag([{"desire_id": 4, "intensity": 1}, {"desire_id": 4, "intensity": 3}],
                                  {"SELECT id, title, status FROM heart_desires WHERE id": {"id": 4, "title": "D", "status": "praying"}})
        self.assertEqual(len(cursor.sql("INSERT INTO desire_mentions")), 1)
        self.assertEqual(result["mentions"], [{"desire_id": 4, "intensity": 3}])

    def test_new_title_reuses_existing_case_insensitively(self):
        result, cursor = self.tag([{"new_title": "  green   CARD ", "kind": "life", "intensity": 3}],
                                  {"SELECT id FROM heart_desires WHERE LOWER(title)": {"id": 8}})
        lookup = cursor.sql("SELECT id FROM heart_desires WHERE LOWER(title) = LOWER(%s)")[0]
        self.assertEqual(lookup[1], ("green CARD",))
        self.assertEqual(cursor.sql("INSERT INTO heart_desires"), [])
        self.assertEqual(result["mentions"], [{"desire_id": 8, "intensity": 3}])
        self.assertEqual(result["new_desire_ids"], [])

    def test_new_title_creates_a_desire(self):
        result, cursor = self.tag([{"new_title": "Keep me safe today", "kind": "daily"}])
        insert = cursor.sql("INSERT INTO heart_desires")[0]
        self.assertEqual(insert[1][:2], ("Keep me safe today", "daily"))
        self.assertEqual(result["new_desire_ids"], [99])
        self.assertEqual(result["mentions"], [{"desire_id": 99, "intensity": 2}])  # default intensity

    def test_empty_list_means_read_nothing_in_it(self):
        _, cursor = self.tag([])
        self.assertEqual(cursor.sql("INSERT INTO desire_mentions"), [])
        self.assertEqual(len(cursor.sql("INSERT INTO desire_scans")), 1)

    def test_scan_hash_is_of_the_text_as_it_is_now(self):
        _, cursor = self.tag([])
        self.assertEqual(cursor.sql("INSERT INTO desire_scans")[0][1][3], faith.text_hash("Lord, keep me safe"))

    def test_bad_input(self):
        with self.assertRaises(faith.FaithError):
            self.tag([{"desire_id": 4, "intensity": 4}])
        with self.assertRaises(faith.FaithError):
            self.tag([{"desire_id": 5}])  # unknown desire
        with self.assertRaises(faith.FaithError):
            self.tag([{"intensity": 2}])
        with self.assertRaises(faith.FaithError):
            self.tag([{"desire_id": 1}] * 16)
        with self.assertRaises(faith.FaithError):
            self.tag([], {"SELECT morning_prayer_note": {"text": "   "}})  # nothing to tag
        with self.assertRaises(faith.FaithError):
            self.tag([], source="praise", ref=None)

    def test_praise_report_must_be_from_that_day(self):
        with self.assertRaises(faith.FaithError):
            self.tag([], {"SELECT body, report_date FROM praise_reports":
                          {"body": "x", "report_date": TODAY - timedelta(1)}}, source="praise", ref=3)

    def test_only_reads_the_text_never_writes_daily_checkins(self):
        _, cursor = self.tag([])
        for sql, _ in cursor.calls:
            self.assertFalse(sql.startswith(("UPDATE daily_checkins", "INSERT INTO daily_checkins")))


# ---------- answers ----------

class LinkAnswerTests(unittest.TestCase):
    def link(self, kind, particular=None, source="praise"):
        cursor = FakeCursor()
        with patch("services.faithfulness.get_desire", return_value=desire(2, kind)), \
             patch("services.faithfulness.get_praise_report", return_value={"id": 6, "report_date": TODAY}), \
             patch("services.faithfulness.text_for", return_value="Grateful for the visa"), \
             patch("services.faithfulness.transaction", fake_transaction(cursor)):
            result = faith.link_answer(2, TODAY, source, 6, particular)
        return result, cursor

    def test_life_desire_becomes_answered_and_particular_by_default(self):
        result, cursor = self.link("life")
        self.assertTrue(result["particular"])
        self.assertEqual(result["status"], "answered")
        self.assertEqual(cursor.sql("INSERT INTO desire_answers")[0][1][4], 1)
        update = cursor.sql("UPDATE heart_desires")[0][0]
        self.assertIn("status = 'answered'", update)
        self.assertIn("answered_at = LEAST(", update)

    def test_daily_ask_stays_praying_and_ordinary_by_default(self):
        result, cursor = self.link("daily")
        self.assertFalse(result["particular"])
        self.assertEqual(result["status"], "praying")
        self.assertEqual(cursor.sql("UPDATE heart_desires"), [])
        self.assertEqual(cursor.sql("INSERT INTO desire_answers")[0][1][4], 0)

    def test_daily_ask_particular_is_respected(self):
        result, cursor = self.link("daily", particular=True)
        self.assertTrue(result["particular"])
        self.assertEqual(cursor.sql("INSERT INTO desire_answers")[0][1][4], 1)

    def test_grateful_answer_uses_ref_zero(self):
        _, cursor = self.link("daily", source="grateful")
        self.assertEqual(cursor.sql("INSERT INTO desire_answers")[0][1][2:4], ("grateful", 0))

    def test_unknown_desire_or_report(self):
        with patch("services.faithfulness.get_desire", return_value=None):
            with self.assertRaises(faith.FaithError):
                faith.link_answer(9, TODAY, "praise", 6)
        with patch("services.faithfulness.get_desire", return_value=desire(2)), \
             patch("services.faithfulness.get_praise_report", return_value=None):
            with self.assertRaises(faith.FaithError):
                faith.link_answer(2, TODAY, "praise", 6)
        with self.assertRaises(faith.FaithError):
            faith.link_answer(2, TODAY, "morning", 0)

    def test_unlinking_the_only_answer_puts_a_life_desire_back_to_praying(self):
        cursor = FakeCursor()
        with patch("services.faithfulness.query_one", return_value={"desire_id": 2}), \
             patch("services.faithfulness.transaction", fake_transaction(cursor)):
            self.assertTrue(faith.unlink_answer(11))
        self.assertEqual(cursor.sql("DELETE FROM desire_answers")[0][1], (11,))
        reopen = cursor.sql("UPDATE heart_desires")[0][0]
        self.assertIn("status = 'praying', answered_at = NULL", reopen)
        self.assertIn("kind = 'life'", reopen)
        self.assertIn("NOT EXISTS (SELECT 1 FROM desire_answers WHERE desire_id = %s)", reopen)


class UpdateDesireTests(unittest.TestCase):
    def update(self, row, **kwargs):
        with patch("services.faithfulness.get_desire", side_effect=[row, row]), \
             patch("services.faithfulness.query_one", return_value=None), \
             patch("services.faithfulness.execute") as execute:
            faith.update_desire(row["id"], TODAY, **kwargs)
        return execute

    def test_back_to_automatic(self):
        execute = self.update(desire(1, override=4), want_override=None)
        sql, params = execute.call_args[0]
        self.assertIn("want_override = %s", sql)
        self.assertIsNone(params[0])

    def test_answered_sets_answered_at_and_praying_clears_it(self):
        sql, params = self.update(desire(1), status="answered").call_args[0]
        self.assertIn("answered_at = %s", sql)
        self.assertIn(TODAY, params)
        row = dict(desire(1, status="answered"), answered_at=TODAY)
        sql, _ = self.update(row, status="praying").call_args[0]
        self.assertIn("answered_at = NULL", sql)

    def test_daily_ask_cannot_be_answered(self):
        with self.assertRaises(faith.FaithError):
            self.update(desire(1, "daily"), status="answered")

    def test_bad_want_level(self):
        with self.assertRaises(faith.FaithError):
            self.update(desire(1), want_override=6)


# ---------- connector tools ----------

def rpc(name, args):
    return mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": name, "arguments": args}}, lambda: TODAY)["result"]


COMPACT = [{"id": 1, "title": "A husband", "kind": "life", "status": "praying", "want": 5,
            "times_prayed": 12, "last_prayed": "2026-12-04", "times_answered": 0}]


@patch("services.mcp_server.faithfulness.compact_list", return_value=COMPACT)
class ConnectorToolTests(unittest.TestCase):
    def test_version_and_instructions(self, _):
        self.assertEqual(mcp_server.SERVER_VERSION, "1.9.0")
        self.assertIn("Faithfulness Journal", mcp_server.INSTRUCTIONS)
        self.assertIn("call link_answer only after she says yes", mcp_server.INSTRUCTIONS)

    def test_list_desires_is_compact(self, compact):
        out = mcp_server.call_tool("list_desires", {}, TODAY)
        compact.assert_called_once_with(TODAY, include_answered=False)
        self.assertEqual(set(out["desires"][0]), {"id", "title", "kind", "status", "want", "times_prayed",
                                                  "last_prayed", "times_answered"})

    @patch("services.mcp_server.faithfulness.tag_item",
           return_value={"date": "2026-12-04", "source": "morning", "mentions": [], "new_desire_ids": []})
    def test_tag_desires(self, tag, _):
        mentions = [{"desire_id": 1, "intensity": 3}, {"new_title": "Green card", "kind": "life", "intensity": 2}]
        out = mcp_server.call_tool("tag_desires", {"date": "2026-12-04", "source": "morning", "mentions": mentions}, TODAY)
        tag.assert_called_once_with(date(2026, 12, 4), "morning", 0, mentions)
        self.assertTrue(out["saved"])
        self.assertEqual(out["desires"], COMPACT)

    @patch("services.mcp_server.faithfulness.unscanned_items",
           return_value=([{"date": "2026-11-01", "source": "grateful", "praise_report_id": None, "text": "Rest"}], 31))
    def test_get_unscanned(self, unscanned, _):
        out = mcp_server.call_tool("get_unscanned", {}, TODAY)
        unscanned.assert_called_once_with(10)
        self.assertEqual(out["remaining"], 30)
        self.assertEqual(out["items"][0]["text"], "Rest")
        self.assertTrue(rpc("get_unscanned", {"limit": 26})["isError"])

    @patch("services.mcp_server.faithfulness.save_day_praise", return_value=(12, True))
    def test_save_praise_report_word_for_word(self, add, compact):
        spoken = "Lord, um, salamat po, salamat po "
        out = mcp_server.call_tool("save_praise_report", {"text": spoken}, TODAY)
        add.assert_called_once_with(TODAY, spoken, created_by="duet")
        compact.assert_called_with(TODAY, only_praying=True)
        self.assertEqual((out["praise_report_id"], out["praying_for"]), (12, COMPACT))
        self.assertTrue(out["added_below_existing"])
        description = next(t for t in mcp_server.TOOLS if t["name"] == "save_praise_report")["description"]
        self.assertIn("one praise report per day", description)

    @patch("services.mcp_server.faithfulness.link_answer", return_value={"desire_id": 1, "particular": True})
    def test_link_answer(self, link, _):
        out = mcp_server.call_tool("link_answer", {"desire_id": 1, "source": "praise", "praise_report_id": 12}, TODAY)
        link.assert_called_once_with(1, TODAY, "praise", 12, None, None, created_by="duet")
        self.assertTrue(out["saved"])
        description = next(t for t in mcp_server.TOOLS if t["name"] == "link_answer")["description"]
        self.assertIn("ONLY call this after Glad said yes", description)

    @patch("services.mcp_server.faithfulness.update_desire", return_value={"title": "A husband"})
    def test_update_desire(self, update, _):
        mcp_server.call_tool("update_desire", {"desire_id": 1, "kind": "daily", "want_level": None}, TODAY)
        update.assert_called_once_with(1, TODAY, title=None, kind="daily", want_override=None, status=None)
        mcp_server.call_tool("update_desire", {"desire_id": 1, "status": "paused"}, TODAY)
        self.assertIs(update.call_args.kwargs["want_override"], faith.KEEP)

    @patch("services.mcp_server.faithfulness.merge_desires", return_value={"kept": 2, "merged": 1, "title": "Green card"})
    def test_merge(self, merge, _):
        out = mcp_server.call_tool("update_desire", {"desire_id": 1, "merge_into_id": 2}, TODAY)
        merge.assert_called_once_with(2, 1)
        self.assertEqual(out["merged_into"], 2)

    def test_bad_input_is_a_tool_error(self, _):
        self.assertTrue(rpc("tag_desires", {"date": "2026-12-06", "source": "morning", "mentions": []})["isError"])
        self.assertTrue(rpc("tag_desires", {"source": "morning", "mentions": [{"desire_id": 1, "intensity": 4}]})["isError"])
        self.assertTrue(rpc("tag_desires", {"source": "praise", "mentions": []})["isError"])
        self.assertTrue(rpc("save_praise_report", {"text": "  "})["isError"])
        self.assertTrue(rpc("save_praise_report", {"text": "x", "date": "2027-01-01"})["isError"])
        self.assertTrue(rpc("link_answer", {"desire_id": "one", "source": "praise"})["isError"])
        with patch("services.faithfulness.get_desire", return_value=None):
            self.assertTrue(rpc("link_answer", {"desire_id": 77, "source": "grateful"})["isError"])
        with patch("services.faithfulness.get_desire", return_value=None):
            self.assertTrue(rpc("update_desire", {"desire_id": 77, "status": "paused"})["isError"])

    def test_no_tool_can_delete_a_praise_report_or_desire(self, _):
        names = [t["name"] for t in mcp_server.TOOLS]
        self.assertFalse(any("delete" in n or "remove" in n for n in names))
        reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "delete_praise_report", "arguments": {"id": 1}}}, lambda: TODAY)
        self.assertEqual(reply["error"]["code"], -32602)
        with open(os.path.join(ROOT, "services", "mcp_server.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("delete_praise_report", source)
        self.assertNotIn("delete_desire", source)

    @patch("services.mcp_server.devotion.save_prayer", return_value={"saved": True, "added": False})
    def test_save_prayer_hints_to_tag(self, save, _):
        out = mcp_server.call_tool("save_prayer", {"part": "morning", "prayer_text": "Lord"}, TODAY)
        save.assert_called_once_with(TODAY, "morning", "Lord", "ask")  # unchanged behaviour
        self.assertEqual(out["next_step"], "Call tag_desires for this prayer (date 2026-12-05, source morning).")


# ---------- pages ----------

DATA = {"today": "2026-12-05", "desires": [
    {"id": 1, "title": "A husband", "kind": "life", "status": "praying", "want": 5, "auto_want": 5,
     "want_override": None, "raw": 1.0, "times_prayed": 42, "first_prayed": "2025-03-02", "last_prayed": "2026-12-04",
     "times_answered": 0, "particular_answers": 0, "answered_at": None}],
    "answered": [], "connections": [], "particular_answers": [], "praise": [], "waiting": 12}


class PageTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        self.client.set_cookie(CSRF_COOKIE_NAME, "test-csrf")
        for target, value in (("local_today", TODAY), ("faith.journal_data", DATA),
                              ("faith.reports_for_day", [{"id": 6, "body": "God gave me the job!", "answers": [
                                  {"id": 3, "desire_id": 1, "source_ref": 6, "is_particular": 1, "title": "A new job",
                                   "kind": "life"}]}]),
                              ("faith.text_for", "Grateful for rest"), ("faith.compact_list", [])):
            patcher = patch(f"blueprints.admin.faithfulness.{target}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_signed_out_redirects(self):
        for path in ("/gc-admin/praise", "/gc-admin/faithfulness", "/gc-admin/faithfulness/desire/1.json"):
            self.assertEqual(self.app.test_client().get(path).status_code, 302, path)

    def test_praise_page(self):
        body = self.client.get("/gc-admin/praise").get_data(as_text=True)
        self.assertIn("Remember what the Lord has done.", body)
        self.assertIn("What did God do?", body)
        self.assertIn("God gave me the job!", body)
        self.assertIn("A new job", body)                  # gold chip
        self.assertIn("This answers a prayer…", body)
        self.assertIn("Grateful for rest", body)
        self.assertIn('href="/gc-admin/emotions"', body)
        self.assertIn('class="admin-back" href="/gc-admin/me"', body)
        self.assertNotIn("confirm(", body)               # delete confirms on the page

    def test_faithfulness_page_has_its_data_and_scripts(self):
        body = self.client.get("/gc-admin/faithfulness").get_data(as_text=True)
        self.assertIn('<script type="application/json" id="faithData">', body)
        data = json.loads(body.split('id="faithData">')[1].split("</script>")[0])
        self.assertEqual(data["desires"][0]["title"], "A husband")
        self.assertIn("d3@7.9.0/dist/d3.min.js", body)
        self.assertIn("gsap/3.12.5/gsap.min.js", body)
        self.assertIn("js/faithfulness.js", body)
        self.assertIn('id="faithWaitingCount">12</span> new entries are waiting', body)
        self.assertIn("Great is Thy faithfulness", body)
        self.assertIn('class="faith-list-row" data-id="1"', body)  # list view without JS

    def test_reduced_motion_css_and_no_admin_urls_in_static_files(self):
        with open(os.path.join(ROOT, "static", "css", "admin.css"), encoding="utf-8") as f:
            css = f.read().split("/* Faithfulness Journal")[1]
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        with open(os.path.join(ROOT, "static", "js", "faithfulness.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotIn("gc-admin", js)
        self.assertIn("prefers-reduced-motion", js)

    def test_every_post_needs_csrf(self):
        for path, data in (("/gc-admin/praise", {"action": "add", "body": "Praise!"}),
                           ("/gc-admin/faithfulness/desire/1", {"action": "update", "want": "3"})):
            self.assertEqual(self.client.post(path, data=data).status_code, 400, path)

    def test_add_edit_delete_link_praise_report(self):
        with patch("blueprints.admin.faithfulness.faith.add_praise_report") as add:
            resp = self.client.post("/gc-admin/praise", data={"csrf_token": "test-csrf", "action": "add",
                                                               "body": "  He did it  ", "report_date": "2026-12-04"})
        add.assert_called_once_with(date(2026, 12, 4), "  He did it  ")  # word for word
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/praise?date=2026-12-04"))
        with patch("blueprints.admin.faithfulness.faith.update_praise_report", return_value=True) as upd:
            resp = self.client.post("/gc-admin/praise", headers={"X-Requested-With": "fetch"},
                                    data={"csrf_token": "test-csrf", "action": "edit", "report_id": "6", "body": "New"})
        upd.assert_called_once_with(6, "New")
        self.assertEqual(resp.get_json(), {"ok": True, "error": None, "id": None})
        with patch("blueprints.admin.faithfulness.faith.delete_praise_report", return_value=True) as delete:
            self.client.post("/gc-admin/praise", data={"csrf_token": "test-csrf", "action": "delete", "report_id": "6"})
        delete.assert_called_once_with(6)
        with patch("blueprints.admin.faithfulness.faith.get_praise_report", return_value={"id": 6}), \
             patch("blueprints.admin.faithfulness.faith.link_answer") as link:
            self.client.post("/gc-admin/praise", data={"csrf_token": "test-csrf", "action": "link", "report_id": "6",
                                                        "desire_id": "1", "report_date": "2026-12-05"})
        link.assert_called_once_with(1, TODAY, "praise", 6, None)

    def test_desire_json_and_update(self):
        story = {"desire": DATA["desires"][0], "events": [
            {"type": "prayer", "date": "2026-12-04", "source": "evening", "praise_report_id": None, "intensity": 3}]}
        with patch("blueprints.admin.faithfulness.faith.desire_timeline", return_value=story):
            out = self.client.get("/gc-admin/faithfulness/desire/1.json").get_json()
        self.assertEqual(out["events"][0]["icon"], "🌙")
        self.assertEqual(out["events"][0]["url"], "/gc-admin/prayer?date=2026-12-04")
        with patch("blueprints.admin.faithfulness.faith.desire_timeline", return_value=story), \
             patch("blueprints.admin.faithfulness.faith.update_desire", return_value={"id": 1}) as upd:
            resp = self.client.post("/gc-admin/faithfulness/desire/1", headers={"X-Requested-With": "fetch"},
                                    data={"csrf_token": "test-csrf", "action": "update", "want": "auto"})
        upd.assert_called_once_with(1, TODAY, want_override=None)
        self.assertTrue(resp.get_json()["ok"])
        self.assertEqual(resp.get_json()["data"]["waiting"], 12)

    def test_menu_has_both_pages_after_devotions(self):
        body = self.client.get("/gc-admin/praise").get_data(as_text=True)
        nav = body.split('data-nav-group="faith"')[1].split("</details>")[0]
        self.assertLess(nav.index("Devotions"), nav.index("Praise report"))
        self.assertLess(nav.index("Praise report"), nav.index("His Promises"))
        self.assertIn('data-lucide="orbit"', nav)


class ReminderTests(unittest.TestCase):
    def test_praise_report_is_on_the_schedule_and_skipped_once_written(self):
        from services import reminders
        self.assertIn("praise_report", reminders.defaults()["reminders"])
        keys = [r[0] for r in reminders.REMINDERS]
        self.assertEqual(keys.index("praise_report"), keys.index("evening_prayer") + 1)
        self.assertFalse(reminders.is_done("praise_report", {}, 1, 1, praise_count=0))
        self.assertTrue(reminders.is_done("praise_report", {}, 1, 1, praise_count=1))
        from datetime import datetime
        entry = {"night_prayer": 1, "learnings": "x"}
        due = reminders.due_timed(datetime(2026, 12, 5, 21, 20), reminders.defaults(), entry)
        self.assertEqual([d[0] for d in due], ["praise_report"])
        self.assertEqual(reminders.due_timed(datetime(2026, 12, 5, 21, 20), reminders.defaults(), entry, praise_count=2), [])


if __name__ == "__main__":
    unittest.main()


# ---------- closed doors, gratitude by voice ----------

class ClosedDoorTests(unittest.TestCase):
    def close(self, row, words="The company closed the role.  I'm at peace.", target=None, others=None):
        lookup = {row["id"]: row, **(others or {})}
        with patch("services.faithfulness.get_desire", side_effect=lambda i: lookup.get(i)), \
             patch("services.faithfulness.execute") as execute:
            result = faith.close_door(row["id"], TODAY, words, target)
        return result, execute

    def test_life_desire_closes_with_her_words_verbatim(self):
        words = "The company closed the role.  I'm at peace."
        result, execute = self.close(desire(1), words)
        sql, params = execute.call_args[0]
        self.assertIn("status = 'closed'", sql)
        self.assertEqual(params[:3], (TODAY, words, None))
        self.assertEqual(result["status"], "closed")

    def test_daily_ask_is_refused(self):
        with self.assertRaisesRegex(faith.FaithError, "pause"):
            self.close(desire(1, "daily"))

    def test_words_are_optional(self):
        for words in ("", "   ", None):
            _, execute = self.close(desire(1), words)
            self.assertIsNone(execute.call_args[0][1][1])

    def test_closed_words_can_be_edited_or_cleared_on_a_closed_door_only(self):
        with patch("services.faithfulness.get_desire", return_value=desire(1)):
            with self.assertRaises(faith.FaithError):
                faith.set_closed_words(1, "x")
        for words, stored in (("They chose  someone else.", "They chose  someone else."), ("  ", None)):
            with patch("services.faithfulness.get_desire", return_value=desire(1, status="closed")),                  patch("services.faithfulness.execute") as execute:
                faith.set_closed_words(1, words)
            self.assertEqual(execute.call_args[0][1][0], stored)

    def test_redirect_not_to_itself_or_a_missing_desire(self):
        with self.assertRaisesRegex(faith.FaithError, "itself"):
            self.close(desire(1), target=1)
        with self.assertRaisesRegex(faith.FaithError, "No desire"):
            self.close(desire(1), target=42)
        _, execute = self.close(desire(1), target=2, others={2: desire(2)})
        self.assertEqual(execute.call_args[0][1][2], 2)

    def test_set_redirect_only_on_a_closed_door_and_clears(self):
        with patch("services.faithfulness.get_desire", return_value=desire(1)):
            with self.assertRaises(faith.FaithError):
                faith.set_redirect(1, 2)
        with patch("services.faithfulness.get_desire", return_value=desire(1, status="closed")), \
             patch("services.faithfulness.execute") as execute:
            faith.set_redirect(1, None)
        self.assertIsNone(execute.call_args[0][1][0])

    def test_reopen_clears_the_closed_fields(self):
        row = dict(desire(1, status="closed"), closed_at=TODAY, closed_words="No.", redirected_to_id=2)
        execute = UpdateDesireTests.update(self, row, status="praying")
        sql = execute.call_args[0][0]
        for field in ("closed_at = NULL", "closed_words = NULL", "redirected_to_id = NULL"):
            self.assertIn(field, sql)

    def test_update_desire_never_closes_and_closed_cant_turn_daily(self):
        with self.assertRaisesRegex(faith.FaithError, "close_door"):
            UpdateDesireTests.update(self, desire(1), status="closed")
        with self.assertRaises(faith.FaithError):
            UpdateDesireTests.update(self, desire(1, status="closed"), kind="daily")

    def test_merge_points_redirects_at_the_kept_desire(self):
        cursor = FakeCursor()
        rows = {1: desire(1), 2: dict(desire(2, status="closed"), closed_at=TODAY, closed_words="No.", redirected_to_id=None)}
        with patch("services.faithfulness.get_desire", side_effect=lambda i: rows[i]), \
             patch("services.faithfulness.transaction", fake_transaction(cursor)):
            faith.merge_desires(1, 2)
        moved = cursor.sql("UPDATE heart_desires SET redirected_to_id = %s WHERE redirected_to_id = %s")
        self.assertEqual(moved[0][1], (1, 2))
        self.assertTrue(cursor.sql("UPDATE heart_desires SET redirected_to_id = NULL WHERE id = %s"))

    def test_compact_list_leaves_closed_doors_out_by_default(self):
        rows = [desire(1), dict(desire(2, status="closed"), redirected_to_id=1), desire(3, status="answered")]
        with patch("services.faithfulness._load", return_value=(rows, [], [])):
            ids = [d["id"] for d in faith.compact_list(TODAY)]
            everything = {d["id"]: d for d in faith.compact_list(TODAY, include_answered=True)}
        self.assertEqual(ids, [1])
        self.assertEqual(set(everything), {1, 2, 3})
        self.assertEqual(everything[1]["came_after_closed_door"], "Desire 2")


class SaveGratefulTests(unittest.TestCase):
    def save(self, existing, text="Rest, sunshine, and my sister", if_exists="ask"):
        cursor = FakeCursor({"SELECT grateful FROM daily_checkins": {"grateful": existing}})
        with patch("services.faithfulness.transaction", fake_transaction(cursor)):
            return faith.save_grateful(TODAY, text, if_exists), cursor

    def updates(self, cursor):
        return cursor.sql("UPDATE daily_checkins")

    def test_empty_box_saves_word_for_word_and_touches_only_grateful(self):
        text = "Rest,  sunshine, and um my sister"
        result, cursor = self.save(None, text)
        self.assertEqual(result, {"saved": True, "added": False})
        (sql, params), = self.updates(cursor)
        self.assertEqual(sql, "UPDATE daily_checkins SET grateful = %s, updated_at = %s WHERE checkin_date = %s")
        self.assertEqual(params[0], text)

    def test_filled_box_asks_first(self):
        result, cursor = self.save("Coffee")
        self.assertEqual(result, {"saved": False, "needs_choice": True, "existing": "Coffee"})
        self.assertEqual(self.updates(cursor), [])

    def test_replace_and_add(self):
        _, cursor = self.save("Coffee", "Rest", "replace")
        self.assertEqual(self.updates(cursor)[0][1][0], "Rest")
        result, cursor = self.save("Coffee", "Rest", "add")
        self.assertEqual(self.updates(cursor)[0][1][0], "Coffee\nRest")
        self.assertTrue(result["added"])


@patch("services.mcp_server.faithfulness.compact_list", return_value=COMPACT)
class NewConnectorToolTests(unittest.TestCase):
    def test_close_door_tool(self, _):
        with patch("services.mcp_server.faithfulness.close_door",
                   return_value={"desire_id": 1, "title": "A job", "status": "closed"}) as close:
            res = rpc("close_door", {"desire_id": 1, "words": "They chose someone else.", "date": "2026-12-04"})
        close.assert_called_once_with(1, date(2026, 12, 4), "They chose someone else.", None)
        self.assertFalse(res.get("isError"))

    def test_update_desire_refuses_closed(self, _):
        with patch("services.mcp_server.faithfulness.update_desire") as upd:
            res = rpc("update_desire", {"desire_id": 1, "status": "closed"})
        self.assertTrue(res["isError"])
        self.assertIn("close_door", res["content"][0]["text"])
        upd.assert_not_called()

    def test_update_desire_sets_or_clears_redirect(self, _):
        with patch("services.mcp_server.faithfulness.update_desire", return_value={"id": 1}), \
             patch("services.mcp_server.faithfulness.set_redirect") as redirect:
            rpc("update_desire", {"desire_id": 1, "redirected_to_id": None})
        redirect.assert_called_once_with(1, None)

    def test_save_grateful_tool(self, _):
        with patch("services.mcp_server.faithfulness.save_grateful",
                   return_value={"saved": False, "needs_choice": True, "existing": "Coffee"}) as save:
            res = json.loads(rpc("save_grateful", {"text": "Rest"})["content"][0]["text"])
        save.assert_called_once_with(TODAY, "Rest", "ask")
        self.assertTrue(res["needs_choice"])
        self.assertEqual(res["existing_grateful_list"], "Coffee")
        with patch("services.mcp_server.faithfulness.save_grateful", return_value={"saved": True, "added": True}) as save:
            res = json.loads(rpc("save_grateful", {"text": "Rest", "if_exists": "add"})["content"][0]["text"])
        save.assert_called_once_with(TODAY, "Rest", "add")
        self.assertIn("tag_desires (source grateful", res["next_step"])

    def test_praise_vs_grateful_rule_is_in_both_tools_and_instructions(self, _):
        tools = {t["name"]: t for t in mcp_server.TOOLS}
        for text in (mcp_server.INSTRUCTIONS, tools["save_grateful"]["description"],
                     tools["save_praise_report"]["description"]):
            self.assertIn("Should I save that as a praise report or in today's grateful list?", text)
        self.assertNotIn("closed", tools["update_desire"]["inputSchema"]["properties"]["status"]["enum"])

    def test_evening_prayer_next_step_asks_about_praise(self, _):
        with patch("services.mcp_server.devotion.save_prayer", return_value={"saved": True, "added": False}):
            evening = json.loads(rpc("save_prayer", {"part": "evening", "prayer_text": "Thank you Lord"})["content"][0]["text"])
            morning = json.loads(rpc("save_prayer", {"part": "morning", "prayer_text": "Lead me"})["content"][0]["text"])
        self.assertIn("Any praise report or something you're grateful for today?", evening["next_step"])
        self.assertNotIn("praise report", morning["next_step"])


class ClosedDoorPageTests(PageTests):
    def test_close_and_redirect_need_csrf(self):
        for fields in ({"action": "close", "words": "No.", "date": "2026-12-01"},
                       {"action": "redirect", "redirected_to_id": "2"}):
            resp = self.client.post("/gc-admin/faithfulness/desire/1", data=fields,
                                    headers={"X-Requested-With": "fetch"})
            self.assertEqual(resp.status_code, 400, fields)

    def test_close_and_redirect_actions(self):
        story = {"desire": {"id": 1}, "events": [{"type": "closed", "date": "2026-12-01", "source": "closed", "words": "No."}]}
        with patch("blueprints.admin.faithfulness.faith.desire_timeline", return_value=story), \
             patch("blueprints.admin.faithfulness.faith.close_door") as close, \
             patch("blueprints.admin.faithfulness.faith.set_redirect") as redirect:
            resp = self.client.post("/gc-admin/faithfulness/desire/1", headers={"X-Requested-With": "fetch"},
                                    data={"csrf_token": "test-csrf", "action": "close", "words": "No.  Amen",
                                          "date": "2026-12-01"})
            self.client.post("/gc-admin/faithfulness/desire/1", headers={"X-Requested-With": "fetch"},
                             data={"csrf_token": "test-csrf", "action": "redirect", "redirected_to_id": ""})
        close.assert_called_once_with(1, date(2026, 12, 1), "No.  Amen", None)
        redirect.assert_called_once_with(1, None)
        out = resp.get_json()
        self.assertTrue(out["ok"])
        self.assertIsNone(out["desire"]["events"][0]["url"])  # a closed event links nowhere

    def test_page_json_has_closed_and_redirects(self):
        data = dict(DATA, closed=[{"id": 2, "title": "A job", "closed_at": "2026-11-01", "closed_words": "No.",
                                   "redirected_to_id": 1}], redirects=[{"from": 2, "to": 1}])
        with patch("blueprints.admin.faithfulness.faith.journal_data", return_value=data):
            body = self.client.get("/gc-admin/faithfulness").get_data(as_text=True)
        page = json.loads(body.split('id="faithData">')[1].split("</script>")[0])
        self.assertEqual(page["redirects"], [{"from": 2, "to": 1}])
        self.assertEqual(page["closed"][0]["id"], 2)
        self.assertIn('data-filter="closed"', body)
        self.assertIn("His Promises", body)


class GratefulBoxOnPraisePageTests(PageTests):
    def test_praise_page_has_the_editable_grateful_box(self):
        body = self.client.get("/gc-admin/praise").get_data(as_text=True)
        self.assertIn('name="grateful"', body)
        self.assertIn('name="loaded_grateful" value="Grateful for rest"', body)
        self.assertIn('value="grateful"', body)

    def test_saving_the_grateful_box_needs_csrf_and_writes_only_grateful(self):
        resp = self.client.post("/gc-admin/praise", data={"action": "grateful", "grateful": "Rest"},
                                headers={"X-Requested-With": "fetch"})
        self.assertEqual(resp.status_code, 400)
        with patch("blueprints.admin.faithfulness.save_checkin") as save:
            resp = self.client.post("/gc-admin/praise", headers={"X-Requested-With": "fetch"},
                                    data={"csrf_token": "test-csrf", "action": "grateful", "grateful": "Rest",
                                          "loaded_grateful": "", "report_date": "2026-12-04"})
        save.assert_called_once_with(date(2026, 12, 4), ("grateful",))
        self.assertTrue(resp.get_json()["ok"])


class PraiseAutosaveTests(PageTests):
    def test_add_returns_the_new_id_so_the_box_keeps_editing_it(self):
        with patch("blueprints.admin.faithfulness.faith.add_praise_report", return_value=41) as add:
            resp = self.client.post("/gc-admin/praise", headers={"X-Requested-With": "fetch"},
                                    data={"csrf_token": "test-csrf", "action": "add", "body": "God provided",
                                          "report_date": "2026-12-05"})
        add.assert_called_once_with(TODAY, "God provided")
        self.assertEqual(resp.get_json(), {"ok": True, "error": None, "id": 41})

    def test_the_days_report_is_the_only_box(self):
        body = self.client.get("/gc-admin/praise").get_data(as_text=True)
        self.assertIn('class="praise-first-label"', body)  # the day's report is the box, labelled
        self.assertNotIn("Another praise report", body)  # one report a day: nothing to add another
        self.assertNotIn("data-autosave data-new", body)
        self.assertNotIn("praise-another", body)
        self.assertIn("What are you grateful for today?", body)

    def test_empty_day_shows_an_autosaving_box_with_no_add_button(self):
        with patch("blueprints.admin.faithfulness.faith.reports_for_day", return_value=[]):
            body = self.client.get("/gc-admin/praise").get_data(as_text=True)
        new_box = body.split('class="card checkin-card praise-new')[1].split("</section>")[0]
        self.assertIn("data-autosave data-new", new_box)
        self.assertNotIn('value="add" class="btn', new_box)

    def test_typed_saves_go_to_the_page_address(self):
        # Each autosave form has a hidden input named "action", which hides
        # form.action in the browser, so the script must read the attribute.
        with patch("blueprints.admin.faithfulness.faith.reports_for_day", return_value=[]):
            body = self.client.get("/gc-admin/praise").get_data(as_text=True)
        self.assertIn('fetch(form.getAttribute("action")', body)
        self.assertNotIn("fetch(form.action", body)

    def test_zero_clears_where_a_door_led(self):
        with patch("services.mcp_server.faithfulness.update_desire", return_value={"id": 1}), \
             patch("services.mcp_server.faithfulness.set_redirect") as redirect, \
             patch("services.mcp_server.faithfulness.compact_list", return_value=COMPACT):
            rpc("update_desire", {"desire_id": 1, "redirected_to_id": 0})
        redirect.assert_called_once_with(1, None)
        schema = {t["name"]: t for t in mcp_server.TOOLS}["update_desire"]["inputSchema"]["properties"]
        self.assertEqual(schema["redirected_to_id"]["type"], "integer")


class DevotionSourceTests(unittest.TestCase):
    GRAPHIC = {"title": "Abide", "subtitle": "Staying close", "key_verse": {"text": "Abide in Me", "ref": "John 15:4"},
               "cards": [{"title": "The vine", "passage": "John 15:1-5", "summary": "LONG SUMMARY"}],
               "tiles": [{"title": "Waiting well", "text": "LONG TILE"}]}
    ROW = {"bible_passage": "John 15", "devotion_markdown": "# Abide\n\nA long written devotion.",
           "devotion_infographic": json.dumps([GRAPHIC]), "devotion_thoughts": "Lord, the green card"}

    def test_devotion_is_a_short_digest_of_duets_devotion(self):
        text = faith.devotion_text(self.ROW)
        self.assertEqual(text, "Passage: John 15\nAbide\nStaying close\nKey verse: Abide in Me (John 15:4)\n"
                               "- The vine (John 15:1-5)\n- Waiting well")
        self.assertNotIn("LONG", text)  # never the summaries: tokens
        self.assertNotIn("green card", text)  # never her own thoughts: read once, when Duet saves it
        self.assertIsNone(faith.devotion_text({"bible_passage": "John 15", "devotion_thoughts": "x"}))
        self.assertEqual(faith.source_ref("devotion"), 0)

    def test_devotion_without_an_infographic_uses_headings_and_opening(self):
        text = faith.devotion_text({"bible_passage": "Ps 23", "devotion_markdown": "# Rest\n\n" + "word " * 200})
        self.assertTrue(text.startswith("Passage: Ps 23\nRest\nword word"))
        self.assertLess(len(text), 450)

    def test_unread_devotions_are_handed_out(self):
        rows = [dict(self.ROW, checkin_date=TODAY, morning_prayer_note="", night_prayer_note="", grateful="")]
        with patch("services.faithfulness.query", side_effect=[rows, []]):
            texts = faith._all_texts()
        self.assertEqual([(t[1], t[3][:16]) for t in texts], [("devotion", "Passage: John 15")])

    def test_tagging_a_devotion_never_counts_as_prayer(self):
        cursor = FakeCursor({"SELECT bible_passage, devotion_markdown": self.ROW,
                             "SELECT id, title, status FROM heart_desires WHERE id": {"id": 4, "title": "D", "status": "praying"}})
        with patch("services.faithfulness.transaction", fake_transaction(cursor)):
            result = faith.tag_item(TODAY, "devotion", 0, [{"desire_id": 4, "intensity": 2}])
        self.assertEqual(result["source"], "devotion")
        s = faith.score_desires([desire(4)], [mention(4, 1, source="devotion")], TODAY, [])
        self.assertEqual(s[4]["times_prayed"], 0)

    def test_save_devotion_does_not_ask_to_tag_it_right_away(self):
        with patch("services.mcp_server.devotion.save_devotion", return_value={
                "saved": True, "bible_passage": "John 15", "chapters": ["John 15"], "added": False}), \
             patch("services.mcp_server.reminders.notify_ready"):
            res = json.loads(rpc("save_devotion", {"chapters": ["John 15"], "written_devotion": "x"})["content"][0]["text"])
        self.assertNotIn("next_step", res)  # read once later, during "Update His Promises"
        tools = {t["name"]: t for t in mcp_server.TOOLS}
        self.assertIn("devotion", tools["tag_desires"]["inputSchema"]["properties"]["source"]["enum"])
        self.assertEqual(tools["close_door"]["inputSchema"]["required"], ["desire_id"])


class ClosedWordsPageTests(PageTests):
    def test_closed_words_action(self):
        story = {"desire": {"id": 1}, "events": [{"type": "prayer", "date": "2026-11-01", "source": "devotion",
                                                  "intensity": 2, "passage": "John 15"}]}
        with patch("blueprints.admin.faithfulness.faith.desire_timeline", return_value=story), \
             patch("blueprints.admin.faithfulness.faith.set_closed_words") as words:
            resp = self.client.post("/gc-admin/faithfulness/desire/1", headers={"X-Requested-With": "fetch"},
                                    data={"csrf_token": "test-csrf", "action": "closed_words", "words": "Not this one"})
        words.assert_called_once_with(1, "Not this one")
        event = resp.get_json()["desire"]["events"][0]
        self.assertEqual((event["icon"], event["url"]), ("📖", "/gc-admin/devotion?date=2026-11-01"))


class OnePraiseReportADayTests(unittest.TestCase):
    def test_more_praise_goes_below_the_days_report(self):
        with patch("services.faithfulness.query_one", return_value={"id": 6, "body": "God gave me the job!\n"}), \
             patch("services.faithfulness.execute") as execute:
            out = faith.save_day_praise(TODAY, "And rest, salamat po", created_by="duet")
        self.assertEqual(out, (6, True))
        sql, params = execute.call_args.args
        self.assertTrue(sql.startswith("UPDATE praise_reports SET body"))
        self.assertEqual(params[0], "God gave me the job!\n\nAnd rest, salamat po")
        self.assertEqual(params[2], 6)

    def test_an_empty_day_starts_the_report(self):
        with patch("services.faithfulness.query_one", return_value=None), \
             patch("services.faithfulness.add_praise_report", return_value=9) as add:
            out = faith.save_day_praise(TODAY, "God provided", created_by="duet")
        self.assertEqual(out, (9, False))
        add.assert_called_once_with(TODAY, "God provided", created_by="duet")

    def test_empty_text_is_refused(self):
        with self.assertRaises(faith.FaithError):
            faith.save_day_praise(TODAY, "   ")
