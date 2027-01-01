"""Prayer Cards: services/prayer_cards.py, the /gc-admin/prayer-cards pages,
the connector tools and the morning-prayer notification choice."""
import unittest
from datetime import date, datetime
from unittest.mock import patch

import mfa_stub
from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services import mcp_server, prayer_cards as pc, reminders

FRIDAY = date(2027, 1, 1)  # a Friday


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


def card(id_, day_key="daily", title=None, prayed=None, order=None, retired=False):
    row = {"id": id_, "title": title or f"Card {id_}", "ask": "Peace", "verse_ref": "Phil 4:7",
           "verse_text": "The peace of God", "kind": "person", "day_key": day_key, "desire_id": None,
           "sort_order": order if order is not None else id_, "made_on": date(2027, 1, 1),
           "retired_at": datetime(2027, 1, 1) if retired else None, "retired_note": "",
           "last_prayed": prayed, "created_at": datetime(2027, 1, 1), "updated_at": datetime(2027, 1, 1)}
    return pc._decorate([row], FRIDAY)[0]


CARDS = [card(1, "daily"), card(2, "fri", prayed=FRIDAY), card(3, "mon"), card(4, "daily")]


class ServiceTests(unittest.TestCase):
    def test_made_label_is_millers_month_year(self):
        self.assertEqual(pc.made_label(date(2027, 1, 5)), "1/27")
        self.assertEqual(pc.made_label(date(2026, 12, 31)), "12/26")
        self.assertEqual(pc.made_label(None), "")

    def test_today_is_every_day_cards_then_the_weekday(self):
        self.assertEqual([c["id"] for c in pc.cards_for_day(FRIDAY, CARDS)], [1, 4, 2])
        self.assertEqual([c["id"] for c in pc.cards_for_day(date(2027, 1, 4), CARDS)], [1, 4, 3])
        self.assertEqual(pc.weekday_key(FRIDAY), "fri")

    def test_clean_card(self):
        out = pc.clean_card({"title": "  Mom \n", "ask": "Peace  in\nher job", "verse_text": "line one\nline two"})
        self.assertEqual(out["title"], "Mom")
        self.assertEqual(out["ask"], "Peace in her job")
        self.assertEqual(out["verse_text"], "line one\nline two")
        self.assertEqual((out["kind"], out["day_key"], out["desire_id"]), ("person", "daily", None))
        self.assertEqual(pc.clean_card({"desire_id": "7"}, partial=True), {"desire_id": 7})
        self.assertEqual(pc.clean_card({"day": "mon"}, partial=True), {"day_key": "mon"})

    def test_clean_card_refuses_bad_input_without_repeating_it(self):
        long_ask = "secret words " * 30
        for data in ({"title": ""}, {"title": "x", "day": "someday"}, {"title": "x", "kind": "evil"},
                     {"title": "x" * 61}, {"title": "x", "desire_id": True}, {"title": "x", "desire_id": "abc"}):
            with self.assertRaises(pc.CardError, msg=data):
                pc.clean_card(data)
        with self.assertRaises(pc.CardError) as ctx:
            pc.clean_card({"title": "x", "ask": long_ask})
        self.assertNotIn("secret", str(ctx.exception))

    def test_themes_default_to_miller_and_can_be_renamed(self):
        with patch("services.prayer_cards.query", return_value=[{"day_key": "mon", "theme": "My church"}]):
            themes = pc.themes()
        self.assertEqual(themes["mon"], "My church")
        self.assertEqual(themes["sun"], "Thanks and worship")
        with self.assertRaises(pc.CardError):
            pc.set_theme("daily", "x")

    def test_create_puts_new_cards_last_and_dates_them(self):
        with patch("services.prayer_cards.query_one", side_effect=[{"n": 2}, {"n": 9}]), \
             patch("services.prayer_cards.execute", return_value=11) as execute:
            self.assertEqual(pc.create_card({"title": "Mom", "day": "sat"}, FRIDAY), 11)
        params = execute.call_args[0][1]
        self.assertEqual(params[0], "Mom")
        self.assertEqual(params[5], "sat")
        self.assertEqual(params[7], 10)
        self.assertEqual(params[8], FRIDAY)

    def test_create_stops_at_the_cap(self):
        with patch("services.prayer_cards.query_one", return_value={"n": pc.MAX_ACTIVE}), \
             patch("services.prayer_cards.execute") as execute:
            with self.assertRaises(pc.CardError):
                pc.create_card({"title": "x"}, FRIDAY)
        execute.assert_not_called()

    def test_partial_update_only_touches_sent_fields(self):
        with patch("services.prayer_cards.execute") as execute:
            pc.update_card(3, {"ask": "New ask"}, partial=True)
        sql, params = execute.call_args[0]
        self.assertIn("SET ask = %s, updated_at = %s WHERE id = %s", sql)
        self.assertEqual(params[0], "New ask")
        self.assertEqual(params[-1], 3)

    def test_amen_once_a_day_and_never_for_retired(self):
        with patch("services.prayer_cards.get_card", return_value=card(1)), \
             patch("services.prayer_cards.execute") as execute:
            self.assertTrue(pc.mark_prayed(1, FRIDAY))
        self.assertIn("INSERT IGNORE INTO prayer_card_prays", execute.call_args_list[0][0][0])
        with patch("services.prayer_cards.get_card", return_value=card(1, retired=True)), \
             patch("services.prayer_cards.execute") as execute:
            self.assertFalse(pc.mark_prayed(1, FRIDAY))
        execute.assert_not_called()

    def test_move_swaps_with_the_neighbour_in_its_group(self):
        with patch("services.prayer_cards.get_card", return_value=CARDS[3]), \
             patch("services.prayer_cards.active_cards", return_value=CARDS), \
             patch("services.prayer_cards.execute") as execute:
            pc.move_card(4, "up")
        self.assertEqual([c[0][1] for c in execute.call_args_list], [(1, 4), (4, 1)])
        with patch("services.prayer_cards.get_card", return_value=CARDS[0]), \
             patch("services.prayer_cards.active_cards", return_value=CARDS), \
             patch("services.prayer_cards.execute") as execute:
            pc.move_card(1, "up")  # already first
        execute.assert_not_called()


class PageTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        self.client.set_cookie(CSRF_COOKIE_NAME, "tok")
        self.patches = [patch("blueprints.admin.prayer_cards.local_today", return_value=FRIDAY),
                        patch("services.prayer_cards.active_cards", return_value=CARDS),
                        patch("services.prayer_cards.themes", return_value=dict(pc.MILLER_THEMES)),
                        patch("blueprints.admin.prayer_cards._desires", return_value=[])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_needs_login(self):
        for path in ("/gc-admin/prayer-cards", "/gc-admin/prayer-cards/new", "/gc-admin/prayer-cards/pray"):
            self.assertEqual(self.app.test_client().get(path).status_code, 302, path)

    def test_today_tab_menu_and_back(self):
        body = self.client.get("/gc-admin/prayer-cards").get_data(as_text=True)
        self.assertIn(">Prayer Cards</span>", body)
        self.assertIn('class="admin-back" href="/gc-admin/me"', body)
        self.assertIn("Friday: Work and coworkers", body)
        self.assertIn("Pray today's cards", body)
        self.assertIn('<span class="pc-count">1/3</span>', body)
        self.assertIn("Card 1", body)
        self.assertNotIn("Card 3", body)  # Monday's
        self.assertIn("Prayed today", body)

    def test_weekday_tab_and_gentle_limit(self):
        crowded = CARDS + [card(n, "mon") for n in (5, 6, 7)]
        with patch("services.prayer_cards.active_cards", return_value=crowded):
            body = self.client.get("/gc-admin/prayer-cards?tab=mon").get_data(as_text=True)
        self.assertIn("Monday's theme", body)
        self.assertIn("This day has 4 cards", body)
        self.assertNotIn("Card 1<", body)

    def test_empty_today_invites_a_first_card(self):
        with patch("services.prayer_cards.active_cards", return_value=[]):
            body = self.client.get("/gc-admin/prayer-cards").get_data(as_text=True)
        self.assertIn("Make your first card", body)
        self.assertNotIn("Pray today's cards", body)

    def test_create_and_refuse(self):
        with patch("services.prayer_cards.create_card", return_value=5) as create:
            resp = self.client.post("/gc-admin/prayer-cards/new",
                                    data={"csrf_token": "tok", "title": "Mom", "day": "sat", "kind": "person"})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/prayer-cards?tab=sat"))
        self.assertEqual(create.call_args[0][0]["title"], "Mom")
        resp = self.client.post("/gc-admin/prayer-cards/new", data={"csrf_token": "tok", "title": "", "day": "sat"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Nothing was saved", resp.get_data(as_text=True))

    def test_posts_need_csrf(self):
        with patch("services.prayer_cards.create_card") as create:
            self.assertEqual(self.client.post("/gc-admin/prayer-cards/new", data={"title": "x"}).status_code, 400)
        create.assert_not_called()

    def test_amen_and_retire(self):
        with patch("services.prayer_cards.get_card", return_value=CARDS[0]), \
             patch("services.prayer_cards.mark_prayed") as amen, \
             patch("services.prayer_cards.retire_card") as retire:
            resp = self.client.post("/gc-admin/prayer-cards/action",
                                    data={"csrf_token": "tok", "action": "amen", "card_id": "1", "tab": "today"})
            gone = self.client.post("/gc-admin/prayer-cards/1/edit",
                                    data={"csrf_token": "tok", "action": "retire", "retired_note": "Answered!"})
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/prayer-cards#card-1"))
        amen.assert_called_once_with(1, FRIDAY)
        retire.assert_called_once_with(1, "Answered!")
        self.assertTrue(gone.headers["Location"].endswith("tab=retired"))

    def test_edit_form(self):
        with patch("services.prayer_cards.get_card", return_value=CARDS[1]):
            body = self.client.get("/gc-admin/prayer-cards/2/edit").get_data(as_text=True)
        self.assertIn('class="admin-back" href="/gc-admin/prayer-cards"', body)
        self.assertIn('<option value="fri" selected>', body)
        self.assertIn("Retire this card", body)

    def test_pray_mode_shows_one_card_and_moves_on(self):
        body = self.client.get("/gc-admin/prayer-cards/pray").get_data(as_text=True)
        self.assertIn("Card 1", body)
        self.assertNotIn("Card 4", body)
        self.assertNotIn("admin-sidebar", body)
        self.assertIn("1 / 3", body)
        with patch("services.prayer_cards.mark_prayed") as amen:
            resp = self.client.post("/gc-admin/prayer-cards/pray",
                                    data={"csrf_token": "tok", "day": "today", "i": "0", "card_id": "1"})
            self.client.post("/gc-admin/prayer-cards/pray",
                             data={"csrf_token": "tok", "day": "today", "i": "0", "card_id": "3"})  # not today's
        amen.assert_called_once_with(1, FRIDAY)
        self.assertIn("i=1", resp.headers["Location"])
        end = self.client.get("/gc-admin/prayer-cards/pray?i=3").get_data(as_text=True)
        self.assertIn("You prayed 1 of 3 cards today.", end)

    def test_dashboard_tile(self):
        from blueprints.admin.personal import TODAY_TILES
        self.assertIn(("🗂️", "Prayer Cards", "admin.prayer_cards_index"), TODAY_TILES)


class ConnectorTests(unittest.TestCase):
    def call(self, name, args):
        return mcp_server.call_tool(name, args, FRIDAY)

    def test_get_today_for_duet(self):
        with patch("services.prayer_cards.active_cards", return_value=CARDS), \
             patch("services.prayer_cards.themes", return_value=dict(pc.MILLER_THEMES)):
            out = self.call("get_prayer_cards", {})
        self.assertEqual([c["id"] for c in out["cards"]], [1, 4, 2])
        self.assertEqual(out["weekday_theme"], "Work and coworkers")
        self.assertEqual((out["prayed_today"], out["total"]), (1, 3))
        self.assertEqual(out["cards"][0]["made"], "1/27")
        with self.assertRaises(pc.CardError):
            self.call("get_prayer_cards", {"which": "someday"})

    def test_save_new_edit_and_retire(self):
        with patch("services.prayer_cards.create_card", return_value=9) as create, \
             patch("services.prayer_cards.get_card", return_value=card(9, "sat", "Dad")):
            out = self.call("save_prayer_card", {"title": "Dad", "day": "sat"})
        self.assertTrue(out["created"])
        self.assertEqual(create.call_args[0][0], {"title": "Dad", "day": "sat"})
        with patch("services.prayer_cards.get_card", side_effect=[card(2), card(2, retired=True)]), \
             patch("services.prayer_cards.update_card") as update, \
             patch("services.prayer_cards.retire_card") as retire:
            out = self.call("save_prayer_card", {"id": 2, "ask": "Healing", "retire": True, "retired_note": "Healed"})
        update.assert_called_once_with(2, {"ask": "Healing"}, partial=True)
        retire.assert_called_once_with(2, "Healed")
        self.assertTrue(out["retired"])
        with patch("services.prayer_cards.get_card", return_value=None):
            with self.assertRaises(pc.CardError):
                self.call("save_prayer_card", {"id": 99, "ask": "x"})
        with self.assertRaises(pc.CardError):
            self.call("save_prayer_card", {"title": "x", "retire": True})

    def test_mark_prayed(self):
        with patch("services.prayer_cards.mark_prayed", side_effect=lambda i, d: i != 7):
            out = self.call("mark_cards_prayed", {"card_ids": [1, 7]})
        self.assertEqual(out["marked"], [1])
        self.assertEqual(out["not_found_or_retired"], [7])
        for bad in ([], ["1"], [True]):
            with self.assertRaises(pc.CardError):
                self.call("mark_cards_prayed", {"card_ids": bad})

    def test_errors_come_back_as_tool_errors(self):
        reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "save_prayer_card", "arguments": {"title": ""}}}, lambda: FRIDAY)
        self.assertTrue(reply["result"]["isError"])


class MorningReminderTests(unittest.TestCase):
    def test_morning_prayer_can_open_pray_mode(self):
        app = create_app()
        settings = reminders.normalize({"reminders": {"morning_prayer": {"on": True, "open": "cards"}}})
        self.assertEqual(settings["reminders"]["morning_prayer"]["open"], "cards")
        self.assertEqual(reminders.normalize({"reminders": {"morning_prayer": {"on": True, "open": "claude"}}})
                         ["reminders"]["morning_prayer"]["open"], "page")
        with app.test_request_context():
            self.assertEqual(reminders.tap_url("morning_prayer", settings, "/gc-admin/prayer"),
                             "/gc-admin/prayer-cards/pray")
            self.assertEqual(reminders.tap_url("morning_prayer", reminders.defaults(), "/gc-admin/prayer"),
                             "/gc-admin/prayer")


if __name__ == "__main__":
    unittest.main()
