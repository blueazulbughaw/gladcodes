import json
import unittest
from datetime import date, datetime
from unittest.mock import patch

from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services.push import generate_vapid_keypair
from services import reminders


class InstallableAppTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.anon = self.app.test_client()
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        self.client.set_cookie(CSRF_COOKIE_NAME, "test-csrf")

    def test_manifest_and_sw_load_without_a_session(self):
        resp = self.anon.get("/gc-admin/manifest.webmanifest")
        self.assertEqual(resp.status_code, 200)
        manifest = json.loads(resp.get_data(as_text=True))
        self.assertEqual(manifest["start_url"], "/gc-admin/me")
        self.assertEqual(manifest["id"], "/gc-admin/today")  # unchanged, so installed copies stay the same app
        self.assertEqual(manifest["scope"], "/gc-admin/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(resp.headers["X-Robots-Tag"], "noindex, nofollow")

        sw = self.anon.get("/gc-admin/sw.js")
        self.assertEqual(sw.status_code, 200)
        self.assertIn("javascript", sw.headers["Content-Type"])
        self.assertIn('addEventListener("push"', sw.get_data(as_text=True))
        self.assertIn('badge: "/static/icons/badge-96.png', sw.get_data(as_text=True))
        # A tap opens the notification's own page, even when navigate() is refused.
        self.assertIn('win.postMessage({ type: "open-url", url })', sw.get_data(as_text=True))

    def test_login_page_stays_bare(self):
        body = self.anon.get("/gc-admin/login").get_data(as_text=True)
        self.assertNotIn("manifest", body)
        self.assertNotIn("serviceWorker", body)
        self.assertNotIn("installBanner", body)

    def test_push_endpoints_still_require_login(self):
        resp = self.anon.post("/gc-admin/push/subscribe", data={"endpoint": "https://x"})
        self.assertEqual(resp.status_code, 302)

    @patch("blueprints.admin.app_shell.save_subscription")
    def test_subscribe_validates_and_saves(self, mock_save):
        bad = self.client.post("/gc-admin/push/subscribe", data={"csrf_token": "test-csrf", "endpoint": "http://insecure", "p256dh": "k", "auth": "a"})
        self.assertEqual(bad.status_code, 400)
        mock_save.assert_not_called()
        ok = self.client.post("/gc-admin/push/subscribe", data={
            "csrf_token": "test-csrf", "endpoint": "https://fcm.googleapis.com/fcm/send/abc", "p256dh": "key", "auth": "secret"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(mock_save.call_args[0][:3], ("https://fcm.googleapis.com/fcm/send/abc", "key", "secret"))

    def test_subscribe_without_csrf_is_rejected(self):
        resp = self.client.post("/gc-admin/push/subscribe", data={"endpoint": "https://x", "p256dh": "k", "auth": "a"})
        self.assertEqual(resp.status_code, 400)


class ReminderScheduleTests(unittest.TestCase):
    """services/reminders.py: settings, what's due, what's done."""
    NOW = datetime(2026, 10, 16, 6, 5)

    def test_settings_fill_defaults_and_drop_junk(self):
        s = reminders.normalize({"reminders": {"water": {"on": False, "times": ["16:00", "bad", "09:00", "16:00"]},
                                               "bogus": {"on": True}},
                                 "quiet": {"from": "23:00", "until": "nope"}})
        self.assertEqual(s["reminders"]["water"], {"on": False, "times": ["09:00", "16:00"]})
        self.assertNotIn("bogus", s["reminders"])
        self.assertEqual(s["reminders"]["morning_prayer"], {"on": True, "times": ["06:00"], "open": "page"})
        self.assertEqual(s["quiet"], {"from": "23:00", "until": "06:00"})
        self.assertEqual(reminders.normalize(None), reminders.defaults())

    def test_quiet_hours_wrap_past_midnight(self):
        quiet = {"from": "22:00", "until": "06:00"}
        for hhmm, expect in (("23:30", True), ("02:00", True), ("06:00", False), ("13:00", False)):
            h, m = map(int, hhmm.split(":"))
            self.assertEqual(reminders.in_quiet_hours(datetime(2026, 1, 1, h, m), quiet), expect, hhmm)

    def test_due_for_an_hour_after_its_time_unless_done(self):
        s = reminders.defaults()
        keys = lambda now, entry=None, meds=0: [k for k, *_ in reminders.due_timed(now, s, entry, meds, declared=True)]
        self.assertEqual(keys(self.NOW), ["morning_prayer"])
        self.assertEqual(keys(self.NOW, {"morning_prayer": 1}), [])
        self.assertEqual(keys(datetime(2026, 10, 16, 7, 5)), [])          # missed by over an hour: stale
        self.assertEqual(keys(datetime(2026, 10, 16, 5, 59)), [])         # not yet
        s["reminders"]["morning_prayer"]["on"] = False
        self.assertEqual(keys(self.NOW), [])
        self.assertEqual(keys(datetime(2026, 10, 16, 8, 10), meds=2), ["medicine"])
        self.assertEqual(keys(datetime(2026, 10, 16, 8, 10), meds=0), [])

    def test_each_reminder_knows_when_it_is_done(self):
        done = reminders.is_done
        self.assertFalse(done("water", {"water_glasses": 1}, 1, 4))      # 1st of 4 times: needs 2
        self.assertTrue(done("water", {"water_glasses": 2}, 1, 4))
        self.assertFalse(done("water", {"water_glasses": 7}, 4, 4))      # last time: the full 8
        self.assertTrue(done("lunch", {"food_lunch": "Soup"}, 1, 1))
        self.assertFalse(done("dinner", {"food_dinner": "  "}, 1, 1))
        self.assertTrue(done("emotions", {"mood": 4}, 1, 1))
        self.assertTrue(done("learnings", {"learnings": None, "reading": "DDIA", "win": None}, 1, 1))
        self.assertFalse(done("evening_prayer", None, 1, 1))

    def test_medicines_left_skips_as_needed_and_not_due(self):
        day = date(2026, 10, 16)
        meds = [{"id": 1, "frequency": "daily", "doses": 2}, {"id": 2, "frequency": "as_needed", "doses": 1},
                {"id": 3, "frequency": "weekly", "doses": 1}]
        due = lambda med, d: med["id"] != 3
        self.assertEqual(reminders.medicines_left(meds, {(1, day): {1}}, day, due), 1)
        self.assertEqual(reminders.medicines_left(meds, {(1, day): {1, 2}}, day, due), 0)

    def test_every_reminder_has_a_message(self):
        for key in reminders.BY_KEY:
            title, body = reminders.message(key, {"water_glasses": 3}, 2)
            self.assertTrue(title and body, key)
        self.assertIn("3 of 8", reminders.message("water", {"water_glasses": 3})[1])


class VapidKeyTests(unittest.TestCase):
    def test_generated_keys_load_in_pywebpush(self):
        from py_vapid import Vapid

        public, private = generate_vapid_keypair()
        self.assertIsNotNone(Vapid.from_string(private).private_key)
        self.assertEqual(len(public), 87)  # 65 raw bytes, base64url


class ReminderTickTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config.update(TESTING=True, VAPID_PUBLIC_KEY="pub", VAPID_PRIVATE_KEY="priv")
        self.client = self.app.test_client()

    def _tick(self, when, entry=None, trivia_cards=(), claimed=True, settings=None, praise=0, declared=True):
        with patch("blueprints.admin.app_shell.local_now", return_value=when), \
             patch("blueprints.admin.app_shell.faithfulness.praise_count", return_value=praise), \
             patch("blueprints.admin.app_shell.query_one", return_value=entry), \
             patch("blueprints.admin.app_shell.declarations.all_rows", return_value=[{"id": 1}]), \
             patch("blueprints.admin.app_shell.planner.is_ticked", return_value=declared), \
             patch("blueprints.admin.app_shell.reminders.load_settings", return_value=settings or reminders.defaults()), \
             patch("blueprints.admin.app_shell.trivia.get_trivia", return_value=list(trivia_cards)), \
             patch("blueprints.admin.app_shell.tracking") as t, \
             patch("blueprints.admin.app_shell.reminders.claim", return_value=claimed) as claim, \
             patch("blueprints.admin.app_shell.send_to_all", return_value=1) as send:
            t.active_medications.return_value = []
            resp = self.client.get("/gc-admin/reminders/tick")
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.get_data(), b"")
        return claim, send

    def test_morning_prayer_sends_once_without_a_session(self):
        claim, send = self._tick(datetime(2026, 10, 16, 6, 5))
        claim.assert_called_once_with(date(2026, 10, 16), "morning_prayer@06:00")
        self.assertEqual(send.call_args[1]["tag"], "morning_prayer")
        self.assertEqual(send.call_args[0][2], "/gc-admin/prayer")

    def test_declarations_at_seven_until_they_are_read(self):
        claim, send = self._tick(datetime(2026, 10, 16, 7, 5), {"morning_prayer": 1}, declared=False)
        claim.assert_called_once_with(date(2026, 10, 16), "declarations@07:00")
        self.assertEqual(send.call_args[0][2], "/gc-admin/me#declarations")
        _, send = self._tick(datetime(2026, 10, 16, 7, 5), {"morning_prayer": 1})
        send.assert_not_called()

    def test_praise_report_reminder_skipped_once_one_is_written(self):
        claim, send = self._tick(datetime(2026, 10, 16, 21, 20), {"night_prayer": 1, "learnings": "x"})
        claim.assert_called_once_with(date(2026, 10, 16), "praise_report@21:15")
        self.assertEqual(send.call_args[0][:3], ("Praise report ✨", "What did God do today? And what are you grateful for?",
                                                 "/gc-admin/praise"))
        claim, send = self._tick(datetime(2026, 10, 16, 21, 20), {"night_prayer": 1, "learnings": "x"}, praise=1)
        claim.assert_not_called()
        send.assert_not_called()

    def test_already_claimed_is_not_resent(self):
        _, send = self._tick(datetime(2026, 10, 16, 6, 5), claimed=False)
        send.assert_not_called()

    def test_nothing_due_does_nothing(self):
        claim, send = self._tick(datetime(2026, 10, 16, 14, 50))
        claim.assert_not_called()
        send.assert_not_called()

    def test_ready_notifications_held_through_quiet_hours(self):
        entry = {"devotion_markdown": "# Waiting on God", "morning_prayer": 1}
        claim, send = self._tick(datetime(2026, 10, 16, 5, 0), entry, ["card"])    # quiet: held
        send.assert_not_called()
        claim, send = self._tick(datetime(2026, 10, 16, 6, 5), entry, ["card"])    # morning: both go out
        self.assertEqual([c.args[1] for c in claim.call_args_list], ["devotion_ready", "trivia_ready"])
        self.assertEqual([c.kwargs["tag"] for c in send.call_args_list], ["devotion_ready", "trivia_ready"])

    def test_switched_off_ready_notification_is_not_sent(self):
        settings = reminders.defaults()
        settings["reminders"]["trivia_ready"]["on"] = False
        _, send = self._tick(datetime(2026, 10, 16, 14, 50), {"morning_prayer": 1}, ["card"], settings=settings)
        send.assert_not_called()


class NotifyReadyTests(unittest.TestCase):
    """Duet saved today's devotion/trivia: notify right away, never at night."""

    def run_ready(self, now, day, claimed=True):
        app = create_app()
        app.config.update(TESTING=True, VAPID_PUBLIC_KEY="pub", VAPID_PRIVATE_KEY="priv")
        with app.test_request_context(), \
             patch("blueprints.admin.checkin.local_now", return_value=now), \
             patch("services.reminders.load_settings", return_value=reminders.defaults()), \
             patch("services.reminders.claim", return_value=claimed), \
             patch("services.push.send_to_all") as send:
            reminders.notify_ready("devotion_ready", day)
        return send

    def test_sent_at_once_in_the_day(self):
        send = self.run_ready(datetime(2026, 10, 16, 7, 30), date(2026, 10, 16))
        self.assertEqual(send.call_args[0][0], "Today's devotion is ready 📖")
        self.assertEqual(send.call_args[0][2], "/gc-admin/devotion")

    def test_not_at_night_not_for_another_day_not_twice(self):
        send = self.run_ready(datetime(2026, 10, 16, 4, 0), date(2026, 10, 16))
        send.assert_not_called()
        send = self.run_ready(datetime(2026, 10, 16, 9, 0), date(2026, 10, 15))
        send.assert_not_called()
        send = self.run_ready(datetime(2026, 10, 16, 9, 0), date(2026, 10, 16), claimed=False)
        send.assert_not_called()

    def test_a_push_failure_never_breaks_the_save(self):
        with patch("services.push.enabled", side_effect=RuntimeError("boom")):
            reminders.notify_ready("trivia_ready", date(2026, 10, 16))  # no exception


class SchemaSplitTests(unittest.TestCase):
    def test_schema_splits_into_clean_statements(self):
        from database.db import SCHEMA_PATH, schema_statements

        with open(SCHEMA_PATH, encoding="utf-8") as f:
            statements = schema_statements(f.read())
        self.assertTrue(all(not s.lstrip().startswith("--") for s in statements))
        self.assertTrue(any("CREATE TABLE IF NOT EXISTS checkin_app_state" in s for s in statements))
        self.assertFalse(any("DROP DATABASE" in s.upper() for s in statements))


if __name__ == "__main__":
    unittest.main()


import mfa_stub  # noqa: E402  (authenticator check needs the DB; see test_mfa.py)


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


class PraiseReminderChoiceTests(ReminderTickTests):
    def test_grateful_list_also_counts_as_done(self):
        claim, send = self._tick(datetime(2026, 10, 16, 21, 20),
                                 {"night_prayer": 1, "learnings": "x", "grateful": "Rest and sunshine"})
        claim.assert_not_called()
        send.assert_not_called()

    def test_tap_opens_the_page_or_a_new_claude_chat(self):
        settings = reminders.defaults()
        self.assertEqual(settings["reminders"]["praise_report"]["open"], "page")
        settings["reminders"]["praise_report"]["open"] = "claude"
        _, send = self._tick(datetime(2026, 10, 16, 21, 20), {"night_prayer": 1, "learnings": "x"}, settings=settings)
        url = send.call_args[0][2]
        self.assertEqual(url, "https://claude.ai/new?q=Evening%20check-in%3A%20I%20want%20to%20share%20my%20praise"
                              "%20report%20and%20what%20I%27m%20grateful%20for%20today.")

    def test_open_choice_is_normalized(self):
        self.assertEqual(reminders.normalize({"reminders": {"praise_report": {"on": True, "open": "evil"}}})
                         ["reminders"]["praise_report"]["open"], "page")
        self.assertEqual(reminders.normalize({"reminders": {"praise_report": {"on": True, "open": "claude"}}})
                         ["reminders"]["praise_report"]["open"], "claude")
        self.assertNotIn("open", reminders.normalize({})["reminders"]["water"])

    def test_service_worker_opens_outside_urls_in_a_new_window(self):
        sw = self.client.get("/gc-admin/sw.js").get_data(as_text=True)
        rule = "if (!url.startsWith(self.registration.scope)) return clients.openWindow(url);"
        self.assertIn(rule, sw)
        self.assertLess(sw.index(rule), sw.index("clients.matchAll"))  # before any admin window is touched
