"""Daily trivia: services/trivia.py, the connector's save_trivia/get_trivia
tools, the /gc-admin/trivia page and its morning nudge."""
import json
import unittest
from contextlib import contextmanager
from datetime import date, datetime
from unittest.mock import patch

import mfa_stub
from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from services import mcp_server, trivia

DAY = date(2026, 12, 3)
CARDS = [
    {"category": "Space", "question": "Which planet spins on its side?", "answer": "Uranus",
     "fun_fact": "Its poles get 42 years of sunlight at a time."},
    {"category": "Oceans", "question": "How many hearts does an octopus have?", "answer": "Three",
     "fun_fact": "Two of them only serve the gills."},
    {"category": "Computing", "question": "What was the first computer bug?", "answer": "A moth",
     "fun_fact": "It was taped into the logbook in 1947."},
]


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


class FakeCursor:
    """Returns `row` for the locked SELECT and records every statement."""

    def __init__(self, row):
        self.row = row
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((" ".join(sql.split()), params))

    def fetchone(self):
        return self.row

    def sql(self, start):
        return [c for c in self.calls if c[0].startswith(start)]


class CleanCardsTests(unittest.TestCase):
    def test_keeps_known_fields_only_and_strips(self):
        cards = [dict(CARDS[0], question="  Padded?  ", colour="ignored")] + CARDS[1:]
        clean = trivia.clean_cards(cards)
        self.assertEqual(clean[0]["question"], "Padded?")
        self.assertEqual(set(clean[0]), set(trivia.CARD_FIELDS))

    def test_accepts_json_text(self):
        self.assertEqual(trivia.clean_cards(json.dumps(CARDS)), CARDS)

    def test_rejects_bad_input(self):
        for bad in (None, "not json", {}, [], CARDS[:2], CARDS + CARDS[:1], CARDS[:2] + ["text"],
                    CARDS[:2] + [dict(CARDS[2], answer="  ")], CARDS[:2] + [dict(CARDS[2], answer=3)],
                    CARDS[:2] + [dict(CARDS[2], category="x" * 61)]):
            with self.assertRaises(trivia.TriviaError):
                trivia.clean_cards(bad)


class SaveTriviaTests(unittest.TestCase):
    def run_save(self, existing, **kwargs):
        cursor = FakeCursor({"cards": json.dumps(existing) if existing else None})

        @contextmanager
        def fake_transaction():
            yield cursor

        with patch("services.trivia.transaction", fake_transaction):
            return trivia.save_trivia(DAY, CARDS, **kwargs), cursor

    def saved_cards(self, cursor):
        return json.loads(cursor.sql("UPDATE")[0][1][0])

    def test_saves_a_new_day(self):
        result, cursor = self.run_save(None)
        self.assertEqual(result, {"saved": True, "added": False, "cards": 3})
        self.assertEqual(self.saved_cards(cursor), CARDS)
        self.assertTrue(cursor.sql("SELECT")[0][0].endswith("FOR UPDATE"))

    def test_existing_trivia_asks_first_and_changes_nothing(self):
        result, cursor = self.run_save(CARDS)
        self.assertEqual(result, {"saved": False, "needs_choice": True, "existing": CARDS})
        self.assertEqual(cursor.sql("UPDATE"), [])

    def test_replace_and_add(self):
        old = [dict(card, category="Old") for card in CARDS]
        _, cursor = self.run_save(old, if_exists="replace")
        self.assertEqual(self.saved_cards(cursor), CARDS)
        result, cursor = self.run_save(old, if_exists="add")
        self.assertEqual(result, {"saved": True, "added": True, "cards": 6})
        self.assertEqual(self.saved_cards(cursor), old + CARDS)

    def test_rejects_unknown_choice(self):
        with self.assertRaises(trivia.TriviaError):
            self.run_save(None, if_exists="delete")

    def test_only_touches_daily_trivia(self):
        _, cursor = self.run_save(None)
        for sql, _ in cursor.calls:
            self.assertIn("daily_trivia", sql)


class ConnectorToolTests(unittest.TestCase):
    @patch("services.mcp_server.trivia.save_trivia", return_value={"saved": True, "added": False, "cards": 3})
    def test_save(self, mock_save):
        out = mcp_server.call_tool("save_trivia", {"date": "2026-12-02", "cards": CARDS, "if_exists": "replace"}, DAY)
        mock_save.assert_called_once_with(date(2026, 12, 2), CARDS, "replace")
        self.assertTrue(out["saved"])

    @patch("services.mcp_server.trivia.save_trivia",
           return_value={"saved": False, "needs_choice": True, "existing": CARDS})
    def test_existing_tells_claude_to_ask(self, mock_save):
        out = mcp_server.call_tool("save_trivia", {"cards": CARDS}, DAY)
        mock_save.assert_called_once_with(DAY, CARDS, "ask")  # defaults: today, ask
        self.assertTrue(out["needs_choice"])
        self.assertIn("Ask Glad", out["message"])

    @patch("services.mcp_server.trivia.get_trivia", return_value=CARDS)
    def test_get(self, mock_get):
        self.assertEqual(mcp_server.call_tool("get_trivia", {}, DAY), {"date": "2026-12-03", "cards": CARDS})
        mock_get.assert_called_once_with(DAY)

    def test_bad_input_is_a_tool_error(self):
        for args in ({"cards": CARDS[:1]}, {"cards": CARDS, "date": "2026-12-04"}):
            reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": "save_trivia", "arguments": args}}, lambda: DAY)
            self.assertTrue(reply["result"]["isError"])


class PageTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))

    def render(self, path, cards):
        with patch("blueprints.admin.trivia.local_today", return_value=DAY), \
             patch("blueprints.admin.trivia.trivia.get_trivia", return_value=cards) as get:
            resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200)
        return resp.get_data(as_text=True), get

    def test_cards_hide_their_answers(self):
        body, _ = self.render("/gc-admin/trivia", CARDS)
        self.assertEqual(body.count('<details class="trivia-answer">'), 3)  # closed: no "open" attribute
        before_answer = body.split('<details class="trivia-answer">')[0]
        self.assertIn("Which planet spins on its side?", before_answer)
        self.assertNotIn("Uranus", before_answer)
        self.assertIn('class="admin-back" href="/gc-admin/me"', body)
        self.assertIn('href="/gc-admin/trivia?date=2026-12-02"', body)  # previous day

    def test_card_text_is_escaped(self):
        body, _ = self.render("/gc-admin/trivia", [dict(CARDS[0], question="<script>bad()</script>")])
        self.assertNotIn("<script>bad()", body)

    def test_empty_past_and_future_days(self):
        body, _ = self.render("/gc-admin/trivia", [])
        self.assertIn("No trivia yet today.", body)
        _, get = self.render("/gc-admin/trivia?date=2026-12-01", [])
        get.assert_called_once_with(date(2026, 12, 1))
        _, get = self.render("/gc-admin/trivia?date=2027-01-01", [])
        get.assert_called_once_with(DAY)  # no future days

    def test_needs_login(self):
        self.assertEqual(self.app.test_client().get("/gc-admin/trivia").status_code, 302)


class NudgeTests(unittest.TestCase):
    def tick(self, hour, cards, claimed=True):
        app = create_app()
        app.config.update(TESTING=True, VAPID_PUBLIC_KEY="pub", VAPID_PRIVATE_KEY="priv", CHECKIN_TRIVIA_HOUR=7)
        with patch("blueprints.admin.app_shell.local_now", return_value=datetime(2026, 12, 3, hour, 5)), \
             patch("blueprints.admin.app_shell.query_one", return_value=None), \
             patch("blueprints.admin.app_shell.trivia.get_trivia", return_value=cards), \
             patch("blueprints.admin.app_shell.claim_reminder", return_value=claimed) as claim, \
             patch("blueprints.admin.app_shell.send_to_all") as send:
            self.assertEqual(app.test_client().get("/gc-admin/reminders/tick").status_code, 204)
        return claim, send

    def test_sent_once_and_opens_the_page(self):
        claim, send = self.tick(7, CARDS)
        claim.assert_called_once_with("2026-12-03:trivia", "trivia_last_sent")
        self.assertEqual(send.call_args[0][2], "/gc-admin/trivia")
        _, send = self.tick(7, CARDS, claimed=False)
        send.assert_not_called()

    def test_quiet_without_trivia_or_at_other_hours(self):
        for hour, cards in ((7, []), (10, CARDS)):
            claim, send = self.tick(hour, cards)
            claim.assert_not_called()
            send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
