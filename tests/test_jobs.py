"""Job search tracker: services/jobs.py, the /gc-admin/jobs page, and the
connector's job tools (list_applications, add_application, update_application)."""
import io
import json
import unittest
from datetime import date, datetime, timedelta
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

    @patch("services.jobs.query", return_value=[])
    def test_sort_sql_is_whitelisted(self, mock_query):
        jobs.list_applications(applied_only=True, sort="applied", direction="asc")
        sql = mock_query.call_args[0][0]
        self.assertIn("ORDER BY (COALESCE(applied_at, applied_on)) IS NULL, COALESCE(applied_at, applied_on) ASC", sql)
        jobs.list_applications(sort="status")
        self.assertIn("FIELD(status, 'To apply', 'Applied'", mock_query.call_args[0][0])
        jobs.list_applications(sort="id; DROP TABLE x", direction="desc; --")
        self.assertIn("COALESCE(last_update", mock_query.call_args[0][0])
        self.assertEqual(jobs.sort_order("fit", "sideways"), ("fit", "desc"))

    def test_manual_search_cooldown(self):
        now = datetime(2026, 12, 15, 15, 0)
        with patch("services.jobs.query_one", return_value={"job_search_requested_at": now - timedelta(hours=7),
                                                            "job_search_done_at": None}):
            state = jobs.manual_search_state(now)
        self.assertFalse(state["can_run"])
        self.assertTrue(state["pending"])
        self.assertEqual(state["next_at"], now + timedelta(hours=1))
        with patch("services.jobs.query_one", return_value={"job_search_requested_at": now - timedelta(hours=9),
                                                            "job_search_done_at": now - timedelta(hours=8)}):
            state = jobs.manual_search_state(now)
        self.assertTrue(state["can_run"])
        self.assertFalse(state["pending"])
        with patch("services.jobs.execute_count", return_value=0) as ex:
            self.assertFalse(jobs.request_manual_search(now))
        self.assertEqual(ex.call_args[0][1], (now, now - timedelta(hours=8)))
    def test_fit_sections(self):
        notes = ("Fit 7/10. Pay $163K. Posted ~Dec 7. In LA, no relocation.\n"
                 "Asks for: 5 yrs program management.\nGOOGLE LIMIT: you have 3 apps a month.\n\n"
                 "- Red flags: new domain.\nSee https://example.com/a too")
        self.assertEqual(jobs.fit_sections(notes), [
            {"label": "Fit", "text": "7/10"}, {"label": "Pay", "text": "$163K"},
            {"label": "Posted", "text": "~Dec 7. In LA, no relocation."},
            {"label": "Asks for", "text": "5 yrs program management."},
            {"label": "Google limit", "text": "You have 3 apps a month."},
            {"label": "Red flags", "text": "New domain. See https://example.com/a too"}])
        self.assertEqual(jobs.fit_sections("Just a note"), [{"label": None, "text": "Just a note"}])
        self.assertEqual(jobs.fit_sections(None), [])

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

    @patch("services.mcp_server.jobs.manual_search_state", return_value={"pending": False})
    @patch("services.mcp_server.jobs.status_counts", return_value={s: 0 for s in jobs.STATUSES})
    @patch("services.mcp_server.jobs.list_applications", return_value=[ROW])
    def test_list(self, mock_list, _counts, _search):
        out = mcp_server.call_tool("list_applications", {"status": "Applied"}, TODAY)
        mock_list.assert_called_once_with("Applied", None, 200)
        self.assertEqual(out["applications"][0]["applied_on"], "2026-12-01")
        self.assertNotIn("manual_search_requested", out)

    @patch("services.mcp_server.jobs.finish_manual_search")
    @patch("services.mcp_server.jobs.manual_search_state",
           return_value={"pending": True, "requested_at": datetime(2026, 12, 15, 15, 0)})
    @patch("services.mcp_server.jobs.status_counts", return_value={s: 0 for s in jobs.STATUSES})
    @patch("services.mcp_server.jobs.list_applications", return_value=[])
    def test_manual_search_round_trip(self, _list, _counts, _search, finish):
        out = mcp_server.call_tool("list_applications", {}, TODAY)
        self.assertEqual(out["manual_search_requested"], "2026-12-15T15:00:00Z")
        self.assertTrue(mcp_server.call_tool("finish_manual_search", {"added": 4}, TODAY)["saved"])
        finish.assert_called_once()

    @patch("services.mcp_server.jobs.add_application", return_value={"saved": False, "duplicate": True, "existing": ROW})
    def test_add_duplicate(self, mock_add):
        out = mcp_server.call_tool("add_application", {"company": "Acme", "role": "Senior TPM"}, TODAY)
        mock_add.assert_called_once_with({"company": "Acme", "role": "Senior TPM"}, TODAY, False)
        self.assertTrue(out["duplicate"])
        self.assertEqual(out["existing"]["id"], 7)

    def test_skipped_rules_out_only_that_exact_opening(self):
        skipped = {"saved": False, "duplicate": True, "existing": {**ROW, "status": "Skipped"}}
        with patch("services.mcp_server.jobs.add_application", return_value=skipped):
            out = mcp_server.call_tool("add_application", {"company": "Acme", "role": "Senior TPM"}, TODAY)
        self.assertFalse(out["saved"])
        self.assertIn("If it is a different opening, call add_application again with allow_duplicate true", out["message"])
        self.assertIn("only that exact opening", jobs.SEARCH_PROMPT)
        self.assertIn("only that exact opening", jobs.EMAIL_SEARCH_PROMPT)
        with patch("services.jobs.query_one", return_value=None) as mock_one:
            jobs.find_duplicate("Acme", "Senior TPM")
        self.assertEqual(mock_one.call_args[0][1], ("Acme", "Senior TPM", "Skipped"))

    @patch("services.mcp_server.jobs.add_application", return_value={"id": 12})
    def test_add_without_description_asks_for_it(self, mock_add):
        out = mcp_server.call_tool("add_application", {"company": "Acme", "role": "TPM"}, TODAY)
        self.assertEqual(out["id"], 12)
        self.assertIn("job_description is missing", out["next_step"])
        out = mcp_server.call_tool("add_application", {"company": "Acme", "role": "TPM", "job_description": "Full post"}, TODAY)
        self.assertNotIn("next_step", out)
        self.assertIn("job_description", jobs.SEARCH_PROMPT)
        self.assertIn("job_description", jobs.EMAIL_SEARCH_PROMPT)
        self.assertNotIn("Gmail", jobs.SEARCH_PROMPT)  # boards only; email is its own button
        self.assertIn("Gmail", jobs.EMAIL_SEARCH_PROMPT)
        for text in ("Backup role", "job_description", "no contract", "5/10", "OPT", "list_applications"):
            self.assertIn(text, jobs.BACKUP_SEARCH_PROMPT)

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

    @patch("services.mcp_server.jobs.update_from_claude", return_value={**ROW, "status": "Rejected"})
    def test_update(self, mock_update):
        out = mcp_server.call_tool("update_application", {"id": 7, "status": "Rejected", "next_step": "Rejected by email"}, TODAY)
        mock_update.assert_called_once_with(7, {"status": "Rejected", "next_step": "Rejected by email"}, TODAY)
        self.assertEqual(out["application"]["status"], "Rejected")

    @patch("services.mcp_server.jobs.get_application", return_value={**ROW, "cover_letter": "Dear team"})
    def test_one_role_in_full_with_the_resume_folder(self, _get):
        with patch.object(mcp_server.Config, "JOB_RESUME_FOLDER_URL", "https://drive.google.com/drive/folders/x"):
            out = mcp_server.call_tool("list_applications", {"id": 7}, TODAY)
        self.assertEqual(out["applications"][0]["cover_letter"], "Dear team")
        self.assertEqual(out["resume_folder"], "https://drive.google.com/drive/folders/x")

    def test_job_tools_take_the_prep(self):
        props = next(t for t in mcp_server.TOOLS if t["name"] == "add_application")["inputSchema"]["properties"]
        for name in ("job_description", "fit_notes", "cover_letter", "answers", "posted_on", "source"):
            self.assertIn(name, props)
        self.assertIn("Never routine fields", props["answers"]["description"])
        self.assertFalse(any("draft" in t["name"] for t in mcp_server.TOOLS))


class PrepTests(unittest.TestCase):
    def test_answers_round_trip_and_long_text_kept_out_of_lists(self):
        stored = jobs.clean({"answers": [{"question": "Why Acme?", "answer": "Because.", "sent": ""}]}, partial=True)
        self.assertEqual(json.loads(stored["answers"]), [{"question": "Why Acme?", "answer": "Because."}])
        row = {**ROW, "answers": stored["answers"], "cover_letter": "Dear team", "tailor_requested_at": datetime(2026, 12, 1)}
        short = jobs.serialize(row)
        self.assertNotIn("cover_letter", short)
        self.assertTrue(short["has_cover_letter"])
        self.assertTrue(short["tailor_requested"])
        self.assertEqual(jobs.serialize(row, full=True)["answers"][0]["question"], "Why Acme?")

    def test_hiring_contacts_published_email_only(self):
        contact = {"name": " Pat Lee ", "title": "Director, Marketing Ops",
                   "linkedin_url": "https://www.linkedin.com/in/patlee", "basis": "Best guess from title",
                   "draft": "Hi Pat, ..."}
        stored = jobs.clean({"hiring_contacts": [contact]}, partial=True)
        self.assertEqual(json.loads(stored["hiring_contacts"])[0]["name"], "Pat Lee")
        with_email = {**contact, "email": "pat@acme.example", "email_source": "the job posting"}
        self.assertIn("pat@acme.example", jobs.clean({"hiring_contacts": [with_email]}, partial=True)["hiring_contacts"])
        self.assertEqual(jobs.clean({"hiring_contacts": []}, partial=True), {"hiring_contacts": None})
        for bad in ([{**contact, "email": "pat@acme.example"}],  # no source = a guess
                    [{**contact, "email": "not an email", "email_source": "posting"}],
                    [{**contact, "linkedin_url": "javascript:alert(1)"}],
                    [{**contact, "name": ""}], [{**contact, "phone": "555"}], [contact] * 6, "nope", [{**contact, "draft": 5}]):
            with self.assertRaises(jobs.JobError, msg=bad):
                jobs.clean({"hiring_contacts": bad}, partial=True)
        row = {**ROW, "hiring_contacts": stored["hiring_contacts"]}
        self.assertTrue(jobs.serialize(row)["has_hiring_contacts"])
        self.assertNotIn("hiring_contacts", jobs.serialize(row))
        self.assertEqual(jobs.serialize(row, full=True)["hiring_contacts"][0]["title"], "Director, Marketing Ops")
        self.assertEqual(jobs.contacts_of({"hiring_contacts": "{bad"}), [])

    def test_claude_never_changes_what_glad_sent(self):
        old = [{"question": "Why Acme?", "answer": "Old", "sent": "What I sent"}, {"question": "Q2", "answer": "", "sent": "Mine"}]
        new = [{"question": "Why Acme?", "answer": "Better", "sent": "Claude can't set this"}]
        self.assertEqual(jobs.keep_sent(old, new), [{"question": "Why Acme?", "answer": "Better", "sent": "What I sent"},
                                                    {"question": "Q2", "answer": "", "sent": "Mine"}])

    @patch("services.jobs.execute")
    def test_claude_filling_it_in_clears_the_tailor_request(self, mock_exec):
        with patch("services.jobs.get_application", return_value={**ROW, "answers": None}):
            jobs.update_from_claude(7, {"resume": "Glad Cedeno - Resume - Acme.docx"}, TODAY)
        sql, params = mock_exec.call_args[0]
        names = sql.split("SET ")[1].split(" WHERE")[0].split(", ")
        self.assertIsNone(params[names.index("tailor_requested_at = %s")])
        self.assertNotIn("cover_requested_at = %s", names)

    @patch("services.jobs.execute")
    def test_cover_letter_is_on_demand(self, mock_exec):
        jobs.request_cover(7)
        self.assertIn("cover_requested_at = %s", mock_exec.call_args[0][0])
        with patch("services.jobs.get_application", return_value={**ROW, "answers": None}):
            jobs.update_from_claude(7, {"cover_letter": "Dear team"}, TODAY)
        sql, params = mock_exec.call_args[0]
        names = sql.split("SET ")[1].split(" WHERE")[0].split(", ")
        self.assertIsNone(params[names.index("cover_requested_at = %s")])
        self.assertNotIn("tailor_requested_at = %s", names)  # a letter alone isn't a tailored resume
        self.assertFalse(jobs.serialize(ROW)["cover_requested"])

    @patch("services.jobs.execute")
    def test_tailor_request(self, mock_exec):
        jobs.request_tailor(7)
        self.assertIn("tailor_requested_at = %s", mock_exec.call_args[0][0])

    @patch("services.jobs.execute")
    @patch("services.jobs.get_application", return_value={**ROW, "status": "To apply", "applied_on": None})
    def test_mark_applied(self, _get, mock_exec):
        jobs.mark_applied(7, TODAY)
        self.assertEqual(mock_exec.call_args[0][1][0], "Applied")

    @patch("services.jobs.execute")
    def test_undo_applied_only_from_applied(self, mock_exec):
        with patch("services.jobs.get_application", return_value={**ROW, "next_step": jobs.APPLIED_STEP}):
            self.assertTrue(jobs.undo_applied(7, TODAY))
        sql, params = mock_exec.call_args[0]
        self.assertEqual(params[:2], ("To apply", None))
        with patch("services.jobs.get_application", return_value={**ROW, "status": "Interviewing"}):
            self.assertFalse(jobs.undo_applied(7, TODAY))

    @patch("services.jobs.execute")
    def test_skip_only_leads_and_undo(self, mock_exec):
        with patch("services.jobs.get_application", return_value={**ROW, "status": "Applied"}):
            self.assertFalse(jobs.skip_lead(7, TODAY))
            self.assertFalse(jobs.undo_skip(7, TODAY))
        mock_exec.assert_not_called()
        with patch("services.jobs.get_application", return_value={**ROW, "status": "To apply"}):
            self.assertTrue(jobs.skip_lead(7, TODAY))
        sql, params = mock_exec.call_args[0]
        self.assertEqual(params[0], "Skipped")
        self.assertIn("tailor_requested_at = %s, cover_requested_at = %s", sql)
        with patch("services.jobs.get_application", return_value={**ROW, "status": "Skipped"}):
            self.assertTrue(jobs.undo_skip(7, TODAY))
        self.assertEqual(mock_exec.call_args[0][1][0], "To apply")

    @patch("services.jobs.query", return_value=[])
    def test_filters(self, mock_query):
        jobs.list_applications(status="Applied", source="LinkedIn", posted_days=7, today=TODAY)
        sql, params = mock_query.call_args[0]
        self.assertIn("source = %s", sql)
        self.assertIn("posted_on >= %s", sql)
        self.assertEqual(params[:3], ("Applied", "LinkedIn", date(2026, 11, 26)))

    @patch("services.jobs.query", return_value=[])
    def test_fit_range_filter(self, mock_query):
        jobs.list_applications(status="To apply", fit_range=jobs.FIT_FILTERS["7"], newest_found=True)
        sql, params = mock_query.call_args[0]
        self.assertIn("fit BETWEEN %s AND %s", sql)
        self.assertEqual(params[:3], ("To apply", 7, 10))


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
            patch("blueprints.admin.jobs.jobs.get_application", return_value=ROW),
            patch("blueprints.admin.jobs.jobs.sources", return_value=["LinkedIn", "Greenhouse"]),
            patch("blueprints.admin.jobs.jobs.status_counts", return_value={**{s: 0 for s in jobs.STATUSES}, "Applied": 1}),
            patch("blueprints.admin.checkin.local_tz_name", return_value="America/Los_Angeles"),
            patch("blueprints.admin.jobs.tailor.missing_setup", return_value=[]),
            patch("blueprints.admin.jobs.jobs.manual_search_state",
                  return_value={"pending": False, "can_run": True, "requested_at": None, "done_at": None,
                                "next_at": None}),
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
                     "Dec 1", "noindex", "Job board", "Posted", "Greenhouse", "Last 7 days",
                     'href="/gc-admin/jobs/7"', 'href="/gc-admin/jobs/leads"', "Job leads"):
            self.assertIn(text, body)
        self.assertNotIn("Apply queue", body)
        self.assertNotIn("✨", body)
        self.assertNotIn("To apply <b>", body)  # leads have their own page

    def test_skipped_and_rejected_have_their_own_sections(self):
        rows = [{**ROW, "id": 1, "company": "Liveco"}, {**ROW, "id": 2, "company": "Nopeco", "status": "Rejected"},
                {**ROW, "id": 3, "company": "Passco", "status": "Skipped"}]
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=rows):
            body = self.client.get("/gc-admin/jobs").get_data(as_text=True)
        main, rest = body.split('id="skipped"')
        skipped, rejected = rest.split('id="rejected"')
        self.assertIn("Liveco", main)
        self.assertNotIn("Passco", main)
        self.assertNotIn("Nopeco", main)
        self.assertIn("Passco", skipped)
        self.assertIn('action="/gc-admin/jobs/3/unskip"', skipped)
        self.assertIn("Nopeco", rejected)
        self.assertNotIn("Liveco", rest)
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=rows[1:2]):
            body = self.client.get("/gc-admin/jobs?status=Rejected").get_data(as_text=True)
        self.assertIn("Nopeco", body)  # a status filter shows one plain list
        self.assertNotIn('class="jobs-section"', body)

    def test_skip_button_and_undo(self):
        lead = {**ROW, "status": "To apply", "created_at": datetime(2026, 12, 3, 18, 0)}
        skipped = {**lead, "status": "Skipped"}
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[lead]):
            body = self.client.get("/gc-admin/jobs/leads").get_data(as_text=True)
            self.assertIn('action="/gc-admin/jobs/7/skip"', body)
            self.assertNotIn("/unskip", body)
            with patch("blueprints.admin.jobs.jobs.get_application", return_value=skipped):
                self.assertIn('action="/gc-admin/jobs/7/unskip"',
                              self.client.get("/gc-admin/jobs/leads?skipped=7").get_data(as_text=True))
        with patch("blueprints.admin.jobs.jobs.skip_lead", return_value=True) as mock_skip:
            resp = self.client.post("/gc-admin/jobs/7/skip", data={"csrf_token": "test-csrf", "source": "LinkedIn"})
        mock_skip.assert_called_once_with(7, TODAY)
        self.assertIn("/gc-admin/jobs/leads?source=LinkedIn&skipped=7", resp.headers["Location"])
        with patch("blueprints.admin.jobs.jobs.undo_skip", return_value=True) as mock_undo:
            self.client.post("/gc-admin/jobs/7/unskip", data={"csrf_token": "test-csrf"})
        mock_undo.assert_called_once_with(7, TODAY)
        self.assertEqual(self.client.post("/gc-admin/jobs/7/skip").status_code, 400)  # CSRF

    def test_role_page_skip(self):
        for status, action in (("To apply", "/gc-admin/jobs/7/skip"), ("Skipped", "/gc-admin/jobs/7/unskip")):
            with patch("blueprints.admin.jobs.jobs.get_application", return_value={**ROW, "status": status}):
                self.assertIn(f'action="{action}"', self.client.get("/gc-admin/jobs/7").get_data(as_text=True))

    def test_filters_reach_the_query(self):
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[]) as mock_list:
            body = self.client.get("/gc-admin/jobs?status=Applied&source=LinkedIn&posted=7").get_data(as_text=True)
        mock_list.assert_called_once_with(status="Applied", source="LinkedIn", posted_days=7, today=TODAY,
                                          applied_only=True, sort=None, direction=None)
        self.assertIn("No roles match these filters.", body)

    def test_sortable_headers(self):
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[ROW]) as mock_list:
            body = self.client.get("/gc-admin/jobs?status=Applied&sort=fit&dir=desc").get_data(as_text=True)
            plain = self.client.get("/gc-admin/jobs?sort=nope&dir=x").get_data(as_text=True)
        self.assertEqual(mock_list.call_args_list[0].kwargs["sort"], "fit")
        self.assertEqual(mock_list.call_args_list[0].kwargs["direction"], "desc")
        self.assertIsNone(mock_list.call_args_list[1].kwargs["sort"])
        # the sorted column flips; others start at their own default; filters are kept
        self.assertIn('aria-sort="descending"', body)
        self.assertIn("sort=fit&amp;dir=asc", body)
        self.assertIn("status=Applied", body.split('sort=company')[0].rsplit("href=", 1)[-1])
        self.assertIn("sort=company&amp;dir=asc", body)
        self.assertIn("sort=applied&amp;dir=desc", body)
        self.assertIn('name="sort" value="fit"', body)  # status forms keep the sort
        for label in ("Company", "Role", "Status", "Fit", "Posted", "Job board", "Applied"):
            self.assertIn(f">{label}<i", plain)

    def test_status_change_keeps_the_sort(self):
        with patch("blueprints.admin.jobs.jobs.update_application", return_value=ROW):
            resp = self.client.post("/gc-admin/jobs/7/status", data={"csrf_token": "test-csrf", "status": "Rejected",
                                                                     "filter": "", "sort": "company", "dir": "asc"})
        self.assertIn("sort=company", resp.headers["Location"])
        self.assertIn("dir=asc", resp.headers["Location"])

    def test_role_page_fit_labels_and_open_description(self):
        row = {**ROW, "status": "To apply", "job_description": "We build rockets.",
               "fit_notes": "Fit 7/10. Pay $1.\nRed flags: new domain."}
        with patch("blueprints.admin.jobs.jobs.get_application", return_value=row):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn("<dt>Fit:</dt>", body)
        self.assertIn("<dt>Red flags:</dt>", body)
        self.assertIn("<dd>New domain.</dd>", body)
        self.assertIn("We build rockets.", body)
        self.assertNotIn("<summary><h2>Job description", body)  # shown open on the page, not folded
        with patch("blueprints.admin.jobs.jobs.get_application", return_value={**row, "job_description": None}):
            empty = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn("Not saved yet.", empty)

    def test_list_shows_the_exact_applied_time(self):
        row = {**ROW, "applied_at": datetime(2026, 12, 1, 23, 42)}  # UTC = 3:42 PM in Los Angeles
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[row]):
            body = self.client.get("/gc-admin/jobs").get_data(as_text=True)
        self.assertIn("Dec 1, 3:42 PM", body)

    def test_role_page(self):
        row = {**ROW, "status": "To apply", "job_description": "We build rockets.", "fit_notes": "Strong match.",
               "cover_letter": "Dear team", "resume": "https://drive.google.com/file/d/abcdefghij12/view",
               "posted_on": date(2026, 11, 28), "source": "Greenhouse",
               "answers": json.dumps([{"question": "Why Acme?", "answer": "Because.", "sent": "Mine."}])}
        with patch("blueprints.admin.jobs.jobs.get_application", return_value=row):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        for text in ("Tailor again", "Apply for this job", "https://acme.example/jobs/1", "Download resume",
                     "https://drive.google.com/file/d/abcdefghij12/view", "We build rockets.", "Strong match.", "Dear team",
                     "Why Acme?", "Because.", "What I sent", "Mine.", "Posted Nov 28", "on Greenhouse",
                     "Mark as applied", "Open in Drive", 'src="https://drive.google.com/file/d/abcdefghij12/preview"',
                     'href="https://drive.google.com/uc?export=download&amp;id=abcdefghij12"'):
            self.assertIn(text, body)
        for text in ("Approve", "✨"):
            self.assertNotIn(text, body)

    def test_mark_applied_is_one_tap_in_the_top_row(self):
        row = {**ROW, "status": "To apply"}
        with patch("blueprints.admin.jobs.jobs.get_application", return_value=row):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        actions = body[body.index('class="role-actions"'):body.index('class="role-grid"')]
        for text in ("Apply for this job", "Mark as applied", 'name="confirm" value="yes"', "Tailor resume",
                     "Edit details", "Skip"):
            self.assertIn(text, actions)
        self.assertNotIn("Applied on their site?", body)
        self.assertNotIn("role-step", body)

    def test_applied_asks_first_then_records(self):
        with patch("blueprints.admin.jobs.jobs.mark_applied") as mock_applied:
            body = self.client.post("/gc-admin/jobs/7/applied", data={"csrf_token": "test-csrf"}).get_data(as_text=True)
            self.assertIn("Did you press Submit on Acme", body)
            mock_applied.assert_not_called()
            resp = self.client.post("/gc-admin/jobs/7/applied", data={"csrf_token": "test-csrf", "confirm": "yes"})
        self.assertEqual(resp.status_code, 302)
        mock_applied.assert_called_once_with(7, TODAY)

    def test_applied_role_offers_undo(self):
        with patch("blueprints.admin.jobs.jobs.get_application",
                   return_value={**ROW, "applied_at": datetime(2026, 12, 1, 23, 42)}):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn("Applied Dec 1, 3:42 PM", body)
        self.assertIn("Not applied? Undo", body)
        with patch("blueprints.admin.jobs.jobs.undo_applied", return_value=True) as mock_undo:
            resp = self.client.post("/gc-admin/jobs/7/undo-applied", data={"csrf_token": "test-csrf"})
        self.assertEqual(resp.status_code, 302)
        mock_undo.assert_called_once_with(7, TODAY)

    @patch("blueprints.admin.jobs.jobs.update_application", return_value=ROW)
    def test_save_letter_and_what_i_sent(self, mock_update):
        self.client.post("/gc-admin/jobs/7", data={"csrf_token": "test-csrf", "cover_letter": "Dear team",
                                                   "question": ["Why Acme?", ""], "answer": ["Because.", ""],
                                                   "sent": ["Mine.", ""]})
        data = mock_update.call_args[0][1]
        self.assertEqual(data["cover_letter"], "Dear team")
        self.assertEqual(data["answers"], [{"question": "Why Acme?", "answer": "Because.", "sent": "Mine."}])

    def test_hiring_manager_box(self):
        contacts = [{"name": "Pat Lee", "title": "Director", "linkedin_url": "https://www.linkedin.com/in/patlee",
                     "email": "pat@acme.example", "email_source": "the job posting", "draft": "Hi Pat"},
                    {"name": "Sam Roe", "basis": "Recruiter", "draft": "Hi Sam"}]
        row = {**ROW, "hiring_contacts": json.dumps(contacts)}
        with patch("blueprints.admin.jobs.jobs.get_application", return_value=row):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
            for text in ("Hiring manager", "Pat Lee", "https://www.linkedin.com/in/patlee", "pat@acme.example",
                         "found on the job posting", "Hi Pat", "Sam Roe", "Recruiter",
                         "No public email. Send as a LinkedIn message instead.", 'data-copy-from="contact_draft_2"',
                         'name="contact_draft_2" form="roleForm"', 'name="cover_letter" form="roleForm"'):
                self.assertIn(text, body)
            with patch("blueprints.admin.jobs.jobs.update_application", return_value=row) as mock_update:
                self.client.post("/gc-admin/jobs/7", data={"csrf_token": "test-csrf", "cover_letter": "",
                                                           "contact_draft_2": "Hi Sam, edited"})
        saved = mock_update.call_args[0][1]["hiring_contacts"]
        self.assertEqual(saved[0]["draft"], "Hi Pat")
        self.assertEqual(saved[1]["draft"], "Hi Sam, edited")
        self.assertEqual(saved[0]["email"], "pat@acme.example")
        # Cover letter and hiring manager sit under the resume, outside the form tag.
        self.assertLess(body.index('id="roleForm"'), body.index('class="role-side"'))
        self.assertLess(body.index('class="role-side"'), body.index('id="hiring-manager"'))
        body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn("Not found yet", body)

    def test_edit_form(self):
        with patch("blueprints.admin.jobs.jobs.get_application", return_value={**ROW, "job_description": "We build X."}):
            body = self.client.get("/gc-admin/jobs/7/edit").get_data(as_text=True)
        for text in ('name="job_description"', "We build X.", 'name="fit_notes"', 'name="posted_on"', "Job board"):
            self.assertIn(text, body)

    def test_old_apply_queue_links_redirect(self):
        self.assertTrue(self.client.get("/gc-admin/jobs/queue").headers["Location"].endswith("/gc-admin/jobs/leads"))
        self.assertTrue(self.client.get("/gc-admin/jobs?status=To+apply").headers["Location"].endswith("/gc-admin/jobs/leads"))
        with patch("blueprints.admin.jobs.jobs.application_for_draft", return_value=7):
            self.assertTrue(self.client.get("/gc-admin/jobs/queue/3").headers["Location"].endswith("/gc-admin/jobs/7"))

    def test_job_leads_page_puts_today_first(self):
        found_today = {**ROW, "id": 8, "company": "Newco", "status": "To apply", "resume": None,
                       "created_at": datetime(2026, 12, 3, 18, 0)}   # Dec 3, 10 AM in Los Angeles
        older = {**ROW, "id": 9, "company": "Oldco", "status": "To apply", "resume": "https://drive.google.com/file/d/abcdefghij12/view",
                 "created_at": datetime(2026, 12, 3, 5, 0)}         # Dec 2, 9 PM in Los Angeles
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[found_today, older]) as mock_list:
            body = self.client.get("/gc-admin/jobs/leads").get_data(as_text=True)
        mock_list.assert_called_once_with(status="To apply", source=None, posted_days=None, today=TODAY, newest_found=True)
        self.assertLess(body.index("Found today"), body.index("Newco"))
        self.assertLess(body.index("Newco"), body.index("Earlier"))
        self.assertLess(body.index("Earlier"), body.index("Oldco"))
        self.assertIn("Resume ready", body)
        self.assertIn("No tailored resume yet", body)
        self.assertIn('href="/gc-admin/jobs/8"', body)

    def test_job_leads_fit_and_found_filters(self):
        new = {**ROW, "id": 8, "company": "Newco", "status": "To apply", "created_at": datetime(2026, 12, 3, 18, 0)}   # Dec 3
        recent = {**ROW, "id": 9, "company": "Twoday", "status": "To apply", "created_at": datetime(2026, 12, 1, 18, 0)}  # Dec 1
        old = {**ROW, "id": 10, "company": "Oldco", "status": "To apply", "created_at": datetime(2026, 11, 20, 18, 0)}  # Nov 20
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[new, recent, old]) as mock_list:
            body = self.client.get("/gc-admin/jobs/leads?fit=8&found=3").get_data(as_text=True)
        mock_list.assert_called_once_with(status="To apply", source=None, posted_days=None, today=TODAY, newest_found=True,
                                          fit_range=(8, 10))
        self.assertIn("Newco", body)
        self.assertIn("Twoday", body)
        self.assertNotIn("Oldco", body)
        self.assertIn("Found Dec 1", body)
        self.assertIn('<option value="8" selected>8+</option>', body)
        self.assertIn('<option value="3" selected>Last 3 days</option>', body)
        self.assertIn('name="fit" value="8"', body)      # Skip keeps the filters
        self.assertIn("Clear filters", body)
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[new, recent]):
            body = self.client.get("/gc-admin/jobs/leads?found=today&fit=bogus").get_data(as_text=True)
        self.assertIn("Newco", body)
        self.assertNotIn("Twoday", body)
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[]) as mock_list:
            self.client.get("/gc-admin/jobs/leads?fit=6")
        self.assertEqual(mock_list.call_args.kwargs["fit_range"], (6, 6))

    def test_skip_keeps_fit_and_found(self):
        with patch("blueprints.admin.jobs.jobs.get_application", return_value={**ROW, "status": "To apply"}), \
                patch("blueprints.admin.jobs.jobs.skip_lead", return_value=True):
            resp = self.client.post("/gc-admin/jobs/7/skip", data={"csrf_token": "test-csrf", "fit": "7", "found": "today"})
        self.assertIn("fit=7", resp.headers["Location"])
        self.assertIn("found=today", resp.headers["Location"])

    def test_manual_search_button(self):
        body = self.client.get("/gc-admin/jobs/leads").get_data(as_text=True)
        self.assertIn("Manual Search", body)
        self.assertIn("Email Search", body)
        self.assertIn("https://claude.ai/new?q=Email%20job%20search", body)
        self.assertIn("Backup Search", body)
        self.assertIn("https://claude.ai/new?q=Backup%20job%20search", body)
        self.assertIn('action="/gc-admin/jobs/leads/search" target="_blank"', body)
        with patch("blueprints.admin.jobs.jobs.request_manual_search", return_value=True):
            go = self.client.post("/gc-admin/jobs/leads/search", data={"csrf_token": "test-csrf"})
        self.assertTrue(go.headers["Location"].startswith("https://claude.ai/new?q=Manual%20job%20search"))
        with patch("blueprints.admin.jobs.jobs.request_manual_search", return_value=False):
            wait = self.client.post("/gc-admin/jobs/leads/search", data={"csrf_token": "test-csrf"})
        self.assertTrue(wait.headers["Location"].endswith("/gc-admin/jobs/leads?search=wait"))
        self.assertEqual(self.client.post("/gc-admin/jobs/leads/search").status_code, 400)  # CSRF

    def test_manual_search_cooldown_shown(self):
        state = {"pending": True, "can_run": False, "requested_at": datetime(2026, 12, 15, 15, 0), "done_at": None,
                 "next_at": datetime(2026, 12, 15, 23, 0)}
        with patch("blueprints.admin.jobs.jobs.manual_search_state", return_value=state):
            body = self.client.get("/gc-admin/jobs/leads?search=wait").get_data(as_text=True)
        self.assertIn("disabled", body.split("Manual Search")[0].rsplit("<button", 1)[-1])
        self.assertIn("once every 8 hours; next one from Dec 15, 3:00 PM", body)
        self.assertIn("running in Claude (started Dec 15, 7:00 AM)", body)

    def test_job_leads_empty(self):
        with patch("blueprints.admin.jobs.jobs.list_applications", return_value=[]):
            body = self.client.get("/gc-admin/jobs/leads").get_data(as_text=True)
        self.assertIn("Nothing new today yet.", body)

    def test_role_page_back_goes_to_its_list(self):
        lead = {**ROW, "status": "To apply"}
        with patch("blueprints.admin.jobs.jobs.get_application", return_value=lead), \
                patch("blueprints.admin.routes.jobs.get_application", return_value=lead):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn('class="admin-back" href="/gc-admin/jobs/leads"', body)
        with patch("blueprints.admin.routes.jobs.get_application", return_value=ROW):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn('class="admin-back" href="/gc-admin/jobs"', body)

    def test_drive_links(self):
        from blueprints.admin.jobs import drive_links
        self.assertEqual(drive_links("https://drive.google.com/file/d/abcdefghij12/view?usp=sharing"),
                         ("https://drive.google.com/file/d/abcdefghij12/preview",
                          "https://drive.google.com/uc?export=download&id=abcdefghij12"))
        self.assertEqual(drive_links("https://docs.google.com/document/d/abcdefghij12/edit"),
                         ("https://docs.google.com/document/d/abcdefghij12/preview",
                          "https://docs.google.com/document/d/abcdefghij12/export?format=docx"))
        self.assertEqual(drive_links("https://evil.example/file/d/abcdefghij12/view"), (None, None))
        self.assertEqual(drive_links(None), (None, None))

    def test_private_and_csrf(self):
        anon = self.app.test_client()
        for path in ("/gc-admin/jobs", "/gc-admin/jobs/new", "/gc-admin/jobs/7", "/gc-admin/jobs/7/edit"):
            self.assertEqual(anon.get(path).status_code, 302)
        self.assertEqual(self.client.post("/gc-admin/jobs/new", data={"company": "A", "role": "B"}).status_code, 400)
        self.assertEqual(self.client.post("/gc-admin/jobs/7/applied", data={"confirm": "yes"}).status_code, 400)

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
