import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from app import create_app
from blueprints.admin import mfa as gate
from blueprints.admin.auth import COOKIE_NAME, PENDING_COOKIE, issue_pending_token, issue_token, verify_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services import mfa as mfa_service
from services import reminders, totp

RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890", RFC 6238 test key


class TotpTests(unittest.TestCase):
    def test_rfc6238_vectors(self):
        # RFC 6238 appendix B (SHA-1), last 6 of the 8-digit values.
        self.assertEqual(totp.match(RFC_SECRET, "287082", now=59, window=0), 1)
        self.assertEqual(totp.match(RFC_SECRET, "081804", now=1111111109, window=0), 37037036)
        self.assertEqual(totp.match(RFC_SECRET, "050471", now=1111111111, window=0), 37037037)

    def test_drift_window_and_junk(self):
        self.assertEqual(totp.match(RFC_SECRET, "287 082", now=59 + 30), 1)  # one step late, spaces ok
        self.assertIsNone(totp.match(RFC_SECRET, "287082", now=59 + 90))
        self.assertIsNone(totp.match(RFC_SECRET, "12345", now=59))
        self.assertIsNone(totp.match("", "287082", now=59))

    def test_new_secret_and_uri(self):
        secret = totp.new_secret()
        self.assertEqual(len(secret), 32)
        uri = totp.provisioning_uri(secret, "glad")
        self.assertTrue(uri.startswith("otpauth://totp/GladCodes%3Aglad?"))
        self.assertIn("secret=" + secret, uri)


class SessionStateTests(unittest.TestCase):
    ENABLED = datetime(2026, 11, 16, 12, 0)

    def setUp(self):
        cutoff = patch.object(gate.mfa_service, "sessions_valid_after", return_value=None)
        self.cutoff = cutoff.start()
        self.addCleanup(cutoff.stop)

    def test_sign_out_of_all_devices_ends_older_sessions(self):
        self.cutoff.return_value = self.ENABLED
        with patch.object(gate.mfa_service, "enabled_at", return_value=None):
            self.assertEqual(gate.session_state(self.payload(self.ENABLED - timedelta(seconds=1)), None), "deny")
            self.assertEqual(gate.session_state(self.payload(self.ENABLED), None), "ok")  # the fresh one, same second
        with patch.object(gate.mfa_service, "enabled_at", return_value=self.ENABLED - timedelta(days=9)),              patch.object(gate.mfa_service, "device_trusted", return_value=True):
            # a trusted device still needs a new sign-in
            self.assertEqual(gate.session_state(self.payload(self.ENABLED - timedelta(days=1)), "good"), "deny")

    def payload(self, issued):
        return {"sub": "glad", "iat": int(issued.replace(tzinfo=timezone.utc).timestamp())}

    def test_off_means_ok(self):
        with patch.object(gate.mfa_service, "enabled_at", return_value=None):
            self.assertEqual(gate.session_state(self.payload(self.ENABLED), None), "ok")

    def test_devices_signed_in_before_mfa_get_registered(self):
        with patch.object(gate.mfa_service, "enabled_at", return_value=self.ENABLED):
            self.assertEqual(gate.session_state(self.payload(self.ENABLED - timedelta(days=3)), None), "trust")
            # A newer session without a device cookie skipped the code step.
            self.assertEqual(gate.session_state(self.payload(self.ENABLED + timedelta(minutes=1)), None), "deny")

    def test_removed_device_is_signed_out(self):
        with patch.object(gate.mfa_service, "enabled_at", return_value=self.ENABLED), \
             patch.object(gate.mfa_service, "device_trusted", return_value=False):
            self.assertEqual(gate.session_state(self.payload(self.ENABLED - timedelta(days=3)), "old-token"), "deny")
        with patch.object(gate.mfa_service, "enabled_at", return_value=self.ENABLED), \
             patch.object(gate.mfa_service, "device_trusted", return_value=True):
            self.assertEqual(gate.session_state(self.payload(self.ENABLED + timedelta(days=3)), "good"), "ok")


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.client.set_cookie(CSRF_COOKIE_NAME, "t")

    def cookies(self, resp):
        return {h.split("=", 1)[0]: h for h in resp.headers.getlist("Set-Cookie")}

    def test_pending_token_is_never_a_session(self):
        with self.app.app_context():
            self.assertIsNone(verify_token(issue_pending_token("glad", True)))
            self.assertIsNotNone(verify_token(issue_token("glad")))

    @patch("blueprints.admin.routes.is_rate_limited", return_value=False)
    @patch("blueprints.admin.routes.verify_credentials", return_value=True)
    @patch("blueprints.admin.routes.clear_attempts")
    @patch("blueprints.admin.routes.needs_code", return_value=True)
    def test_new_device_goes_to_code_step(self, *_):
        resp = self.client.post("/gc-admin/login", data={"csrf_token": "t", "username": "glad", "password": "pw",
                                                         "remember": "1"})
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/login/verify"))
        cookies = self.cookies(resp)
        self.assertIn(PENDING_COOKIE, cookies)
        self.assertNotIn(COOKIE_NAME, cookies)  # no session until the code
        self.assertIn("HttpOnly", cookies[PENDING_COOKIE])

    @patch("blueprints.admin.routes.is_rate_limited", return_value=False)
    @patch("blueprints.admin.routes.verify_credentials", return_value=True)
    @patch("blueprints.admin.routes.clear_attempts")
    @patch("blueprints.admin.routes.needs_code", return_value=False)
    def test_trusted_device_skips_code(self, *_):
        resp = self.client.post("/gc-admin/login", data={"csrf_token": "t", "username": "glad", "password": "pw"})
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/me"))
        self.assertIn(COOKIE_NAME, self.cookies(resp))

    def test_code_step_without_password_step_goes_to_login(self):
        resp = self.client.get("/gc-admin/login/verify")
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/login"))

    def start_pending(self, remember=True):
        with self.app.app_context():
            self.client.set_cookie(PENDING_COOKIE, issue_pending_token("glad", remember))

    @patch("blueprints.admin.mfa.is_rate_limited", return_value=False)
    @patch("blueprints.admin.mfa.clear_attempts")
    @patch("blueprints.admin.mfa.mfa_service.trust_device", return_value="DEVICE-TOKEN")
    @patch("blueprints.admin.mfa.mfa_service.verify_code", return_value=True)
    def test_right_code_signs_in_and_trusts_device(self, verify, trust, *_):
        self.start_pending()
        resp = self.client.post("/gc-admin/login/verify", data={"csrf_token": "t", "code": "123456"},
                                headers={"User-Agent": "Mozilla/5.0 (Linux; Android 15) Chrome/140.0 Mobile"})
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/me"))
        cookies = self.cookies(resp)
        self.assertIn(COOKIE_NAME, cookies)
        self.assertIn(f"Max-Age={30 * 24 * 3600}", cookies[COOKIE_NAME])  # remember carried through
        self.assertIn("gc_device=DEVICE-TOKEN", cookies["gc_device"])
        self.assertIn("HttpOnly", cookies["gc_device"])
        verify.assert_called_once_with("glad", "123456")
        trust.assert_called_once_with("glad", "Chrome on Android")

    @patch("blueprints.admin.mfa.is_rate_limited", return_value=False)
    @patch("blueprints.admin.mfa.record_failed_attempt")
    @patch("blueprints.admin.mfa.mfa_service.verify_code", return_value=False)
    def test_wrong_code_is_counted(self, _, record, __):
        self.start_pending()
        resp = self.client.post("/gc-admin/login/verify", data={"csrf_token": "t", "code": "000000"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("work", resp.get_data(as_text=True))
        self.assertNotIn(COOKIE_NAME, self.cookies(resp))
        record.assert_called_once_with("127.0.0.1", "glad")

    @patch("blueprints.admin.mfa.is_rate_limited", return_value=True)
    @patch("blueprints.admin.mfa.mfa_service.verify_code")
    def test_code_step_is_rate_limited(self, verify, _):
        self.start_pending()
        body = self.client.post("/gc-admin/login/verify", data={"csrf_token": "t", "code": "1"}).get_data(as_text=True)
        self.assertIn("Too many attempts", body)
        self.assertFalse(verify.called)

    @patch("blueprints.admin.mfa.session_state", return_value="trust")
    @patch("blueprints.admin.mfa.mfa_service.trust_device", return_value="NEW-DEVICE")
    def test_signed_in_device_is_registered_automatically(self, trust, _):
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        with patch("blueprints.admin.connector.oauth.connection_status",
                   return_value={"connected": False, "last_used": None}),              patch("blueprints.admin.connector.tracking") as t, patch("blueprints.admin.connector.trivia_agent.token", return_value=None), patch("blueprints.admin.connector.trivia.last_gemini_day", return_value=None):
            t.ingest_token.return_value = None
            t.tracking_status.return_value = {"last_sleep": None, "last_app": None}
            t.TRACKED_APP = "Instagram"
            resp = self.client.get("/gc-admin/connectors")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("gc_device=NEW-DEVICE", self.cookies(resp)["gc_device"])
        trust.assert_called_once()

    @patch("blueprints.admin.mfa.session_state", return_value="deny")
    def test_denied_session_is_silently_sent_to_login(self, _):
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        resp = self.client.get("/gc-admin/me")
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/login"))


class ServiceTests(unittest.TestCase):
    """Replay guard and one-time recovery codes, with the DB mocked."""

    def setUp(self):
        self.app = create_app()
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.addCleanup(self.ctx.pop)

    def user(self, **extra):
        return dict({"id": 1, "username": "glad", "totp_secret": RFC_SECRET, "totp_pending_secret": None,
                     "totp_enabled_at": datetime(2026, 1, 1), "totp_last_counter": 0}, **extra)

    def fake_transaction(self, rowcount):
        cursor = MagicMock(rowcount=rowcount)
        cm = MagicMock()
        cm.__enter__.return_value = cursor
        return cm, cursor

    def test_code_used_twice_is_refused(self):
        cm, cursor = self.fake_transaction(rowcount=0)  # counter already moved past it
        with patch.object(mfa_service, "_user", return_value=self.user()), \
             patch.object(mfa_service, "transaction", return_value=cm), \
             patch.object(mfa_service.totp, "match", return_value=55):
            self.assertFalse(mfa_service.verify_code("glad", "123456"))
        sql, params = cursor.execute.call_args[0]
        self.assertIn("totp_last_counter < %s", sql)
        self.assertEqual(params, (55, 1, 55))

    def test_recovery_code_is_hashed_and_burned(self):
        cm, cursor = self.fake_transaction(rowcount=1)
        with patch.object(mfa_service, "_user", return_value=self.user()), \
             patch.object(mfa_service, "transaction", return_value=cm), \
             patch.object(mfa_service.totp, "match", return_value=None):
            self.assertTrue(mfa_service.verify_code("glad", "A1B2C3-D4E5F6"))
        sql, params = cursor.execute.call_args[0]
        self.assertIn("used_at IS NULL", sql)
        self.assertEqual(params[2], mfa_service._hash("a1b2c3d4e5f6"))
        self.assertNotIn("a1b2c3d4e5f6", str(params))

    def test_off_means_no_code_accepted(self):
        with patch.object(mfa_service, "_user", return_value=self.user(totp_secret=None)):
            self.assertFalse(mfa_service.verify_code("glad", "287082"))

    def test_device_labels(self):
        self.assertEqual(gate.device_label("Mozilla/5.0 (Windows NT 10.0) AppleWebKit Chrome/140 Safari/537 Edg/140"),
                         "Edge on Windows")
        self.assertEqual(gate.device_label("Mozilla/5.0 (Linux; Android 15) SamsungBrowser/28 Chrome/130"),
                         "Samsung Internet on Android")
        self.assertEqual(gate.device_label(""), "Browser")



class SecurityPageButtonsTests(unittest.TestCase):
    """Sign-in & devices: Sign out of all devices."""

    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.client.set_cookie(CSRF_COOKIE_NAME, "t")
        for target, value in (("session_state", "ok"), ("mfa_service.enabled_at", None),
                              ("mfa_service.pending_secret", "JBSWY3DPEHPK3PXP")):
            p = patch(f"blueprints.admin.mfa.{target}", return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def sign_in(self, remember):
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad", remember))

    def test_page_shows_sign_out_all(self):
        self.sign_in(False)
        body = self.client.get("/gc-admin/security").get_data(as_text=True)
        self.assertIn('value="sign_out_all"', body)
        self.assertNotIn('value="test_push"', body)  # lives on Settings → Notifications

    @patch("blueprints.admin.mfa.mfa_service.end_all_sessions")
    def test_sign_out_all_keeps_this_device_signed_in(self, end_all):
        self.sign_in(True)
        resp = self.client.post("/gc-admin/security", data={"csrf_token": "t", "action": "sign_out_all"})
        end_all.assert_called_once_with("glad")
        self.assertIn("signed out everywhere except here", resp.get_data(as_text=True))
        cookie = [h for h in resp.headers.getlist("Set-Cookie") if h.startswith(COOKIE_NAME + "=")][0]
        self.assertIn("HttpOnly", cookie)
        self.assertIn(f"Max-Age={30 * 24 * 3600}", cookie)  # still a remembered session

    @patch("blueprints.admin.mfa.mfa_service.end_all_sessions")
    def test_sign_out_all_needs_csrf(self, end_all):
        self.sign_in(False)
        self.assertEqual(self.client.post("/gc-admin/security", data={"action": "sign_out_all"}).status_code, 400)
        end_all.assert_not_called()

if __name__ == "__main__":
    unittest.main()


class DeliverTests(unittest.TestCase):
    """push.deliver says what happened per device; expired ones are removed."""

    def test_results_per_device(self):
        from pywebpush import WebPushException
        from services import push
        subs = [{"id": i, "endpoint": f"https://fcm/{i}", "p256dh": "k", "auth": "a", "user_agent": "ua",
                 "created_at": None} for i in (1, 2, 3, 4)]
        def fake_webpush(subscription_info, **_):
            code = {"https://fcm/2": 410, "https://fcm/3": 403, "https://fcm/4": 500}.get(subscription_info["endpoint"])
            if code:
                raise WebPushException("no", response=MagicMock(status_code=code))
        app = create_app()
        app.config.update(VAPID_PUBLIC_KEY="pub", VAPID_PRIVATE_KEY="priv")
        with app.app_context(), patch("services.push.query", return_value=subs),              patch("services.push.execute") as execute, patch("pywebpush.webpush", side_effect=fake_webpush):
            results = push.deliver("t", "b", "/u", tag="test")
            self.assertEqual([r["result"] for r in results], ["sent", "expired", "rejected", "error"])
            execute.assert_called_once()  # only the expired one is deleted
            self.assertEqual(push.send_to_all("t", "b", "/u"), 1)


class NotificationsPageTests(unittest.TestCase):
    """Settings → Notifications: this device's switch, Send test notification
    and what each device said."""
    PHONE = {"id": 1, "user_agent": "Mozilla/5.0 (Linux; Android 14) Chrome/131.0 Mobile Safari/537.36",
             "created_at": datetime(2026, 12, 1, 8, 0)}

    def setUp(self):
        self.app = create_app()
        self.app.config.update(TESTING=True, VAPID_PUBLIC_KEY="pub", VAPID_PRIVATE_KEY="priv")
        self.client = self.app.test_client()
        self.client.set_cookie(CSRF_COOKIE_NAME, "t")
        for target, kwargs in (("blueprints.admin.mfa.session_state", {"return_value": "ok"}),
                               ("blueprints.admin.app_shell.push.list_devices", {"return_value": [self.PHONE]}),
                               ("blueprints.admin.app_shell.reminders.load_settings", {"side_effect": reminders.defaults})):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))

    def post(self):
        return self.client.post("/gc-admin/notifications", data={"csrf_token": "t", "action": "test_push"}).get_data(as_text=True)

    def test_page_lists_devices_and_buttons(self):
        body = self.client.get("/gc-admin/notifications").get_data(as_text=True)
        self.assertIn("<strong>Chrome on Android</strong>", body)
        self.assertIn('id="pushBtn"', body)
        self.assertIn('value="test_push"', body)
        self.assertIn("sameKey(sub)", body)  # a subscription made with an old key is replaced
        self.assertIn('href="/gc-admin/notifications" class="active"', body)  # in the Settings menu

    @patch("blueprints.admin.app_shell.push.deliver")
    def test_send_test_notification_reports_each_device(self, deliver):
        deliver.return_value = [dict(self.PHONE, result="sent", status=None), dict(self.PHONE, result="sent", status=None)]
        self.assertIn("Test sent to 2 devices.", self.post())
        self.assertEqual(deliver.call_args.kwargs["tag"], "test")
        deliver.return_value = [dict(self.PHONE, result="rejected", status=403)]
        body = self.post()
        self.assertIn("reach any device.", body)
        self.assertIn("set up with an old key", body)
        self.assertIn("(403)", body)
        deliver.return_value = []
        self.assertIn("No device has notifications on.", self.post())

    @patch("blueprints.admin.app_shell.push.deliver")
    def test_needs_csrf(self, deliver):
        resp = self.client.post("/gc-admin/notifications", data={"action": "test_push"})
        self.assertEqual(resp.status_code, 400)
        deliver.assert_not_called()

    @patch("blueprints.admin.app_shell.reminders.save_settings")
    def test_schedule_lists_every_reminder_and_saves(self, save):
        body = self.client.get("/gc-admin/notifications").get_data(as_text=True)
        for key in reminders.BY_KEY:
            self.assertIn(f'name="on_{key}"', body)
        self.assertIn('name="times_water" value="13:00"', body)
        self.assertIn("As soon as Claude Duet saves it", body)
        self.client.post("/gc-admin/notifications", data={
            "csrf_token": "t", "action": "save_schedule", "on_water": "1",
            "times_water": ["09:30", "", "15:00"], "quiet_from": "23:00", "quiet_until": "07:00"})
        saved = save.call_args[0][0]
        self.assertEqual(saved["reminders"]["water"], {"on": True, "times": ["09:30", "", "15:00"]})
        self.assertFalse(saved["reminders"]["morning_prayer"]["on"])  # unticked switch = off
        self.assertEqual(saved["quiet"], {"from": "23:00", "until": "07:00"})


class ReturnAfterSignInTests(unittest.TestCase):
    """A signed-out visit (e.g. a tapped notification) lands on its page after sign-in."""

    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def test_signed_out_visit_remembers_the_page_without_a_query_param(self):
        resp = self.client.get("/gc-admin/food?date=2026-12-05")
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/login"))  # login URL stays bare
        cookie = [h for h in resp.headers.getlist("Set-Cookie") if h.startswith("gc_next=")][0]
        self.assertIn("/gc-admin/food?date=2026-12-05", cookie)
        self.assertIn("HttpOnly", cookie)

    def test_sign_in_goes_to_the_remembered_page_only_if_it_is_safe(self):
        cases = {"/gc-admin/prayer": "/gc-admin/prayer", "/gc-admin/water?x=1": "/gc-admin/water?x=1",
                 "https://evil.example/": "/gc-admin/me", "//evil.example": "/gc-admin/me",
                 "/gc-admin/logout": "/gc-admin/me", "/gc-admin/\\evil": "/gc-admin/me", "": "/gc-admin/me"}
        for remembered, expected in cases.items():
            with self.app.test_request_context(headers={"Cookie": f"gc_next={remembered}"}):
                resp = gate.finish_sign_in("glad", False)
            self.assertEqual(resp.headers["Location"], expected, remembered)
            self.assertTrue(any(h.startswith("gc_next=;") for h in resp.headers.getlist("Set-Cookie")))
