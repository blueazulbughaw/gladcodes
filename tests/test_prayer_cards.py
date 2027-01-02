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


def card(id_, day_key="daily", ask=None, title="", prayed=None, retired=False, verse_ref=""):
    row = {"id": id_, "title": title, "ask": ask or f"Prayer {id_}", "verse_ref": verse_ref, "verse_text": "",
           "kind": "person", "day_key": day_key, "desire_id": None, "sort_order": id_,
           "made_on": date(2027, 1, 1), "retired_at": datetime(2027, 1, 1) if retired else None,
           "retired_note": "", "last_prayed": prayed, "created_at": datetime(2027, 1, 1),
           "updated_at": datetime(2027, 1, 1)}
    return pc._decorate([row], FRIDAY)[0]


def cards():
    return [card(1, "daily"), card(2, "fri", prayed=FRIDAY), card(3, "mon"), card(4, "daily")]


class ServiceTests(unittest.TestCase):
    def test_a_day_is_every_day_cards_then_its_own(self):
        self.assertEqual([c["id"] for c in pc.cards_for_day(FRIDAY, cards())], [1, 4, 2])
        self.assertEqual([c["id"] for c in pc.cards_for_weekday("mon", cards())], [1, 4, 3])

    def test_a_card_is_just_the_prayer(self):
        out = pc.clean_card({"ask": "  Peace  in\nher job "})
        self.assertEqual((out["title"], out["ask"], out["day_key"]), ("", "Peace in\nher job", "daily"))
        with self.assertRaises(pc.CardError):
            pc.clean_card({"ask": ""})
        with self.assertRaises(pc.CardError):
            pc.clean_card({"ask": "x" * (pc.ASK_MAX + 1)})
        with self.assertRaises(pc.CardError):
            pc.clean_card({"ask": "x", "day": "someday"})

    def test_line_breaks_stay_as_typed(self):
        out = pc.clean_card({"ask": "One\r\nTwo  words\r\n\r\n\r\n\r\nThree\r\n"})
        self.assertEqual(out["ask"], "One\nTwo words\n\nThree")

    def test_old_titles_fold_into_the_prayer(self):
        self.assertEqual(pc.merged_prayer({"title": "Mom", "ask": "Peace"}), "Mom: Peace")
        self.assertEqual(pc.merged_prayer({"title": "Mom", "ask": ""}), "Mom")
        self.assertEqual(pc.merged_prayer({"title": "", "ask": "Peace"}), "Peace")

    def test_verse_is_the_devotions_pick_else_an_old_saved_one(self):
        stack = [card(1), card(2, verse_ref="John 3:16"), card(3)]
        with patch("services.prayer_cards.query", return_value=[{"card_id": 1, "verse_ref": "Ps 90:17",
                                                                  "verse_text": "Establish the work"}]):
            pc.attach_verses(stack, FRIDAY)
        self.assertEqual(stack[0]["verse"], {"ref": "Ps 90:17", "text": "Establish the work"})
        self.assertEqual(stack[1]["verse"]["ref"], "John 3:16")
        self.assertIsNone(stack[2]["verse"])

    def test_save_verses(self):
        with patch("services.prayer_cards.active_cards", return_value=cards()), \
             patch("services.prayer_cards.execute") as execute:
            out = pc.save_verses(FRIDAY, [{"card_id": 1, "verse_ref": "Ps 37:3", "verse_text": "Dwell in the land"},
                                          {"card_id": 99, "verse_ref": "Ps 1:1"}])
        self.assertEqual(out, {"saved": [1], "unknown": [99]})
        self.assertEqual(execute.call_args[0][1], (1, FRIDAY, "Ps 37:3", "Dwell in the land"))
        for bad in ([], "x", [{"card_id": "1", "verse_ref": "a"}], [{"card_id": 1, "verse_ref": ""}]):
            with self.assertRaises(pc.CardError, msg=bad):
                with patch("services.prayer_cards.active_cards", return_value=cards()):
                    pc.save_verses(FRIDAY, bad)

    def test_themes_are_millers_categories(self):
        with patch("services.prayer_cards.query", return_value=[]):
            self.assertEqual(pc.themes()["fri"], "Work and coworkers")

    def test_create_puts_new_cards_last_and_dates_them(self):
        with patch("services.prayer_cards.query_one", side_effect=[{"n": 2}, {"n": 9}]), \
             patch("services.prayer_cards.execute", return_value=11) as execute:
            self.assertEqual(pc.create_card({"ask": "Peace for Mom", "day": "sat"}, FRIDAY), 11)
        params = execute.call_args[0][1]
        self.assertEqual((params[0], params[1], params[5], params[7], params[8]), ("", "Peace for Mom", "sat", 10, FRIDAY))

    def test_partial_update_only_touches_sent_fields(self):
        with patch("services.prayer_cards.execute") as execute:
            pc.update_card(3, {"ask": "New", "title": "", "day": "mon"}, partial=True)
        sql, params = execute.call_args[0]
        self.assertIn("SET title = %s, ask = %s, day_key = %s, updated_at = %s WHERE id = %s", sql)
        self.assertNotIn("kind", sql)
        self.assertEqual(params[:3], ("", "New", "mon"))

    def test_amen_once_a_day_and_never_for_retired(self):
        with patch("services.prayer_cards.get_card", return_value=card(1)), \
             patch("services.prayer_cards.execute") as execute:
            self.assertTrue(pc.mark_prayed(1, FRIDAY))
        self.assertIn("INSERT IGNORE INTO prayer_card_prays", execute.call_args_list[0][0][0])
        with patch("services.prayer_cards.get_card", return_value=card(1, retired=True)), \
             patch("services.prayer_cards.execute") as execute:
            self.assertFalse(pc.mark_prayed(1, FRIDAY))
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
                        patch("services.prayer_cards.active_cards", side_effect=lambda *a: cards()),
                        patch("services.prayer_cards.themes", return_value=dict(pc.MILLER_THEMES)),
                        patch("services.prayer_cards.verses_for", return_value={1: {"ref": "Ps 90:17", "text": "Establish"}})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_needs_login(self):
        for path in ("/gc-admin/prayer-cards", "/gc-admin/prayer-cards/new", "/gc-admin/prayer-cards/pray"):
            self.assertEqual(self.app.test_client().get(path).status_code, 302, path)

    def test_opens_on_today_with_its_category(self):
        body = self.client.get("/gc-admin/prayer-cards").get_data(as_text=True)
        self.assertIn(">Prayer Cards</span>", body)
        self.assertIn('class="admin-back" href="/gc-admin/me"', body)
        self.assertIn("Friday: Work and coworkers", body)
        self.assertIn('class="pc-tab is-on is-today"', body)
        self.assertIn("Pray today", body)
        self.assertIn('<span class="pc-count">1/3</span>', body)
        self.assertIn("Prayer 1", body)
        self.assertNotIn("Prayer 3", body)  # Monday's
        self.assertIn("Ps 90:17", body)  # the devotion's verse
        self.assertIn(">Every day</span>", body)
        page = body.split('class="container pc"', 1)[1]
        for gone in ("His Promises", "Kind of card", "Today</a>", "Every day <span"):
            self.assertNotIn(gone, page)

    def test_another_day(self):
        body = self.client.get("/gc-admin/prayer-cards?day=mon").get_data(as_text=True)
        self.assertIn("Monday: Church, small group, missions", body)
        self.assertIn("Prayer 3", body)
        self.assertNotIn("Ps 90:17", body)  # verses are today's

    def test_new_form_is_one_box(self):
        body = self.client.get("/gc-admin/prayer-cards/new?day=sat").get_data(as_text=True)
        self.assertIn('name="ask"', body)
        self.assertIn("Pray this every day", body)
        self.assertIn('name="day" value="sat"', body)
        for gone in ('name="title"', 'name="verse_ref"', 'name="desire_id"', 'name="kind"'):
            self.assertNotIn(gone, body)

    def test_create_on_a_day_or_every_day(self):
        with patch("services.prayer_cards.create_card", return_value=5) as create:
            resp = self.client.post("/gc-admin/prayer-cards/new", data={"csrf_token": "tok", "ask": "Peace", "day": "sat"})
            self.client.post("/gc-admin/prayer-cards/new",
                             data={"csrf_token": "tok", "ask": "A job", "day": "sat", "every_day": "1"})
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/prayer-cards?day=sat"))
        self.assertEqual(create.call_args_list[0][0][0], {"ask": "Peace", "title": "", "day": "sat"})
        self.assertEqual(create.call_args_list[1][0][0]["day"], "daily")
        resp = self.client.post("/gc-admin/prayer-cards/new", data={"csrf_token": "tok", "ask": "", "day": "sat"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Nothing was saved", resp.get_data(as_text=True))

    def test_edit_folds_an_old_title_into_the_prayer(self):
        old = card(2, "fri", ask="Peace", title="Mom")
        with patch("services.prayer_cards.get_card", return_value=old):
            body = self.client.get("/gc-admin/prayer-cards/2/edit").get_data(as_text=True)
            with patch("services.prayer_cards.update_card") as update:
                self.client.post("/gc-admin/prayer-cards/2/edit",
                                 data={"csrf_token": "tok", "ask": "Mom: Peace", "day": "fri"})
        self.assertIn(">Mom: Peace</textarea>", body)
        self.assertIn('<option value="fri" selected>', body)
        update.assert_called_once_with(2, {"ask": "Mom: Peace", "title": "", "day": "fri"}, partial=True)

    def test_posts_need_csrf(self):
        with patch("services.prayer_cards.create_card") as create:
            self.assertEqual(self.client.post("/gc-admin/prayer-cards/new", data={"ask": "x"}).status_code, 400)
        create.assert_not_called()

    def test_amen_and_retire(self):
        with patch("services.prayer_cards.get_card", return_value=card(1)), \
             patch("services.prayer_cards.mark_prayed") as amen, \
             patch("services.prayer_cards.retire_card") as retire:
            resp = self.client.post("/gc-admin/prayer-cards/action",
                                    data={"csrf_token": "tok", "action": "amen", "card_id": "1", "back": "fri"})
            gone = self.client.post("/gc-admin/prayer-cards/1/edit", data={"csrf_token": "tok", "action": "retire"})
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/prayer-cards#card-1"))
        amen.assert_called_once_with(1, FRIDAY)
        retire.assert_called_once()
        self.assertTrue(gone.headers["Location"].endswith("shelf=retired"))

    def test_pray_mode_shows_one_card_and_moves_on(self):
        body = self.client.get("/gc-admin/prayer-cards/pray").get_data(as_text=True)
        self.assertIn("Prayer 1", body)
        self.assertNotIn("Prayer 4", body)
        self.assertIn("Ps 90:17", body)
        self.assertNotIn("admin-sidebar", body)
        self.assertIn("1 / 3", body)
        with patch("services.prayer_cards.mark_prayed") as amen:
            resp = self.client.post("/gc-admin/prayer-cards/pray",
                                    data={"csrf_token": "tok", "day": "fri", "i": "0", "card_id": "1"})
            self.client.post("/gc-admin/prayer-cards/pray",
                             data={"csrf_token": "tok", "day": "fri", "i": "0", "card_id": "3"})  # not Friday's
        amen.assert_called_once_with(1, FRIDAY)
        self.assertIn("i=1", resp.headers["Location"])
        end = self.client.get("/gc-admin/prayer-cards/pray?i=3").get_data(as_text=True)
        self.assertIn("You prayed 1 of 3 cards today.", end)

    def test_not_on_today_anymore(self):
        # Prayer Cards left Today by request (Jan 2027); it stays in the Faith menu.
        from blueprints.admin.personal import TODAY_TILES
        self.assertNotIn("admin.prayer_cards_index", [t[2] for t in TODAY_TILES])


class ConnectorTests(unittest.TestCase):
    def call(self, name, args):
        return mcp_server.call_tool(name, args, FRIDAY)

    def test_get_today_with_theme_and_verses(self):
        old = card(4, "daily", ask="Peace", title="Mom")
        with patch("services.prayer_cards.active_cards", return_value=cards()[:3] + [old]), \
             patch("services.prayer_cards.themes", return_value=dict(pc.MILLER_THEMES)), \
             patch("services.prayer_cards.verses_for", return_value={1: {"ref": "Ps 90:17", "text": "x"}}):
            out = self.call("get_prayer_cards", {})
        self.assertEqual([c["id"] for c in out["cards"]], [1, 4, 2])
        self.assertEqual(out["weekday_theme"], "Work and coworkers")
        self.assertEqual(out["cards"][0]["verse"]["ref"], "Ps 90:17")
        self.assertIsNone(out["cards"][2]["verse"])
        self.assertEqual(out["cards"][1]["prayer"], "Mom: Peace")
        self.assertTrue(out["cards"][0]["every_day"])
        with self.assertRaises(pc.CardError):
            self.call("get_prayer_cards", {"which": "someday"})

    def test_save_card_verses(self):
        with patch("services.prayer_cards.save_verses", return_value={"saved": [1], "unknown": [9]}) as save:
            out = self.call("save_card_verses", {"verses": [{"card_id": 1, "verse_ref": "Ps 37:4"}]})
        save.assert_called_once_with(FRIDAY, [{"card_id": 1, "verse_ref": "Ps 37:4"}])
        self.assertEqual((out["cards_with_verse"], out["not_found_or_retired"]), ([1], [9]))

    def test_save_new_edit_and_retire(self):
        with patch("services.prayer_cards.create_card", return_value=9) as create, \
             patch("services.prayer_cards.get_card", return_value=card(9, "sat", "Dad's health")):
            out = self.call("save_prayer_card", {"prayer": "Dad's health", "day": "sat"})
        self.assertTrue(out["created"])
        self.assertEqual(create.call_args[0][0], {"day": "sat", "ask": "Dad's health", "title": ""})
        with patch("services.prayer_cards.get_card", side_effect=[card(2), card(2, retired=True)]), \
             patch("services.prayer_cards.update_card") as update, \
             patch("services.prayer_cards.retire_card") as retire:
            out = self.call("save_prayer_card", {"id": 2, "prayer": "Healing", "retire": True, "retired_note": "Healed"})
        update.assert_called_once_with(2, {"ask": "Healing", "title": ""}, partial=True)
        retire.assert_called_once_with(2, "Healed")
        self.assertTrue(out["retired"])
        with patch("services.prayer_cards.get_card", return_value=None):
            with self.assertRaises(pc.CardError):
                self.call("save_prayer_card", {"id": 99, "prayer": "x"})
        with self.assertRaises(pc.CardError):
            self.call("save_prayer_card", {"prayer": "x", "retire": True})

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
                                   "params": {"name": "save_prayer_card", "arguments": {"prayer": ""}}}, lambda: FRIDAY)
        self.assertTrue(reply["result"]["isError"])


class MorningReminderTests(unittest.TestCase):
    def test_morning_prayer_can_open_pray_mode(self):
        app = create_app()
        settings = reminders.normalize({"reminders": {"morning_prayer": {"on": True, "open": "cards"}}})
        self.assertEqual(settings["reminders"]["morning_prayer"]["open"], "cards")
        with app.test_request_context():
            self.assertEqual(reminders.tap_url("morning_prayer", settings, "/gc-admin/prayer"),
                             "/gc-admin/prayer-cards/pray")


if __name__ == "__main__":
    unittest.main()
