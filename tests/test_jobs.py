"""Job search tracker: services/jobs.py, the /gc-admin/jobs page, and the
connector's job tools (list_applications, add_application, update_application)."""
import io
import json
import unittest
from datetime import date, datetime
from unittest.mock import patch

from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services import jobs, mcp_server

TODAY = date(2026, 12, 3)
ROW = {"id": 7, "company": "Acme", "role": "Senior TPM", "location": "Remote", "pay_min": 150000, "pay_max": 180000,
       "fit": 8, "status": "Applied", "applied_on": date(2026, 12, 1), "posted_on": None, "last_update": date(2026, 12, 1),
       "next_step": "Wait for recruiter", "job_url": "https://acme.example/jobs/1", "resume": None, "source": "LinkedIn"}


class CleanTests(unittest.TestCase):
    def test_required_and_defaults(self):
        values = jobs.clean({"company": " Acme ", "role": "TPM"})
        self.assertEqual(values, {"company": "Acme", "role": "TPM", "status": "To apply"})
        for bad in ({"company": "Acme"}, {"role": "TPM"}, {"company": "", "role": "TPM"}):
            with self.assertRaises(jobs.JobError):
                jobs.clean(bad)

    def test_types(self):
        values = jobs.clean({"company": "A", "role": "B", "status": "interviewing", "fit": "7",
                             "pay_min": "$120,000", "applied_on": "2026-11-30", "job_url": "https://x.example"})
        self.assertEqual(values["status"], "Interviewing")
        self.assertEqual(values["fit"], 7)
        self.assertEqual(values["pay_min"], 120000)
        self.assertEqual(values["applied_on"], date(2026, 11, 30))
        for bad in ({"status": "Ghosted"}, {"fit": 11}, {"fit": "x"}, {"applied_on": "Nov 30"},
                    {"job_url": "javascript:alert(1)"}, {"job_url": "ftp://x"}, {"pay_min": True},
                    {"pay_min": 200000, "pay_max": 100000}, {"salary": 5}, {"company": "x" * 201}):
            with self.assertRaises(jobs.JobError, msg=bad):
                jobs.clean({"company": "A", "role": "B", **bad})

    def test_partial_update(self):
        self.assertEqual(jobs.clean({"status": "Rejected"}, partial=True), {"status": "Rejected"})
        self.assertEqual(jobs.clean({"applied_on": ""}, partial=True), {"applied_on": None})
        with self.assertRaises(jobs.JobError):
            jobs.clean({"company": ""}, partial=True)

    def test_serialize(self):
        out = jobs.serialize(ROW)
        self.assertEqual(out["applied_on"], "2026-12-01")
        self.assertIsNone(out["posted_on"])
        json.dumps(out)


class ServiceTests(unittest.TestCase):
    @patch("services.jobs.execute", return_value=12)
    @patch("services.jobs.find_duplicate", return_value=None)
    def test_add_fills_dates(self, _dup, mock_exec):
        result = jobs.add_application({"company": "Acme", "role": "TPM", "status": "Applied"}, TODAY)
        self.assertEqual(result, {"saved": True, "id": 12})
        sql, params = mock_exec.call_args[0]
        self.assertIn("INSERT INTO job_applications", sql)
        self.assertEqual(params.count(TODAY), 2)  # applied_on and last_update

    @patch("services.jobs.execute")
    @patch("services.jobs.find_duplicate", return_value=ROW)
    def test_add_refuses_duplicate(self, _dup, mock_exec):
        result = jobs.add_application({"company": "acme", "role": "senior tpm"}, TODAY)
        self.assertFalse(result["saved"])
        self.assertTrue(result["duplicate"])
        mock_exec.assert_not_called()

    @patch("services.jobs.execute")
    @patch("services.jobs.get_application", return_value={**ROW, "status": "To apply", "applied_on": None})
    def test_update_to_applied(self, _get, mock_exec):
        jobs.update_application(7, {"status": "Applied"}, TODAY)
        sql, params = mock_exec.call_args[0]
        self.assertTrue(sql.startswith("UPDATE job_applications SET status = %s, applied_on = %s, applied_at = %s, "
                                       "last_update = %s"))
        self.assertEqual(params[:2], ("Applied", TODAY))
        self.assertIsInstance(params[2], datetime)  # the exact time, UTC
        self.assertEqual(params[-1], 7)

    @patch("services.jobs.execute")
    @patch("services.jobs.get_application", return_value={**ROW, "applied_at": datetime(2026, 12, 1, 9, 0)})
    def test_applied_time_kept_once_set(self, _get, mock_exec):
        jobs.update_application(7, {"status": "Applied"}, TODAY)
        self.assertNotIn("applied_at", mock_exec.call_args[0][0])

    def test_job_description_stored_but_not_listed(self):
        self.assertEqual(jobs.clean({"job_description": " We build X. "}, partial=True), {"job_description": "We build X."})
        out = jobs.serialize({**ROW, "job_description": "We build X.", "applied_at": datetime(2026, 12, 1, 9, 0)})
        self.assertNotIn("job_description", out)
        self.assertTrue(out["has_job_description"])
        self.assertEqual(out["applied_at"], "2026-12-01T09:00:00Z")

    @patch("services.jobs.execute")
    @patch("services.jobs.get_application", return_value=ROW)
    def test_back_to_apply_clears_applied_on(self, _get, mock_exec):
        jobs.update_application(7, {"status": "To apply"}, TODAY)
        sql, params = mock_exec.call_args[0]
        self.assertTrue(sql.startswith("UPDATE job_applications SET status = %s, applied_on = %s"))
        self.assertEqual(params[:2], ("To apply", None))
        self.assertIn("applied_at = %s", sql)

    @patch("services.jobs.get_application", return_value=None)
    def test_update_missing(self, _get):
        self.assertIsNone(jobs.update_application(99, {"status": "Applied"}, TODAY))

    @patch("services.jobs.execute")
    @patch("services.jobs.find_duplicate", side_effect=lambda company, role: ROW if company == "Acme" else None)
    def test_import_old_tracker(self, _dup, mock_exec):
        old = [
            {"id": "acme", "company": "Acme", "role": "Senior TPM", "status": "Applied"},  # already here
            {"id": "tinder", "company": "Tinder", "role": "Sr. TPM", "status": "To apply", "applied_on": "",
             "url": "https://example.com/job", "resume": "/mnt/project-files/resumes/Resume - Tinder.docx", "posted": "2026-10-16", "pay_min": 160000, "fit": 7},
            {"company": "NoRole"},
            "junk",
        ]
        result = jobs.import_json(json.dumps(old).encode())
        self.assertEqual((result["added"], result["skipped"]), (1, 1))
        self.assertEqual(len(result["errors"]), 2)
        sql, params = mock_exec.call_args[0]
        self.assertIn("job_url", sql)
        self.assertIn("posted_on", sql)
        self.assertIn(date(2026, 10, 16), params)

    def test_import_rejects_bad_files(self):
        for raw in (b"not json", b'{"a": 1}', b"x" * (jobs.MAX_IMPORT_BYTES + 1)):
            with self.assertRaises(jobs.JobError):
                jobs.import_json(raw)


class ConnectorToolTests(unittest.TestCase):
    def test_tools_listed_without_delete(self):
        names = [t["name"] for t in mcp_server.TOOLS]
        self.assertEqual(names[6:9], ["list_applications", "add_application", "update_application"])
        self.assertFalse(any("delete" in n for n in names))

    @patch("services.mcp_server.jobs.status_counts", return_value={s: 0 for s in jobs.STATUSES})
    @patch("services.mcp_server.jobs.list_applications", return_value=[ROW])
    def test_list(self, mock_list, _counts):
        out = mcp_server.call_tool("list_applications", {"status": "Applied"}, TODAY)
        mock_list.assert_called_once_with("Applied", None, 200)
        self.assertEqual(out["applications"][0]["applied_on"], "2026-12-01")

    @patch("services.mcp_server.jobs.add_application", return_value={"saved": False, "duplicate": True, "existing": ROW})
    def test_add_duplicate(self, mock_add):
        out = mcp_server.call_tool("add_application", {"company": "Acme", "role": "Senior TPM"}, TODAY)
        mock_add.assert_called_once_with({"company": "Acme", "role": "Senior TPM"}, TODAY, False)
        self.assertTrue(out["duplicate"])
        self.assertEqual(out["existing"]["id"], 7)

    def test_bad_input_is_a_tool_error(self):
        reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "add_application", "arguments": {"company": "Acme"}}},
                                  lambda: TODAY)
        self.assertTrue(reply["result"]["isError"])
        self.assertIn("role is required", reply["result"]["content"][0]["text"])
        reply = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                   "params": {"name": "update_application", "arguments": {"id": "7"}}},
                                  lambda: TODAY)
        self.assertTrue(reply["result"]["isError"])

    @patch("services.mcp_server.jobs.update_application", return_value={**ROW, "status": "Rejected"})
    def test_update(self, mock_update):
        out = mcp_server.call_tool("update_application", {"id": 7, "status": "Rejected", "next_step": "Rejected by email"}, TODAY)
        mock_update.assert_called_once_with(7, {"status": "Rejected", "next_step": "Rejected by email"}, TODAY)
        self.assertEqual(out["application"]["status"], "Rejected")


class PageTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        self.client.set_cookie(CSRF_COOKIE_NAME, "test-csrf")
        self.patches = [
            patch("blueprints.admin.jobs.local_today", return_value=TODAY),
            patch("blueprints.admin.jobs.jobs.list_applications", return_value=[ROW]),
            patch("blueprints.admin.jobs.jobs.status_counts", return_value={**{s: 0 for s in jobs.STATUSES}, "Applied": 1}),
            patch("blueprints.admin.jobs.job_drafts.draft_ids_by_application", return_value={7: 3}),
            patch("blueprints.admin.checkin.local_tz_name", return_value="America/Los_Angeles"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_list_page(self):
        resp = self.client.get("/gc-admin/jobs")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        for text in ("Applications", "Acme", "Senior TPM", "$150,000 – $180,000", "Applied <b>1</b>",
                     "https://acme.example/jobs/1", "Dec 1", "noindex"):
            self.assertIn(text, body)

    def test_private_and_csrf(self):
        anon = self.app.test_client()
        for path in ("/gc-admin/jobs", "/gc-admin/jobs/new", "/gc-admin/jobs/7"):
            self.assertEqual(anon.get(path).status_code, 302)
        self.assertEqual(self.client.post("/gc-admin/jobs/new", data={"company": "A", "role": "B"}).status_code, 400)

    @patch("blueprints.admin.jobs.jobs.add_application", return_value={"saved": True, "id": 1})
    def test_add(self, mock_add):
        resp = self.client.post("/gc-admin/jobs/new", data={"csrf_token": "test-csrf", "company": "Acme", "role": "TPM",
                                                            "status": "To apply"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(mock_add.call_args[0][0]["company"], "Acme")

    def test_add_shows_errors(self):
        resp = self.client.post("/gc-admin/jobs/new", data={"csrf_token": "test-csrf", "company": "Acme", "role": "",
                                                            "status": "To apply"})
        self.assertIn("role is required", resp.get_data(as_text=True))

    @patch("blueprints.admin.jobs.jobs.update_application", return_value=ROW)
    def test_status_dropdown(self, mock_update):
        resp = self.client.post("/gc-admin/jobs/7/status", data={"csrf_token": "test-csrf", "status": "Interviewing"})
        self.assertEqual(resp.status_code, 302)
        mock_update.assert_called_once_with(7, {"status": "Interviewing"}, TODAY)

    def test_list_shows_applied_time_draft_link_and_tailor(self):
        row = {**ROW, "applied_at": datetime(2026, 12, 1, 23, 42)}  # UTC = 3:42 PM in Los Angeles
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[row]):
            body = self.client.get("/gc-admin/jobs").get_data(as_text=True)
        self.assertIn("3:42 PM", body)
        self.assertIn('href="/gc-admin/jobs/queue/3"', body)
        self.assertIn('action="/gc-admin/jobs/7/tailor"', body)

    @patch("blueprints.admin.jobs.job_drafts.tailor_for_application", return_value=12)
    @patch("blueprints.admin.jobs.jobs.get_application", return_value=ROW)
    def test_tailor_from_a_row_opens_claude(self, _get, mock_tailor):
        resp = self.client.post("/gc-admin/jobs/7/tailor", data={"csrf_token": "test-csrf"})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].startswith("https://claude.ai/new?q="))
        self.assertIn("%2312", resp.headers["Location"])  # "#12", the draft Claude should fill
        mock_tailor.assert_called_once_with(ROW)

    def test_edit_form_keeps_job_description(self):
        with patch("blueprints.admin.jobs.jobs.get_application", return_value={**ROW, "job_description": "We build X."}):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn('name="job_description"', body)
        self.assertIn("We build X.", body)

    @patch("blueprints.admin.jobs.jobs.import_json", return_value={"added": 51, "skipped": 0, "errors": []})
    def test_import(self, mock_import):
        resp = self.client.post("/gc-admin/jobs/import", data={
            "csrf_token": "test-csrf", "file": (io.BytesIO(b"[]"), "applications.json")},
            content_type="multipart/form-data")
        self.assertIn("Imported 51 new roles", resp.get_data(as_text=True))
        bad = self.client.post("/gc-admin/jobs/import", data={
            "csrf_token": "test-csrf", "file": (io.BytesIO(b"[]"), "evil.html")}, content_type="multipart/form-data")
        self.assertIn("isn&#39;t a .json file", bad.get_data(as_text=True))


import mfa_stub  # noqa: E402  (authenticator check needs the DB; see test_mfa.py)


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


if __name__ == "__main__":
    unittest.main()
