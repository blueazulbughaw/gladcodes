"""Tailor resume, done by the site itself (by request, Dec 2026).

One press on a role's page: Claude (Anthropic API) reads the job posting
plus Glad's Resume sources (master resume, bank, About me) and returns
rewrites of the master's summary/bullet/skills paragraphs, a cover letter
and answers to the role's open questions. The site applies the rewrites to
a copy of the master .docx (her fonts and layout stay), saves it to her
Applications folder in Google Drive and links it to the role.

Facts only come from her sources: the prompt forbids inventing anything,
and edits to short lines (names, titles, dates, headings) are refused here
too. A run is claimed once (tailor_started_at) so a double press or a
reload never pays twice; failures land in tailor_error as a plain sentence.
Never logs resume, bank or posting text."""
import io
import json
import logging
import re
from datetime import timedelta

import anthropic
from docx import Document
from flask import current_app

from database.db import execute, execute_count, utc_now
from services import google_drive, jobs, resume_sources

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
RUN_TIMEOUT = timedelta(minutes=10)   # a claim older than this is treated as dead
MIN_EDITABLE = 25                     # shorter lines are names, titles, dates, headings
MAX_GROWTH = 1.35                     # a rewrite may grow this much (keeps the page count)

SYSTEM = """You tailor Glad Cedeno's resume, cover letter and application answers for one job.

Sources you may use: the numbered master resume, her career history (the source of truth for facts; follow its OMIT and NDA notes), her bank of accomplishments, and the About me notes. Use ONLY facts found there. Never invent or inflate employers, job titles, dates, degrees, numbers, tools, or results. If the job asks for something she doesn't have, leave it out rather than imply it.

Resume edits:
- Return edits only for paragraphs whose wording should change: the summary, bullet points and skills lines. Never edit her name, contact line, section headings, job titles, company names, dates or education lines.
- Each edit gives the paragraph's number and its full new text. Keep each rewrite about the same length as the original so the resume keeps its page count.
- You may swap a weaker bullet for a stronger, relevant accomplishment from the bank, rewritten to fit that role.
- Mirror the posting's important keywords where they are true for her. Plain, confident, specific; no buzzword filler.

Cover letter: only when the prompt says "Cover letter wanted: yes"; otherwise return an empty string. When wanted: under 350 words, addressed to the hiring team, specific to this company and role, grounded in her real accomplishments. Plain text with blank lines between paragraphs. No placeholders.

Answers: answer each listed open question in her voice, 80-180 words each, true to her sources. If no questions are listed, answer one: "Why {company}?"."""

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["edits", "cover_letter", "answers"],
    "properties": {
        "edits": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["index", "text"],
            "properties": {"index": {"type": "integer"}, "text": {"type": "string"}}}},
        "cover_letter": {"type": "string"},
        "answers": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["question", "answer"],
            "properties": {"question": {"type": "string"}, "answer": {"type": "string"}}}},
    },
}


class TailorError(RuntimeError):
    pass


def runs_on_site():
    """True only when ANTHROPIC_API_KEY is set. Without it (Glad's choice,
    Dec 14 2026: no separate pay-as-you-go API bill) Tailor resume just
    marks the role requested, and a Claude chat on her own plan picks it up
    through the connector (list_applications shows tailor_requested),
    builds the resume, saves it to Drive and links it with
    update_application."""
    return bool(current_app.config.get("ANTHROPIC_API_KEY"))


def missing_setup():
    """What still needs setting up before Tailor resume can run on the site
    (plain sentences, empty when ready). Empty without an API key: then the
    site only queues the request for Claude. Cheap: no API calls."""
    if not runs_on_site():
        return []
    cfg = current_app.config
    missing = []
    if not google_drive.configured():
        missing.append("The Google sign-in keys aren't on the server yet.")
    elif not google_drive.status()["connected"]:
        missing.append("Google Drive isn't connected (Connectors page).")
    if not google_drive.folder_id(cfg.get("JOB_RESUME_FOLDER_URL")):
        missing.append("The Applications folder link isn't set on the server.")
    try:
        sources = resume_sources.get()
    except Exception:
        sources = {}
    if not sources.get("master_docx"):
        missing.append("Your master resume isn't on the Resume sources page yet.")
    return missing


# --- run bookkeeping ------------------------------------------------------------

def start(job_id):
    """Glad pressed Tailor resume: mark it requested (the page then starts
    the run and watches it)."""
    execute("UPDATE job_applications SET tailor_requested_at = %s, tailor_error = NULL WHERE id = %s",
            (utc_now(), job_id))


def _claim(job_id):
    now = utc_now()
    return execute_count(
        "UPDATE job_applications SET tailor_started_at = %s, tailor_error = NULL "
        "WHERE id = %s AND (tailor_started_at IS NULL OR tailor_started_at < %s)",
        (now, job_id, now - RUN_TIMEOUT)) == 1


def _fail(job_id, message):
    execute("UPDATE job_applications SET tailor_started_at = NULL, tailor_requested_at = NULL, tailor_error = %s "
            "WHERE id = %s", (message[:500], job_id))


def state(row):
    """"running" | "waiting" | "queued" | "done" | "error" | "idle" for the
    page's progress check. "queued" = requested, waiting for a Claude chat
    (no API key on the server)."""
    if row.get("tailor_error"):
        return "error"
    if not runs_on_site():
        return "queued" if row.get("tailor_requested_at") else ("done" if row.get("resume") else "idle")
    started = row.get("tailor_started_at")
    if started and started > utc_now() - RUN_TIMEOUT:
        return "running"
    if row.get("tailor_requested_at"):
        return "waiting"
    return "done" if row.get("resume") else "idle"


# --- the work -------------------------------------------------------------------

def _prompt(row, numbered, sources, questions):
    lines = "\n".join(f"[{i}] {text}" for i, text in numbered)
    asked = "\n".join(f"- {q}" for q in questions) or "(none listed)"
    return (f"<job>\nCompany: {row['company']}\nRole: {row['role']}\nLocation: {row.get('location') or ''}\n\n"
            f"{row['job_description']}\n</job>\n\n"
            f"<master_resume numbered=\"true\">\n{lines}\n</master_resume>\n\n"
            f"<bank>\n{sources.get('bank') or '(empty)'}\n</bank>\n\n"
            f"<about_me>\n{sources.get('about_me') or '(empty)'}\n</about_me>\n\n"
            f"<career_history>\n{sources.get('career_history') or '(empty)'}\n</career_history>\n\n"
            f"<open_questions>\n{asked}\n</open_questions>")


def _ask_claude(prompt, company):
    client = anthropic.Anthropic(api_key=current_app.config["ANTHROPIC_API_KEY"], max_retries=2)
    try:
        with client.beta.messages.stream(
            model=MODEL,
            max_tokens=32000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            system=SYSTEM.replace("{company}", company),
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            message = stream.get_final_message()
    except anthropic.AuthenticationError:
        raise TailorError("The Anthropic API key was turned down. Check ANTHROPIC_API_KEY on the server.")
    except anthropic.RateLimitError:
        raise TailorError("Claude is busy right now. Try again in a few minutes.")
    except anthropic.APIStatusError as err:
        log.error("tailor: Claude API error %s (request %s)", err.status_code, getattr(err, "request_id", None))
        raise TailorError("Claude had a problem. Try again in a few minutes.")
    except anthropic.APIConnectionError:
        raise TailorError("Couldn't reach Claude. Try again in a minute.")
    if message.stop_reason == "refusal":
        raise TailorError("Claude declined this one. Try again, or tailor it by hand.")
    if message.stop_reason == "max_tokens":
        raise TailorError("Claude's answer was cut off. Try again.")
    text = "".join(b.text for b in message.content if b.type == "text")
    try:
        return json.loads(text)
    except ValueError:
        raise TailorError("Claude's answer came back garbled. Try again.")


def apply_edits(master, edits):
    """A copy of the master .docx with the rewrites in, keeping each
    paragraph's formatting (and a bold lead-in when the rewrite keeps it).
    -> (bytes, how many edits were applied)."""
    doc = Document(io.BytesIO(master))
    paras = resume_sources.paragraphs(doc)
    applied = 0
    for edit in edits:
        index, text = edit.get("index"), (edit.get("text") or "").strip()
        if not isinstance(index, int) or not 0 <= index < len(paras) or not text:
            continue
        para = paras[index]
        original = para.text.strip()
        if len(original) < MIN_EDITABLE or len(text) > len(original) * MAX_GROWTH + 40:
            continue  # a heading/title/date line, or too long to keep the page count
        runs = para.runs
        if not runs:
            continue
        lead = runs[0].text
        if len(runs) > 1 and runs[0].bold and lead.strip() and text.startswith(lead):
            runs[1].text = text[len(lead):]
            rest = runs[2:]
        else:
            runs[0].text = text
            rest = runs[1:]
        for run in rest:
            run.text = ""
        applied += 1
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue(), applied


def file_name(master_name, company, role):
    """"Gladwin_Cedeno_Master_Resume.docx" + Acme + TPM -> "Gladwin_Cedeno_Acme_TPM.docx"."""
    stem = re.split(r"[_ -](?:master|resume)", (master_name or "Resume").rsplit(".", 1)[0], maxsplit=1, flags=re.I)[0] or "Resume"
    part = lambda s: re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:60]  # noqa: E731
    return f"{part(stem)}_{part(company)}_{part(role)}.docx"


def run(job_id, today):
    """Do the whole job for one role. -> "done" | "busy"; failures are
    stored in tailor_error (and re-raised as TailorError)."""
    if not runs_on_site():
        return "queued"
    if not _claim(job_id):
        return "busy"
    try:
        row = jobs.get_application(job_id)
        if not row:
            raise TailorError("That role is gone.")
        missing = missing_setup()
        if missing:
            raise TailorError(missing[0])
        if not (row.get("job_description") or "").strip():
            raise TailorError("Add the job description first (Edit details), so Claude knows what to tailor to.")
        sources = resume_sources.get()
        numbered = resume_sources.numbered_text(sources["master_docx"])
        questions = [a["question"] for a in jobs.answers_of(row) if a.get("question")]
        prompt = _prompt(row, numbered, sources, questions)
        prompt += "\n\nCover letter wanted: " + ("yes" if row.get("cover_requested_at") else "no")
        result = _ask_claude(prompt, row["company"])
        docx_bytes, _ = apply_edits(sources["master_docx"], result.get("edits") or [])
        folder = google_drive.folder_id(current_app.config["JOB_RESUME_FOLDER_URL"])
        link = google_drive.upload_docx(file_name(sources.get("master_name"), row["company"], row["role"]),
                                        docx_bytes, folder)
        update = {"resume": link, "answers": result.get("answers") or []}
        if row.get("cover_requested_at") and result.get("cover_letter"):
            update["cover_letter"] = result["cover_letter"]
        jobs.update_from_claude(job_id, update, today)
        execute("UPDATE job_applications SET tailor_started_at = NULL, tailor_error = NULL, tailored_at = %s "
                "WHERE id = %s", (utc_now(), job_id))
        return "done"
    except (TailorError, google_drive.DriveError, resume_sources.SourceError, jobs.JobError) as err:
        _fail(job_id, str(err))
        raise TailorError(str(err))
    except Exception:
        log.exception("tailor: unexpected failure for job %s", job_id)
        _fail(job_id, "Something went wrong while tailoring. Try again.")
        raise TailorError("Something went wrong while tailoring. Try again.")
