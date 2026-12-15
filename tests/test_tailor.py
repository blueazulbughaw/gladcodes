"""Tailor resume on the site: services/tailor.py, services/resume_sources.py,
services/google_drive.py and their routes (blueprints/admin/jobs_tailor.py).
Claude and Google are never called: both are patched."""
import base64
import io
import json
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

from docx import Document

from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from database.db import utc_now
from services import google_drive, resume_sources, tailor

TODAY = date(2026, 12, 14)
SUMMARY = "Technical program manager who ships cross-team platform launches on time."
BULLET = "Led a migration of 40 services to a new deploy pipeline, cutting release time by half."


def make_master():
    doc = Document()
    doc.add_paragraph("Glad Cedeno")
    doc.add_paragraph(SUMMARY)
    doc.add_paragraph("EXPERIENCE")
    para = doc.add_paragraph()
    lead = para.add_run("Platform: ")
    lead.bold = True
    para.add_run(BULLET)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def texts(data):
    return [p.text for p in resume_sources.paragraphs(Document(io.BytesIO(data)))]


ROW = {"id": 7, "company": "Acme", "role": "Senior TPM", "location": "Remote", "status": "To apply",
       "job_description": "Lead platform programs.", "answers": json.dumps([{"question": "Why Acme?", "answer": ""}]),
       "resume": None, "tailor_error": None, "tailor_started_at": None, "tailor_requested_at": None}


class EditTests(unittest.TestCase):
    def test_numbered_text_skips_blank_lines(self):
        numbered = resume_sources.numbered_text(make_master())
        self.assertEqual(numbered[0], (0, "Glad Cedeno"))
        self.assertIn((1, SUMMARY), numbered)

    def test_rewrites_keep_formatting_and_refuse_short_lines(self):
        new_summary = "Technical program manager who ships AI platform launches across teams on time."
        new_bullet = "Platform: Led 40 services onto one deploy pipeline, halving release time for every team."
        data, applied = tailor.apply_edits(make_master(), [
            {"index": 1, "text": new_summary},
            {"index": 3, "text": new_bullet},
            {"index": 0, "text": "Somebody Else"},     # the name line: too short to edit
            {"index": 2, "text": "WORK HISTORY AND MORE"},
            {"index": 99, "text": "nowhere"},
            {"index": 1, "text": "x" * 400},          # far longer than the original
        ])
        self.assertEqual(applied, 2)
        lines = texts(data)
        self.assertEqual(lines[0], "Glad Cedeno")
        self.assertEqual(lines[1], new_summary)
        self.assertEqual(lines[2], "EXPERIENCE")
        self.assertEqual(lines[3], new_bullet)
        runs = resume_sources.paragraphs(Document(io.BytesIO(data)))[3].runs
        self.assertTrue(runs[0].bold)
        self.assertEqual(runs[0].text, "Platform: ")

    def test_file_name(self):
        self.assertEqual(tailor.file_name("Gladwin_Cedeno_Master_Resume.docx", "Acme Corp.", "Senior TPM, Platform"),
                         "Gladwin_Cedeno_Acme_Corp_Senior_TPM_Platform.docx")
        self.assertEqual(tailor.file_name(None, "Acme", "TPM"), "Resume_Acme_TPM.docx")

    def test_check_docx(self):
        resume_sources.check_docx(make_master())
        for bad in (b"", b"not a word file"):
            with self.assertRaises(resume_sources.SourceError):
                resume_sources.check_docx(bad)

    def test_folder_id(self):
        self.assertEqual(google_drive.folder_id("https://drive.google.com/drive/folders/1e0v9yaewla_1BTtq?usp=x"),
                         "1e0v9yaewla_1BTtq")
        self.assertIsNone(google_drive.folder_id("https://example.com/x"))


class StateTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.ctx = self.app.app_context()
        self.ctx.push()

    def tearDown(self):
        self.ctx.pop()

    def test_queued_without_api_key(self):
        """No API key (Glad's choice): Tailor only queues it for a Claude chat."""
        self.app.config["ANTHROPIC_API_KEY"] = ""
        now = utc_now()
        self.assertEqual(tailor.state({**ROW, "tailor_requested_at": now}), "queued")
        self.assertEqual(tailor.state(ROW), "idle")
        self.assertEqual(tailor.missing_setup(), [])
        self.assertEqual(tailor.run(7, TODAY), "queued")

    def test_states(self):
        self.app.config["ANTHROPIC_API_KEY"] = "k"
        now = utc_now()
        self.assertEqual(tailor.state(ROW), "idle")
        self.assertEqual(tailor.state({**ROW, "tailor_requested_at": now}), "waiting")
        self.assertEqual(tailor.state({**ROW, "tailor_requested_at": now, "tailor_started_at": now}), "running")
        self.assertEqual(tailor.state({**ROW, "tailor_requested_at": now,
                                       "tailor_started_at": now - timedelta(minutes=30)}), "waiting")
        self.assertEqual(tailor.state({**ROW, "tailor_error": "No key."}), "error")
        self.assertEqual(tailor.state({**ROW, "resume": "https://drive.google.com/file/d/abcdefghij12/view"}), "done")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config.update(TESTING=True, ANTHROPIC_API_KEY="k", GOOGLE_CLIENT_ID="c", GOOGLE_CLIENT_SECRET="s",
                               JOB_RESUME_FOLDER_URL="https://drive.google.com/drive/folders/folderid12345")
        self.ctx = self.app.app_context()
        self.ctx.push()

    def tearDown(self):
        self.ctx.pop()

    def _run(self, claude_result, row=ROW, claim=True):
        with patch("services.tailor._claim", return_value=claim), \
                patch("services.tailor.jobs.get_application", return_value=row), \
                patch("services.tailor.missing_setup", return_value=[]), \
                patch("services.tailor.resume_sources.get",
                      return_value={"master_docx": make_master(), "master_name": "Gladwin_Cedeno_Master_Resume.docx",
                                    "bank": "Bank", "about_me": "Me"}), \
                patch("services.tailor._ask_claude", return_value=claude_result) as ask, \
                patch("services.tailor.google_drive.upload_docx",
                      return_value="https://drive.google.com/file/d/newfile12345/view") as upload, \
                patch("services.tailor.jobs.update_from_claude") as save, \
                patch("services.tailor.execute") as execute:
            result = tailor.run(7, TODAY)
        return result, ask, upload, save, execute

    def test_no_cover_letter_unless_requested(self):
        result, ask, _, save, _ = self._run({"edits": [], "cover_letter": "Dear team", "answers": []})
        self.assertEqual(result, "done")
        self.assertIn("Cover letter wanted: no", ask.call_args[0][0])
        self.assertNotIn("cover_letter", save.call_args[0][1])

    def test_happy_path_saves_resume_letter_and_answers(self):
        result, ask, upload, save, _ = self._run({"edits": [{"index": 1, "text": SUMMARY + " Now with AI."}],
                                                  "cover_letter": "Dear team",
                                                  "answers": [{"question": "Why Acme?", "answer": "Because."}]},
                                                 row={**ROW, "cover_requested_at": datetime(2026, 12, 14)})
        self.assertIn("Cover letter wanted: yes", ask.call_args[0][0])
        self.assertEqual(result, "done")
        prompt = ask.call_args[0][0]
        self.assertIn("Lead platform programs.", prompt)
        self.assertIn(f"[1] {SUMMARY}", prompt)
        self.assertIn("- Why Acme?", prompt)
        name, data, folder = upload.call_args[0]
        self.assertEqual(name, "Gladwin_Cedeno_Acme_Senior_TPM.docx")
        self.assertEqual(folder, "folderid12345")
        self.assertIn(SUMMARY + " Now with AI.", texts(data))
        saved = save.call_args[0][1]
        self.assertEqual(saved["resume"], "https://drive.google.com/file/d/newfile12345/view")
        self.assertEqual(saved["cover_letter"], "Dear team")

    def test_second_press_while_running_does_nothing(self):
        result, ask, *_ = self._run({}, claim=False)
        self.assertEqual(result, "busy")
        ask.assert_not_called()

    def test_no_job_description_is_a_plain_error(self):
        with patch("services.tailor._fail") as fail, self.assertRaises(tailor.TailorError):
            self._run({}, row={**ROW, "job_description": ""})
        self.assertIn("job description", fail.call_args[0][1])

    def test_claude_errors_become_sentences(self):
        with patch("services.tailor._claim", return_value=True), \
                patch("services.tailor.jobs.get_application", return_value=ROW), \
                patch("services.tailor.missing_setup", return_value=[]), \
                patch("services.tailor.resume_sources.get", return_value={"master_docx": make_master()}), \
                patch("services.tailor._ask_claude", side_effect=tailor.TailorError("Claude is busy right now.")), \
                patch("services.tailor._fail") as fail, self.assertRaises(tailor.TailorError):
            tailor.run(7, TODAY)
        fail.assert_called_once_with(7, "Claude is busy right now.")

    def test_refusal_and_bad_json(self):
        def fake_stream(stop_reason, text):
            message = MagicMock(stop_reason=stop_reason, content=[MagicMock(type="text", text=text)])
            stream = MagicMock()
            stream.__enter__.return_value.get_final_message.return_value = message
            client = MagicMock()
            client.beta.messages.stream.return_value = stream
            return client
        with patch("services.tailor.anthropic.Anthropic", return_value=fake_stream("end_turn", '{"edits": [], "cover_letter": "", "answers": []}')) as made:
            self.assertEqual(tailor._ask_claude("p", "Acme")["edits"], [])
        kwargs = made.return_value.beta.messages.stream.call_args.kwargs
        self.assertEqual(kwargs["model"], "claude-opus-5-5")
        self.assertEqual(kwargs["output_config"]["format"]["type"], "json_schema")
        self.assertIn("Why Acme?", kwargs["system"])
        for stop, text in (("refusal", ""), ("max_tokens", "{"), ("end_turn", "not json")):
            with patch("services.tailor.anthropic.Anthropic", return_value=fake_stream(stop, text)), \
                    self.assertRaises(tailor.TailorError):
                tailor._ask_claude("p", "Acme")

    def test_missing_setup_lists_each_gap(self):
        self.app.config.update(ANTHROPIC_API_KEY="k", GOOGLE_CLIENT_ID="", JOB_RESUME_FOLDER_URL="")
        with patch("services.tailor.resume_sources.get", return_value={"master_docx": None}):
            missing = tailor.missing_setup()
        self.assertEqual(len(missing), 3)
        self.assertTrue(any("master resume" in m for m in missing))


class PageTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config.update(TESTING=True, GOOGLE_CLIENT_ID="cid", GOOGLE_CLIENT_SECRET="secret",
                               PUBLIC_SITE_URL="https://glad.codes/")
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        self.client.set_cookie(CSRF_COOKIE_NAME, "test-csrf")
        self.patches = [
            patch("blueprints.admin.jobs_tailor.jobs.get_application", return_value=ROW),
            patch("blueprints.admin.jobs_tailor.tailor.missing_setup", return_value=["Google Drive isn't connected (Connectors page)."]),
            patch("blueprints.admin.checkin.local_tz_name", return_value="America/Los_Angeles"),
            patch("blueprints.admin.jobs_tailor.local_today", return_value=TODAY),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_sources_page_shows_everything_claude_reads(self):
        sources = {"master_name": "Gladwin_Cedeno_Master_Resume.docx", "master_docx": make_master(),
                   "bank": "Shipped the badge printer.", "about_me": "Wants TPM roles.", "updated_at": None}
        with patch("blueprints.admin.jobs_tailor.resume_sources.get", return_value=sources):
            body = self.client.get("/gc-admin/jobs/sources").get_data(as_text=True)
        for text in ("Resume sources", "Gladwin_Cedeno_Master_Resume.docx", SUMMARY, "Shipped the badge printer.",
                     "Wants TPM roles.", 'class="admin-back" href="/gc-admin/jobs/leads"'):
            self.assertIn(text, body)
        self.assertNotIn("Before Tailor resume can work", body)

    def test_sources_save_and_upload(self):
        with patch("blueprints.admin.jobs_tailor.resume_sources.get", return_value={}), \
                patch("blueprints.admin.jobs_tailor.resume_sources.save_text") as save_text:
            body = self.client.post("/gc-admin/jobs/sources", data={"csrf_token": "test-csrf", "action": "text",
                                                                    "bank": "B", "about_me": "A"}).get_data(as_text=True)
        save_text.assert_called_once_with("B", "A", None)
        self.assertIn("Saved.", body)
        with patch("blueprints.admin.jobs_tailor.resume_sources.get", return_value={}), \
                patch("blueprints.admin.jobs_tailor.resume_sources.save_master") as save_master:
            self.client.post("/gc-admin/jobs/sources", content_type="multipart/form-data", data={
                "csrf_token": "test-csrf", "action": "master", "master": (io.BytesIO(make_master()), "Master.docx")})
            bad = self.client.post("/gc-admin/jobs/sources", content_type="multipart/form-data", data={
                "csrf_token": "test-csrf", "action": "master", "master": (io.BytesIO(b"x"), "resume.pdf")}).get_data(as_text=True)
        self.assertEqual(save_master.call_args[0][0], "Master.docx")
        self.assertEqual(save_master.call_count, 1)
        self.assertIn("isn&#39;t a Word", bad)

    def test_tailor_button_marks_it_and_returns_to_the_role(self):
        with patch("blueprints.admin.jobs_tailor.tailor.start") as start:
            resp = self.client.post("/gc-admin/jobs/7/tailor", data={"csrf_token": "test-csrf"})
        start.assert_called_once_with(7)
        loc = resp.headers["Location"]
        self.assertTrue(loc.startswith("https://claude.ai/new?q=Tailor%20my%20resume%20now"))
        self.assertIn("role%20%237", loc)  # this one posting only
        self.assertNotIn("search", loc.lower())
        self.app.config["ANTHROPIC_API_KEY"] = "k"
        with patch("blueprints.admin.jobs_tailor.tailor.start"):
            resp = self.client.post("/gc-admin/jobs/7/tailor", data={"csrf_token": "test-csrf"})
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/jobs/7"))

    def test_run_and_status_answer_json(self):
        with patch("blueprints.admin.jobs_tailor.tailor.run", return_value="done") as run:
            self.assertEqual(self.client.post("/gc-admin/jobs/7/tailor/run", data={"csrf_token": "test-csrf"}).get_json(),
                             {"state": "done"})
        run.assert_called_once_with(7, TODAY)
        with patch("blueprints.admin.jobs_tailor.tailor.run", side_effect=tailor.TailorError("No key.")):
            self.assertEqual(self.client.post("/gc-admin/jobs/7/tailor/run", data={"csrf_token": "test-csrf"}).get_json(),
                             {"state": "error", "error": "No key."})
        with patch("blueprints.admin.jobs_tailor.jobs.get_application", return_value={**ROW, "tailor_error": "No key."}):
            self.assertEqual(self.client.get("/gc-admin/jobs/7/tailor/status").get_json(),
                             {"state": "error", "error": "No key."})
        self.assertEqual(self.client.post("/gc-admin/jobs/7/tailor/run").status_code, 400)  # no CSRF

    def test_write_cover_letter_button(self):
        with patch("blueprints.admin.jobs.jobs.get_application", return_value={**ROW, "cover_letter": None}):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn("Write cover letter", body)
        with patch("blueprints.admin.jobs_tailor.jobs.request_cover") as req:
            resp = self.client.post("/gc-admin/jobs/7/cover", data={"csrf_token": "test-csrf"})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].startswith("https://claude.ai/new?q=Write%20my%20cover%20letter"))
        req.assert_called_once_with(7)
        with patch("blueprints.admin.jobs.jobs.get_application",
                   return_value={**ROW, "cover_letter": None, "cover_requested_at": utc_now()}):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn("Claude is writing it in the chat that opened", body)

    def test_role_page_queued_without_api_key(self):
        self.app.config["ANTHROPIC_API_KEY"] = ""
        with patch("blueprints.admin.jobs.jobs.get_application", return_value={**ROW, "tailor_requested_at": utc_now()}):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn('data-state="queued"', body)
        self.assertIn("Tailoring in Claude", body)
        self.assertIn('target="_blank"', body)
        self.assertNotIn("needs a little setup", body)
        self.assertEqual(self.client.post("/gc-admin/jobs/7/tailor/run", data={"csrf_token": "test-csrf"}).get_json(),
                         {"state": "queued"})

    def test_role_page_shows_progress_and_setup(self):
        self.app.config["ANTHROPIC_API_KEY"] = "k"
        now = utc_now()
        with patch("blueprints.admin.jobs.jobs.get_application", return_value={**ROW, "tailor_requested_at": now}), \
                patch("blueprints.admin.jobs.tailor.missing_setup", return_value=[]):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn("Tailoring your resume", body)
        self.assertIn('data-state="waiting"', body)
        with patch("blueprints.admin.jobs.jobs.get_application", return_value=ROW), \
                patch("blueprints.admin.jobs.tailor.missing_setup", return_value=["Your master resume isn't on the Resume sources page yet."]):
            body = self.client.get("/gc-admin/jobs/7").get_data(as_text=True)
        self.assertIn("needs a little setup first", body)
        self.assertIn('href="/gc-admin/jobs/sources"', body)

    def test_google_connect_and_callback(self):
        resp = self.client.get("/gc-admin/google/connect")
        location = resp.headers["Location"]
        self.assertTrue(location.startswith("https://accounts.google.com/o/oauth2/v2/auth?"))
        self.assertIn("redirect_uri=https%3A%2F%2Fglad.codes%2Fgc-admin%2Fgoogle%2Fcallback", location)
        self.assertIn("access_type=offline", location)
        state = location.split("state=")[1].split("&")[0]
        with patch("blueprints.admin.jobs_tailor.google_drive.finish_connect") as finish:
            bad = self.client.get("/gc-admin/google/callback?code=c&state=wrong")
            finish.assert_not_called()
            self.assertIn("google=error", bad.headers["Location"])
            self.client.get("/gc-admin/google/connect")  # fresh state cookie
            good = self.client.get(f"/gc-admin/google/callback?code=abc&state={self.client.get_cookie('gc_google_state', path='/gc-admin/google').value}")
        finish.assert_called_once_with("abc", "https://glad.codes/gc-admin/google/callback")
        self.assertIn("google=connected", good.headers["Location"])
        self.assertTrue(state)

    def test_private(self):
        self.client.delete_cookie(COOKIE_NAME)
        for path in ("/gc-admin/jobs/sources", "/gc-admin/jobs/7/tailor/status", "/gc-admin/google/connect"):
            self.assertEqual(self.client.get(path).status_code, 302)


class SyncTests(unittest.TestCase):
    """set_resume_source / get_resume_sources keep the site in step with the project."""

    def test_set_text_field(self):
        with patch("services.resume_sources.execute") as execute:
            resume_sources.set_field("career_history", text="# History\nAmEx", synced_by="Claude project")
        sql, params = execute.call_args[0]
        self.assertIn("SET career_history = %s", sql)
        self.assertEqual(params[:2], ("# History\nAmEx", "Claude project"))

    def test_set_rejects_bad_input(self):
        with patch("services.resume_sources.execute") as execute:
            for kwargs in ({"field": "secrets", "text": "x"}, {"field": "bank", "text": "  "},
                           {"field": "bank", "text": "x" * (resume_sources.MAX_TEXT + 1)},
                           {"field": "master_docx", "docx_base64": "not base64!"},
                           {"field": "master_docx", "docx_base64": base64.b64encode(b"nope").decode()}):
                with self.assertRaises(resume_sources.SourceError):
                    resume_sources.set_field(**kwargs)
        execute.assert_not_called()

    def test_set_master_docx(self):
        data = make_master()
        with patch("services.resume_sources.save_master") as save_master, \
                patch("services.resume_sources.execute") as execute:
            resume_sources.set_field("master_docx", docx_base64=base64.b64encode(data).decode(),
                                     file_name="Master.docx", synced_by="Claude project")
        save_master.assert_called_once_with("Master.docx", data)
        self.assertEqual(execute.call_args[0][1], ("Claude project",))

    def test_summary(self):
        row = {"master_name": "M.docx", "master_docx": make_master(), "bank": "Bank", "about_me": None,
               "career_history": "History", "synced_by": "Claude project", "updated_at": None}
        with patch("services.resume_sources.get", return_value=row):
            full = resume_sources.summary()
            short = resume_sources.summary(include_text=False)
        self.assertEqual(full["career_history"], "History")
        self.assertIn(SUMMARY, full["master_resume_text"])
        self.assertEqual(full["about_me"], "")
        self.assertEqual(short["bank_characters"], 4)
        self.assertNotIn("bank", short)
        self.assertNotIn("master_resume_text", short)

    def test_connector_tools(self):
        from services import mcp_server
        with patch("services.mcp_server.resume_sources.set_field") as set_field, \
                patch("services.mcp_server.resume_sources.summary", return_value={"bank_characters": 4}):
            out = mcp_server.call_tool("set_resume_source", {"field": "bank", "text": "Bank"}, date(2026, 12, 15))
            read = mcp_server.call_tool("get_resume_sources", {"include_text": False}, date(2026, 12, 15))
        self.assertTrue(out["saved"])
        set_field.assert_called_once_with("bank", text="Bank", docx_base64=None, file_name=None, synced_by=None)
        self.assertEqual(read, {"bank_characters": 4})
        reply = mcp_server.handle_one({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "set_resume_source", "arguments": {"field": "nope", "text": "x"}}}, lambda: date(2026, 12, 15))
        self.assertTrue(reply["result"]["isError"])


def contact_docx(*runs):
    doc = Document()
    doc.add_paragraph("Jane Example")
    p = doc.add_paragraph()
    for text in runs:
        p.add_run(text)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


class MaskTests(unittest.TestCase):
    def texts(self, data):
        return [p.text for p in Document(io.BytesIO(data)).paragraphs]

    def test_masks_formats_and_split_runs(self):
        for runs in (["a@b.com | (555) 010-1234 | site"], ["a@b.com | 555-010-1234"], ["+1 555.010.1234"],
                     ["a@b.com | (555) ", "010-", "1234", " | site"]):
            data, count = resume_sources.mask_phone(contact_docx(*runs))
            line = self.texts(data)[1]
            self.assertEqual(count, 1, runs)
            self.assertIn("XXX-XXX-1234", line)
            self.assertNotIn("010", line)
        self.assertEqual(self.texts(resume_sources.mask_phone(contact_docx("a | (555) ", "010-1234 | site"))[0])[1],
                         "a | XXX-XXX-1234 | site")

    def test_leaves_dates_and_masked_alone(self):
        data = contact_docx("2016 – 2021 | XXX-XXX-1234 | 14+ years")
        self.assertEqual(resume_sources.mask_phone(data), (data, 0))

    def test_save_master_masks(self):
        with patch("services.resume_sources.execute") as execute:
            resume_sources.save_master("M.docx", contact_docx("(555) 010-1234"))
        self.assertIn("XXX-XXX-1234", self.texts(execute.call_args[0][1][1])[1])


class PublishTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()

    def b64(self, data):
        return base64.b64encode(data).decode()

    def test_publishes_both(self):
        with patch("services.resume_sources.execute") as execute:
            name = resume_sources.publish_master(self.b64(contact_docx("XXX-XXX-1234")), self.b64(b"%PDF-1.7 x"),
                                                 "Master.docx", "Claude project", self.tmp)
        import os
        with open(os.path.join(self.tmp, name), "rb") as fh:
            self.assertEqual(fh.read(), b"%PDF-1.7 x")
        sqls = " ".join(c[0][0] for c in execute.call_args_list)
        self.assertIn("job_resume_sources SET master_name", sqls)
        self.assertIn("resume_meta SET file_path", sqls)

    def test_refuses_unmasked_or_bad(self):
        with patch("services.resume_sources.execute") as execute:
            for docx, pdf in ((contact_docx("(555) 010-1234"), b"%PDF-1.7"), (contact_docx("x"), b"not pdf"),
                              (b"nope", b"%PDF-1.7")):
                with self.assertRaises(resume_sources.SourceError):
                    resume_sources.publish_master(self.b64(docx), self.b64(pdf), None, None, self.tmp)
        execute.assert_not_called()


import mfa_stub  # noqa: E402  (authenticator check needs the DB; see test_mfa.py)


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()
