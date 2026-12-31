"""2027 Planner: services/planner.py and the /gc-admin/planner pages."""
import io
import json
import unittest
from datetime import date, datetime
from unittest.mock import patch

import mfa_stub
from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services import planner

PAGE = "<!DOCTYPE html><html><head><style>:root{--b:red}</style></head><body><script>1</script></body></html>"


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


class ServiceTests(unittest.TestCase):
    def test_devotion_ticks_are_never_stored(self):
        clean = planner.clean_doc("ticks", {"c0105": 1, "y1_3": 1, "c1231": 1, "conf": 1})
        self.assertEqual(clean, {"y1_3": 1, "conf": 1})

    def test_other_docs_keep_everything(self):
        self.assertEqual(planner.clean_doc("set", '{"job": "plan"}'), {"job": "plan"})

    def test_rejects_bad_input(self):
        for key, data in (("../x", {}), ("", {}), ("a" * 65, {}), ("ticks", []), ("ticks", "nope"),
                          ("ticks", None), ("big", {"x": "y" * planner.MAX_DOC_BYTES})):
            with self.assertRaises(planner.PlannerError):
                planner.clean_doc(key, data)

    def test_file_checks(self):
        for raw in (b"", b"\xff\xfe", b"just text", b"x" * (planner.MAX_FILE_BYTES + 1)):
            with self.assertRaises(planner.PlannerError):
                planner.save_file(raw)
        with patch("services.planner.execute") as execute:
            planner.save_file(PAGE.encode())
        self.assertEqual(execute.call_args[0][1][:2], ("planner", PAGE))

    def test_devotion_days_follow_my_dashboard(self):
        rows = [
            {"checkin_date": date(2027, 1, 2), "devotion_thoughts": "Mine", "bible_passage": "Ps 23", "devotion_markdown": ""},
            {"checkin_date": date(2027, 1, 3), "devotion_thoughts": "", "bible_passage": "Ps 1", "devotion_markdown": "x"},
            {"checkin_date": date(2027, 1, 4), "devotion_thoughts": None, "bible_passage": None, "devotion_markdown": None},
        ]
        with patch("services.planner.query", return_value=rows):
            self.assertEqual(planner.devotion_days(2027), ["2027-01-02"])

    def test_merged_ticks_come_from_devotions(self):
        stored = [{"doc_key": "ticks", "data": json.dumps({"c0101": 1, "y1_3": 1})},
                  {"doc_key": "set", "data": json.dumps({"job": "plan"})},
                  {"doc_key": "bad", "data": "not json"}]
        with patch("services.planner.query", return_value=stored), \
             patch("services.planner.devotion_days", return_value=["2027-01-05"]):
            docs = planner.merged_docs(2027)
        self.assertEqual(docs["ticks"], {"y1_3": 1, "c0105": 1})
        self.assertEqual(docs["set"], {"job": "plan"})
        self.assertNotIn("bad", docs)

    def test_applied_by_day(self):
        with patch("services.planner.query", return_value=[{"applied_on": date(2027, 1, 4), "n": 6}]):
            self.assertEqual(planner.applied_by_day(2027), {"2027-01-04": 6})


class PageTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        self.client.set_cookie(CSRF_COOKIE_NAME, "tok")

    def test_needs_login(self):
        for path in ("/gc-admin/planner", "/gc-admin/planner/file", "/gc-admin/planner/state"):
            self.assertEqual(self.app.test_client().get(path).status_code, 302, path)

    def test_empty_page_asks_for_the_file(self):
        with patch("services.planner.get_file", return_value=None):
            body = self.client.get("/gc-admin/planner").get_data(as_text=True)
        self.assertIn("Upload the planner file", body)
        self.assertNotIn("planner-host.js", body)
        self.assertIn(">2027 Planner</span>", body)  # menu link
        self.assertIn('class="admin-back" href="/gc-admin/me"', body)

    def test_page_with_file_loads_the_host(self):
        row = {"body": PAGE, "updated_at": datetime(2026, 12, 31)}
        with patch("services.planner.get_file", return_value=row):
            body = self.client.get("/gc-admin/planner").get_data(as_text=True)
            raw = self.client.get("/gc-admin/planner/file")
        self.assertIn("planner-host.js", body)
        self.assertIn('data-state-url="/gc-admin/planner/state"', body)
        self.assertNotIn(":root{--b:red}", body)  # the file is fetched, not inlined
        self.assertEqual(raw.mimetype, "text/plain")
        self.assertEqual(raw.get_data(as_text=True), PAGE)
        self.assertEqual(raw.headers["Cache-Control"], "no-store")

    def test_upload(self):
        with patch("services.planner.save_file") as save:
            resp = self.client.post("/gc-admin/planner/file", data={
                "csrf_token": "tok", "file": (io.BytesIO(PAGE.encode()), "planner.html")},
                content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 302)
        save.assert_called_once()

    def test_upload_refuses_other_files(self):
        with patch("services.planner.save_file") as save, \
             patch("services.planner.get_file", return_value=None):
            resp = self.client.post("/gc-admin/planner/file", data={
                "csrf_token": "tok", "file": (io.BytesIO(b"{}"), "notes.json")},
                content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("isn&#39;t an .html file", resp.get_data(as_text=True))
        save.assert_not_called()

    def test_state_and_save(self):
        with patch("services.planner.merged_docs", return_value={"ticks": {"c0101": 1}}), \
             patch("services.planner.applied_by_day", return_value={"2027-01-04": 3}):
            state = self.client.get("/gc-admin/planner/state").get_json()
        self.assertEqual(state, {"docs": {"ticks": {"c0101": 1}}, "applied": {"2027-01-04": 3}})
        with patch("services.planner.execute") as execute:
            ok = self.client.post("/gc-admin/planner/state/ticks",
                                  data={"csrf_token": "tok", "data": json.dumps({"c0101": 1, "y1_3": 1})})
            bad = self.client.post("/gc-admin/planner/state/ticks", data={"csrf_token": "tok", "data": "[]"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(json.loads(execute.call_args[0][1][1]), {"y1_3": 1})
        self.assertEqual(bad.status_code, 400)

    def test_save_needs_csrf(self):
        with patch("services.planner.execute") as execute:
            resp = self.client.post("/gc-admin/planner/state/ticks", data={"data": "{}"})
        self.assertEqual(resp.status_code, 400)
        execute.assert_not_called()
