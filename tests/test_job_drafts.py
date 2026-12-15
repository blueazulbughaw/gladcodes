"""Apply queue: services/job_drafts.py, the /gc-admin/jobs/queue pages, and
the connector's add_draft / list_drafts tools."""
import io
import json
import unittest
from datetime import date, datetime
from unittest.mock import patch

from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services import job_drafts, mcp_server

TODAY = date(2026, 12, 14)
DRAFT = {"id": 3, "company": "Acme", "role": "Senior TPM", "location": "Remote", "fit": 8,
         "job_url": "https://boards.example/acme/1", "source": "Company site", "resume": "Glad Cedeno - Resume - Acme.docx",
         "fit_notes": "Strong CRM match. Red flag: no PMP.", "cover_letter": "Dear team,\nHello.",
         "answers": json.dumps([{"question": "Why Acme?", "answer": "Because."}]), "status": "To review",
         "application_id": None, "resume_file_name": None, "created_at": datetime(2026, 12, 14, 9, 0),
         "updated_at": datetime(2026, 12, 14, 9, 0)}
DOCX = b"PK\x03\x04" + b"0" * 100


class CleanTests(unittest.TestCase):
    def test_required_and_answers(self):
        values = job_drafts.clean({"company": " Acme ", "role": "TPM", "fit": "8",
                                   "answers": [{"question": " Why? ", "answer": " Because "}]})
        self.assertEqual(values["company"], "Acme")
        self.assertEqual(values["fit"], 8)
        self.assertEqual(json.loads(values["answers"]), [{"question": "Why?", "answer": "Because"}])
        self.assertNotIn("status", values)  # drafts have their own statuses
        for bad in ({"company": "Acme"}, {"company": "", "role": "TPM"}):
            with self.assertRaises(job_drafts.DraftError):
                job_drafts.clean(bad)

    def test_bad_input(self):
        for bad in ({"fit": 11}, {"job_url": "javascript:alert(1)"}, {"status": "Applied"}, {"salary": 1},
                    {"answers": "text"}, {"answers": [{"question": "", "answer": "x"}]},
                    {"answers": [{"question": "q", "answer": "a", "extra": 1}]},
                    {"answers": [{"question": "q", "answer": "a"}] * (job_drafts.MAX_ANSWERS + 1)},
                    {"cover_letter": "x" * 20001}, {"cover_letter": 5}):
            with self.assertRaises(job_drafts.DraftError, msg=bad):
                job_drafts.clean({"company": "A", "role": "B", **bad})

    def test_serialize_has_no_file(self):
        out = job_drafts.serialize({**DRAFT, "resume_file_name": "r.docx"})
        self.assertEqual(out["answers"][0]["question"], "Why Acme?")
        self.assertTrue(out["resume_file_attached"])
        self.assertNotIn("resume_file", out)
        json.dumps(out)


class ServiceTests(unittest.TestCase):
    @patch("services.job_drafts.execute", return_value=5)
    @patch("services.job_drafts.jobs.find_duplicate", return_value=None)
    @patch("services.job_drafts.find_open_duplicate", return_value=None)
    def test_add(self, _dup, _tracked, mock_exec):
        result = job_drafts.add_draft({"company": "Acme", "role": "TPM"})
        self.assertEqual(result, {"saved": True, "id": 5, "already_in_tracker": None})
        sql, params = mock_exec.call_args[0]
        self.assertIn("INSERT INTO job_drafts", sql)
        self.assertIn("To review", params)

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.find_open_duplicate", return_value=DRAFT)
    def test_add_refuses_open_duplicate(self, _dup, mock_exec):
        result = job_drafts.add_draft({"company": "acme", "role": "senior tpm"})
        self.assertTrue(result["duplicate"])
        mock_exec.assert_not_called()

    def test_attach_checks_type_and_size(self):
        with patch("services.job_drafts.execute") as mock_exec:
            job_drafts.attach_resume(3, "C:\\Users\\me\\Resume.docx", DOCX)
            sql, params = mock_exec.call_args[0]
            self.assertIn("resume_file_name = %s", sql)
            self.assertEqual(params[0], "Resume.docx")
        for name, raw in (("evil.html", DOCX), ("fake.docx", b"<html>"), ("fake.pdf", DOCX),
                          ("big.docx", b"PK\x03\x04" + b"0" * job_drafts.MAX_FILE_BYTES)):
            with self.assertRaises(job_drafts.DraftError, msg=name):
                job_drafts.attach_resume(3, name, raw)

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.jobs.add_application", return_value={"saved": True, "id": 41})
    @patch("services.job_drafts.jobs.find_duplicate", return_value=None)
    @patch("services.job_drafts.get_draft", return_value=DRAFT)
    def test_approve_adds_to_tracker(self, _get, _dup, mock_add, mock_exec):
        self.assertEqual(job_drafts.approve(3, TODAY), 41)
        data = mock_add.call_args[0][0]
        self.assertEqual((data["company"], data["fit"], data["job_url"]), ("Acme", 8, "https://boards.example/acme/1"))
        self.assertNotIn("status", data)  # tracker default: To apply
        sql, params = mock_exec.call_args[0]
        self.assertEqual(params[:2], ("Approved", 41))

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.jobs.add_application")
    @patch("services.job_drafts.jobs.find_duplicate", return_value={"id": 9})
    @patch("services.job_drafts.get_draft", return_value=DRAFT)
    def test_approve_links_existing_row(self, _get, _dup, mock_add, _exec):
        self.assertEqual(job_drafts.approve(3, TODAY), 9)
        mock_add.assert_not_called()

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.jobs.update_application")
    @patch("services.job_drafts.jobs.get_application", return_value={"id": 41, "status": "To apply"})
    @patch("services.job_drafts.get_draft", return_value={**DRAFT, "status": "Approved", "application_id": 41})
    def test_submitted_marks_applied(self, _get, _app, mock_update, mock_exec):
        self.assertEqual(job_drafts.mark_submitted(3, TODAY), 41)
        self.assertEqual(mock_update.call_args[0][0], 41)
        self.assertEqual(mock_update.call_args[0][1]["status"], "Applied")
        self.assertEqual(mock_exec.call_args[0][1][0], "Submitted")

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.jobs.update_application")
    @patch("services.job_drafts.jobs.get_application",
           return_value={"id": 41, "status": "To apply", "next_step": "Apply Friday", "applied_on": None})
    @patch("services.job_drafts.get_draft", return_value={**DRAFT, "status": "Approved", "application_id": 41})
    def test_submitted_keeps_tracker_snapshot(self, _get, _app, _update, mock_exec):
        job_drafts.mark_submitted(3, TODAY)
        sql, params = mock_exec.call_args[0]
        self.assertIn("before_submit = %s", sql)
        snapshot = json.loads(params[sql.split("SET ")[1].split(", ").index("before_submit = %s")])
        self.assertEqual(snapshot, {"status": "To apply", "next_step": "Apply Friday", "applied_on": None})

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.jobs.update_application")
    @patch("services.job_drafts.jobs.get_application", return_value={"id": 41, "status": "Applied"})
    def test_undo_submitted_restores_tracker(self, _app, mock_update, mock_exec):
        before = json.dumps({"status": "To apply", "next_step": "Apply Friday", "applied_on": None})
        with patch("services.job_drafts.get_draft",
                   return_value={**DRAFT, "status": "Submitted", "application_id": 41, "before_submit": before}):
            self.assertTrue(job_drafts.undo_submitted(3, TODAY))
        mock_update.assert_called_once_with(41, {"status": "To apply", "next_step": "Apply Friday",
                                                 "applied_on": None}, TODAY)
        sql, params = mock_exec.call_args[0]
        self.assertEqual(params[0], "Approved")
        self.assertIn("before_submit = %s", sql)

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.jobs.update_application")
    @patch("services.job_drafts.jobs.get_application", return_value={"id": 41, "status": "Applied"})
    @patch("services.job_drafts.get_draft", return_value={**DRAFT, "status": "Submitted", "application_id": 41})
    def test_undo_without_snapshot_goes_back_to_apply(self, _get, _app, mock_update, _exec):
        self.assertTrue(job_drafts.undo_submitted(3, TODAY))
        changes = mock_update.call_args[0][1]
        self.assertEqual((changes["status"], changes["applied_on"]), ("To apply", None))

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.jobs.update_application")
    @patch("services.job_drafts.jobs.get_application", return_value={"id": 41, "status": "Interviewing"})
    @patch("services.job_drafts.get_draft", return_value={**DRAFT, "status": "Submitted", "application_id": 41})
    def test_undo_leaves_a_moved_on_tracker_row(self, _get, _app, mock_update, mock_exec):
        self.assertTrue(job_drafts.undo_submitted(3, TODAY))
        mock_update.assert_not_called()
        self.assertEqual(mock_exec.call_args[0][1][0], "Approved")

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.get_draft", return_value={**DRAFT, "status": "Approved"})
    def test_undo_only_for_submitted(self, _get, mock_exec):
        self.assertFalse(job_drafts.undo_submitted(3, TODAY))
        mock_exec.assert_not_called()

    def test_snapshot_never_goes_to_claude(self):
        self.assertNotIn("before_submit", job_drafts.serialize({**DRAFT, "before_submit": "{}"}))

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.jobs.update_application")
    @patch("services.job_drafts.jobs.get_application", return_value={"id": 41, "status": "To apply"})
    @patch("services.job_drafts.get_draft", return_value={**DRAFT, "status": "Approved", "application_id": 41})
    def test_submitted_records_the_time(self, _get, _app, _update, mock_exec):
        job_drafts.mark_submitted(3, TODAY)
        self.assertIn("submitted_at = %s", mock_exec.call_args[0][0])

    @patch("services.job_drafts.execute")
    def test_request_tailor(self, mock_exec):
        job_drafts.request_tailor(3)
        sql, params = mock_exec.call_args[0]
        self.assertIn("tailor_requested_at = %s", sql)
        self.assertIsInstance(params[0], datetime)

    @patch("services.job_drafts.execute")
    def test_claude_filling_a_draft_clears_the_tailor_request(self, mock_exec):
        with patch("services.job_drafts.get_draft", return_value=DRAFT):
            job_drafts.update_from_claude(3, {"cover_letter": "Dear team"})
        sql, params = mock_exec.call_args[0]
        names = sql.split("SET ")[1].split(" WHERE")[0].split(", ")
        self.assertIsNone(params[names.index("tailor_requested_at = %s")])

    @patch("services.job_drafts.execute")
    def test_claude_answering_questions_keeps_the_tailor_request(self, mock_exec):
        with patch("services.job_drafts.get_draft", return_value=DRAFT):
            job_drafts.update_from_claude(3, {"fit": 9})
        self.assertNotIn("tailor_requested_at", mock_exec.call_args[0][0])

    def test_serialize_tailor_and_description(self):
        row = {**DRAFT, "tailor_requested_at": datetime(2026, 12, 14, 9, 0), "job_description": "We build X."}
        short = job_drafts.serialize(row)
        self.assertTrue(short["tailor_requested"])
        self.assertTrue(short["has_job_description"])
        self.assertNotIn("job_description", short)
        self.assertEqual(job_drafts.serialize(row, full=True)["job_description"], "We build X.")

    @patch("services.job_drafts.execute", return_value=12)
    @patch("services.job_drafts.query_one", return_value=None)
    def test_tailor_for_a_row_without_a_draft_makes_one(self, _find, mock_exec):
        row = {"id": 7, "company": "Acme", "role": "TPM", "status": "To apply", "job_url": "https://acme.example/1",
               "job_description": "We build X.", "location": None}
        self.assertEqual(job_drafts.tailor_for_application(row), 12)
        sql, params = mock_exec.call_args[0]
        self.assertIn("INSERT INTO job_drafts", sql)
        for value in ("Acme", "TPM", "https://acme.example/1", "We build X.", 7):
            self.assertIn(value, params)

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.query_one", return_value={"id": 4})
    def test_tailor_for_a_row_reuses_its_draft(self, _find, mock_exec):
        self.assertEqual(job_drafts.tailor_for_application({"id": 7, "company": "Acme", "role": "TPM"}), 4)
        self.assertIn("tailor_requested_at = %s", mock_exec.call_args[0][0])

    @patch("services.job_drafts.execute")
    @patch("services.job_drafts.jobs.add_application", return_value={"saved": True, "id": 41})
    @patch("services.job_drafts.jobs.find_duplicate", return_value=None)
    @patch("services.job_drafts.get_draft", return_value={**DRAFT, "job_description": "We build X."})
    def test_approve_copies_the_job_description(self, _get, _dup, mock_add, _exec):
        job_drafts.approve(3, TODAY)
        self.assertEqual(mock_add.call_args[0][0]["job_description"], "We build X.")


class ConnectorToolTests(unittest.TestCase):
    def test_tools_listed_without_delete_or_submit(self):
        names = [t["name"] for t in mcp_server.TOOLS]
        self.assertIn("add_draft", names)
        self.assertIn("list_drafts", names)
        self.assertFalse(any("delete" in n or "submit" in n for n in names))

    @patch("services.mcp_server.job_drafts.add_draft", return_value={"saved": True, "id": 5, "already_in_tracker": None})
    def test_add(self, mock_add):
        out = mcp_server.call_tool("add_draft", {"company": "Acme", "role": "TPM", "allow_duplicate": True}, TODAY)
        mock_add.assert_called_once_with({"company": "Acme", "role": "TPM"}, True)
        self.assertEqual(out, {"saved": True, "id": 5, "already_in_tracker": None})

    @patch("services.mcp_server.job_drafts.status_counts", return_value={s: 0 for s in job_drafts.STATUSES})
    @patch("services.mcp_server.job_drafts.list_drafts", return_value=[DRAFT])
    def test_list(self, mock_list, _counts):
        out = mcp_server.call_tool("list_drafts", {"status": "To review"}, TODAY)
        mock_list.assert_called_once_with("To review", 50)
        self.assertEqual(out["drafts"][0]["answers"][0]["answer"], "Because.")

    @patch("services.mcp_server.job_drafts.status_counts", return_value={s: 0 for s in job_drafts.STATUSES})
    @patch("services.mcp_server.job_drafts.list_drafts", return_value=[])
    def test_list_gives_the_resume_folder(self, _list, _counts):
        folder = "https://drive.google.com/drive/folders/abc"
        with patch.object(mcp_server.Config, "JOB_RESUME_FOLDER_URL", folder):
            self.assertEqual(mcp_server.call_tool("list_drafts", {}, TODAY)["resume_folder"], folder)
        with patch.object(mcp_server.Config, "JOB_RESUME_FOLDER_URL", ""):
            self.assertNotIn("resume_folder", mcp_server.call_tool("list_drafts", {}, TODAY))

    @patch("services.mcp_server.job_drafts.get_draft", return_value={**DRAFT, "job_description": "We build X."})
    def test_list_one_draft_in_full(self, _get):
        out = mcp_server.call_tool("list_drafts", {"id": 3}, TODAY)
        self.assertEqual(out["drafts"][0]["job_description"], "We build X.")

    def test_draft_tools_take_a_job_description(self):
        add = next(t for t in mcp_server.TOOLS if t["name"] == "add_draft")
        self.assertIn("job_description", add["inputSchema"]["properties"])

    def test_resume_described_as_a_drive_link(self):
        add = next(t for t in mcp_server.TOOLS if t["name"] == "add_draft")
        self.assertIn("resume_folder", add["inputSchema"]["properties"]["resume"]["description"])

    @patch("services.job_drafts.update_draft")
    @patch("services.job_drafts.get_draft", return_value=DRAFT)
    def test_update_draft(self, _get, mock_update):
        out = mcp_server.call_tool("update_draft", {"id": 3, "cover_letter": "New"}, TODAY)
        mock_update.assert_called_once_with(3, {"cover_letter": "New"}, {"tailor_requested_at": None})
        self.assertTrue(out["saved"])

    def test_update_draft_refusals(self):
        with patch("services.job_drafts.get_draft", return_value={**DRAFT, "status": "Submitted"}), \
                patch("services.job_drafts.update_draft") as mock_update:
            reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": "update_draft", "arguments": {"id": 3, "fit": 9}}},
                                      lambda: TODAY)
            self.assertTrue(reply["result"]["isError"])
            mock_update.assert_not_called()
        with patch("services.job_drafts.get_draft", return_value=None):
            reply = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                       "params": {"name": "update_draft", "arguments": {"id": 99, "fit": 9}}},
                                      lambda: TODAY)
            self.assertIn("No draft", reply["result"]["content"][0]["text"])
        for bad in ({"id": 3, "status": "Approved"}, {"id": "3"}):
            reply = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                       "params": {"name": "update_draft", "arguments": bad}}, lambda: TODAY)
            self.assertTrue(reply["result"]["isError"], bad)

    def test_bad_input_is_a_tool_error(self):
        reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "add_draft", "arguments": {"company": "Acme", "role": "TPM",
                                                                                "answers": "nope"}}},
                                  lambda: TODAY)
        self.assertTrue(reply["result"]["isError"])
        self.assertIn("answers must be a list", reply["result"]["content"][0]["text"])


class PageTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        self.client.set_cookie(CSRF_COOKIE_NAME, "test-csrf")
        self.patches = [
            patch("blueprints.admin.job_queue.local_today", return_value=TODAY),
            patch("blueprints.admin.job_queue.job_drafts.list_drafts", return_value=[DRAFT]),
            patch("blueprints.admin.job_queue.job_drafts.get_draft", return_value=DRAFT),
            patch("blueprints.admin.job_queue.job_drafts.status_counts",
                  return_value={**{s: 0 for s in job_drafts.STATUSES}, "To review": 1}),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_queue_page(self):
        body = self.client.get("/gc-admin/jobs/queue").get_data(as_text=True)
        for text in ("Apply queue", "Acme", "Senior TPM", "8/10", "To review <b>1</b>", "Nothing is sent from here",
                     "noindex"):
            self.assertIn(text, body)

    def test_draft_page(self):
        body = self.client.get("/gc-admin/jobs/queue/3").get_data(as_text=True)
        for text in ("Approve", "Skip", "Red flag: no PMP.", "Dear team,", "Copy"):
            self.assertIn(text, body)
        self.assertNotIn("I submitted", body)
        self.assertNotIn("Form answers", body)  # not needed: Glad fills the form herself

    def test_every_draft_can_be_tailored_and_applied_to(self):
        body = self.client.get("/gc-admin/jobs/queue/3").get_data(as_text=True)
        self.assertIn("Apply to this job", body)
        self.assertIn("https://boards.example/acme/1", body)
        self.assertIn('action="/gc-admin/jobs/queue/3/tailor"', body)
        self.assertIn("Tailor with Claude", body)

    def test_job_description_shown(self):
        with patch("blueprints.admin.job_queue.job_drafts.get_draft",
                   return_value={**DRAFT, "job_description": "We build rockets."}):
            body = self.client.get("/gc-admin/jobs/queue/3").get_data(as_text=True)
        self.assertIn("Job description", body)
        self.assertIn("We build rockets.", body)

    @patch("blueprints.admin.job_queue.job_drafts.request_tailor")
    def test_tailor_opens_claude(self, mock_tailor):
        resp = self.client.post("/gc-admin/jobs/queue/3/tailor", data={"csrf_token": "test-csrf"})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].startswith("https://claude.ai/new?q="))
        self.assertIn("%233", resp.headers["Location"])
        mock_tailor.assert_called_once_with(3)

    def test_queue_has_no_submitted_tab(self):
        body = self.client.get("/gc-admin/jobs/queue").get_data(as_text=True)
        self.assertNotIn("Submitted <b>", body)

    def test_approved_draft_shows_apply_steps(self):
        with patch("blueprints.admin.job_queue.job_drafts.get_draft", return_value={**DRAFT, "status": "Approved"}):
            body = self.client.get("/gc-admin/jobs/queue/3").get_data(as_text=True)
        self.assertIn("Apply to this job", body)
        self.assertIn("https://boards.example/acme/1", body)
        self.assertIn("I submitted", body)

    def test_private_and_csrf(self):
        anon = self.app.test_client()
        for path in ("/gc-admin/jobs/queue", "/gc-admin/jobs/queue/3", "/gc-admin/jobs/queue/3/resume"):
            self.assertEqual(anon.get(path).status_code, 302)
        self.assertEqual(self.client.post("/gc-admin/jobs/queue/3/decide", data={"action": "approve"}).status_code, 400)

    @patch("blueprints.admin.job_queue.job_drafts.approve", return_value=41)
    def test_approve(self, mock_approve):
        resp = self.client.post("/gc-admin/jobs/queue/3/decide", data={"csrf_token": "test-csrf", "action": "approve"})
        self.assertEqual(resp.status_code, 302)
        mock_approve.assert_called_once_with(3, TODAY)

    @patch("blueprints.admin.job_queue.job_drafts.mark_submitted", return_value=41)
    def test_submitted_asks_first(self, mock_done):
        with patch("blueprints.admin.job_queue.job_drafts.get_draft", return_value={**DRAFT, "status": "Approved"}):
            resp = self.client.post("/gc-admin/jobs/queue/3/decide",
                                    data={"csrf_token": "test-csrf", "action": "submitted"})
        body = resp.get_data(as_text=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Did you press Submit on Acme", body)
        self.assertIn("Yes, I submitted", body)
        self.assertIn("Not yet", body)
        mock_done.assert_not_called()

    @patch("blueprints.admin.job_queue.job_drafts.mark_submitted", return_value=41)
    def test_submitted_confirmed(self, mock_done):
        resp = self.client.post("/gc-admin/jobs/queue/3/decide",
                                data={"csrf_token": "test-csrf", "action": "submitted_confirmed"})
        self.assertEqual(resp.status_code, 302)
        mock_done.assert_called_once_with(3, TODAY)

    def test_resume_link_is_a_download_button(self):
        link = "https://drive.google.com/file/d/xyz/view"
        for status in ("To review", "Approved"):
            with patch("blueprints.admin.job_queue.job_drafts.get_draft",
                       return_value={**DRAFT, "status": status, "resume": link}):
                body = self.client.get("/gc-admin/jobs/queue/3").get_data(as_text=True)
            self.assertIn("Download tailored resume", body)
            self.assertIn(f'href="{link}"', body)
            self.assertIn("Use your own file instead", body)

    def test_resume_file_name_is_not_a_link(self):
        body = self.client.get("/gc-admin/jobs/queue/3").get_data(as_text=True)
        self.assertNotIn("Download tailored resume", body)
        self.assertIn("Glad Cedeno - Resume - Acme.docx", body)

    def test_submitted_draft_offers_undo(self):
        with patch("blueprints.admin.job_queue.job_drafts.get_draft",
                   return_value={**DRAFT, "status": "Submitted", "submitted_at": datetime(2026, 12, 14, 23, 42)}), \
                patch("blueprints.admin.checkin.local_tz_name", return_value="America/Los_Angeles"):
            body = self.client.get("/gc-admin/jobs/queue/3").get_data(as_text=True)
        self.assertIn('value="undo_submitted"', body)
        self.assertIn("Dec 14, 3:42 PM", body)

    @patch("blueprints.admin.job_queue.job_drafts.undo_submitted", return_value=True)
    def test_undo_submitted(self, mock_undo):
        resp = self.client.post("/gc-admin/jobs/queue/3/decide",
                                data={"csrf_token": "test-csrf", "action": "undo_submitted"})
        self.assertEqual(resp.status_code, 302)
        mock_undo.assert_called_once_with(3, TODAY)

    @patch("blueprints.admin.job_queue.job_drafts.update_draft")
    def test_save_edits(self, mock_update):
        resp = self.client.post("/gc-admin/jobs/queue/3", data={
            "csrf_token": "test-csrf", "company": "Acme", "role": "Senior TPM", "cover_letter": "New letter",
            "question": ["Why Acme?", ""], "answer": ["Edited.", ""]})
        self.assertEqual(resp.status_code, 200)
        data = mock_update.call_args[0][1]
        self.assertEqual(data["cover_letter"], "New letter")
        self.assertEqual(data["answers"], [{"question": "Why Acme?", "answer": "Edited.", "sent": ""}])

    @patch("blueprints.admin.job_queue.job_drafts.update_draft")
    def test_save_what_i_sent(self, mock_update):
        self.client.post("/gc-admin/jobs/queue/3", data={
            "csrf_token": "test-csrf", "company": "Acme", "role": "Senior TPM",
            "question": ["Why Acme?"], "answer": ["Because."], "sent": ["Because I love it."]})
        self.assertEqual(mock_update.call_args[0][1]["answers"][0]["sent"], "Because I love it.")

    @patch("blueprints.admin.job_queue.job_drafts.attach_resume")
    def test_upload_and_download(self, mock_attach):
        resp = self.client.post("/gc-admin/jobs/queue/3/resume", data={
            "csrf_token": "test-csrf", "file": (io.BytesIO(DOCX), "Resume.docx")}, content_type="multipart/form-data")
        self.assertIn("Resume attached.", resp.get_data(as_text=True))
        mock_attach.assert_called_once_with(3, "Resume.docx", DOCX)
        with patch("blueprints.admin.job_queue.job_drafts.get_resume_file",
                   return_value={"resume_file_name": "Resume.docx", "resume_file": DOCX}):
            down = self.client.get("/gc-admin/jobs/queue/3/resume")
        self.assertEqual(down.data, DOCX)
        self.assertIn("attachment", down.headers["Content-Disposition"])
        self.assertIn("no-store", down.headers["Cache-Control"])


QUESTIONS = json.dumps([{"question": "Did you work with legal?", "answer": "", "used": False},
                        {"question": "Team size?", "answer": "15", "used": False}])
ASKED = {**DRAFT, "questions": QUESTIONS}


class QuestionTests(unittest.TestCase):
    def test_clean_and_serialize(self):
        values = job_drafts.clean({"questions": [{"question": " Legal? "}]}, partial=True)
        self.assertEqual(json.loads(values["questions"]), [{"question": "Legal?", "answer": "", "used": False}])
        for bad in ("x", [{"question": ""}], [{"question": "q", "used": "yes"}], [{"question": "q", "x": 1}],
                    [{"question": "q"}] * (job_drafts.MAX_QUESTIONS + 1)):
            with self.assertRaises(job_drafts.DraftError, msg=bad):
                job_drafts.clean({"questions": bad}, partial=True)
        out = job_drafts.serialize(ASKED)
        self.assertEqual(out["questions_unanswered"], 1)
        self.assertEqual(out["questions_to_read"], 1)
        self.assertEqual(job_drafts.serialize(DRAFT)["questions"], [])

    def test_claude_resend_keeps_answers(self):
        merged = job_drafts.keep_answers(job_drafts.questions_of(ASKED),
                                         [{"question": "Team size?", "answer": "", "used": True}])
        self.assertEqual(merged, [{"question": "Team size?", "answer": "15", "used": True}])

    @patch("services.job_drafts.execute")
    def test_glad_answers_match_by_text(self, mock_exec):
        with patch("services.job_drafts.get_draft", return_value=ASKED):
            job_drafts.save_question_answers(3, {"Did you work with legal?": " No ", "Gone question": "x"})
        saved = json.loads(mock_exec.call_args[0][1][0])
        self.assertEqual(saved[0], {"question": "Did you work with legal?", "answer": "No", "used": False})
        self.assertEqual(saved[1]["answer"], "15")
        mock_exec.reset_mock()
        with patch("services.job_drafts.get_draft", return_value=ASKED):  # nothing changed -> no write
            job_drafts.save_question_answers(3, {"Team size?": "15"})
        mock_exec.assert_not_called()

    @patch("services.job_drafts.update_draft")
    @patch("services.job_drafts.get_draft", return_value=ASKED)
    def test_connector_update_keeps_answers(self, _get, mock_update):
        mcp_server.call_tool("update_draft", {"id": 3, "questions": [{"question": "Team size?", "used": True}]}, TODAY)
        self.assertEqual(mock_update.call_args[0][1]["questions"],
                         [{"question": "Team size?", "answer": "15", "used": True}])


class QuestionPageTests(unittest.TestCase):
    def setUp(self):
        PageTests.setUp(self)
        self.ask = patch("blueprints.admin.job_queue.job_drafts.get_draft", return_value=ASKED)
        self.ask.start()

    def tearDown(self):
        self.ask.stop()
        PageTests.tearDown(self)

    def test_questions_shown(self):
        html = self.client.get("/gc-admin/jobs/queue/3").get_data(as_text=True)
        self.assertIn("Questions for you", html)
        self.assertIn("Did you work with legal?", html)
        self.assertIn("1 to answer", html)

    @patch("blueprints.admin.job_queue.job_drafts.save_question_answers", return_value=ASKED)
    def test_autosave(self, mock_save):
        resp = self.client.post("/gc-admin/jobs/queue/3/questions", headers={"X-Requested-With": "fetch"}, data={
            "csrf_token": "test-csrf", "q_text": ["Did you work with legal?", "Team size?"], "q_answer": ["No", "15"]})
        self.assertEqual(resp.get_json(), {"ok": True, "unanswered": 1})
        mock_save.assert_called_once_with(3, {"Did you work with legal?": "No", "Team size?": "15"})

    @patch("blueprints.admin.job_queue.job_drafts.approve", return_value=41)
    def test_approve_warns_until_answered(self, mock_approve):
        resp = self.client.post("/gc-admin/jobs/queue/3/decide", data={"csrf_token": "test-csrf", "action": "approve"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Approve anyway", resp.get_data(as_text=True))
        mock_approve.assert_not_called()
        resp = self.client.post("/gc-admin/jobs/queue/3/decide",
                                data={"csrf_token": "test-csrf", "action": "approve_anyway"})
        self.assertEqual(resp.status_code, 302)
        mock_approve.assert_called_once_with(3, TODAY)


import mfa_stub  # noqa: E402  (authenticator check needs the DB; see test_mfa.py)


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


if __name__ == "__main__":
    unittest.main()


class SentAnswerTests(unittest.TestCase):
    def test_claude_resending_suggestions_keeps_what_glad_sent(self):
        old = [{"question": "Why Acme?", "answer": "Old idea", "sent": "What I sent"},
               {"question": "Salary?", "answer": "", "sent": "150k"}]
        new = [{"question": "Why Acme?", "answer": "Better idea", "sent": "Claude can't set this"}]
        self.assertEqual(job_drafts.keep_sent(old, new), [
            {"question": "Why Acme?", "answer": "Better idea", "sent": "What I sent"},
            {"question": "Salary?", "answer": "", "sent": "150k"}])

    def test_sent_is_optional(self):
        self.assertEqual(job_drafts.clean_answers([{"question": "Q", "answer": "A", "sent": ""}]),
                         [{"question": "Q", "answer": "A"}])
