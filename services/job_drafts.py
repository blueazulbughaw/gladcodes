"""Apply queue (Phase 1 of one-tap apply): application drafts waiting for
Glad's review (`job_drafts` table). Claude adds a draft through the
connector (add_draft) with the fit notes, the tailored cover letter and the
form answers; Glad reviews it on /gc-admin/jobs/queue, can attach the
tailored resume file, and taps Approve, Skip or "I submitted".

"Questions for you" (`questions` column): when Claude isn't sure of a fact
it asks here instead of guessing. Glad answers in the box on the page
(autosaves); the next run reads the answers, fixes the draft and marks each
question used. Approve warns while any question is unanswered.

Nothing here ever sends an application anywhere. The site only stores and
shows; Glad presses Submit herself on the company's own page. Approving
puts the role in the tracker (job_applications, services/jobs.py) as
"To apply"; "I submitted" moves it to "Applied".

Private like everything under /gc-admin: nothing in blueprints/public reads
this table, and the connector can never delete a draft.
"""
import json

from database.db import execute, query, query_one, utc_now
from services import jobs

STATUSES = ("To review", "Approved", "Submitted", "Skipped")
# The queue page's tabs: once Glad applies, a draft leaves the queue (it's in
# Applications, which links back to it for Undo).
QUEUE_STATUSES = ("To review", "Approved", "Skipped")
STATUS_KEYS = {s: s.lower().replace(" ", "-") for s in STATUSES}

# Draft fields shared with the tracker reuse jobs' validation.
SHARED_FIELDS = ("company", "role", "location", "fit", "job_url", "source", "resume")
TEXT_LIMITS = {"fit_notes": 5000, "cover_letter": 20000, "job_description": 30000}
MAX_ANSWERS = 40
MAX_QUESTION = 1000
MAX_ANSWER = 5000
MAX_QUESTIONS = 20
MAX_LIST = 200

# Tailored resume attached on the review page (stored in the DB, never on disk
# or in /static, so it's only reachable behind the admin login).
MAX_FILE_BYTES = 2 * 1024 * 1024
FILE_TYPES = {
    ".docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"PK\x03\x04"),
    ".pdf": ("application/pdf", b"%PDF-"),
}

# Columns read for lists (never the file bytes).
_LIST_COLUMNS = ("id, company, role, location, fit, job_url, source, resume, fit_notes, cover_letter, answers, "
                 "questions, status, application_id, before_submit, resume_file_name, job_description, "
                 "tailor_requested_at, submitted_at, created_at, updated_at")


class DraftError(ValueError):
    """Bad input; the message is safe to show Glad or Claude."""


def clean_answers(value):
    """-> list of {"question", "answer"[, "sent"]}: "answer" is Claude's
    suggestion, "sent" the words Glad actually submitted (only she writes it)."""
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise DraftError("answers must be a list of {question, answer}")
    if len(value) > MAX_ANSWERS:
        raise DraftError(f"too many answers (max {MAX_ANSWERS})")
    out = []
    for number, item in enumerate(value, start=1):
        if not isinstance(item, dict) or set(item) - {"question", "answer", "sent"}:
            raise DraftError(f"answer {number} must be {{question, answer}}")
        question = item.get("question")
        answer = item.get("answer")
        if not isinstance(question, str) or not question.strip():
            raise DraftError(f"answer {number} needs a question")
        if not isinstance(answer, str):
            raise DraftError(f"answer {number} needs an answer (text)")
        sent = item.get("sent") or ""
        if not isinstance(sent, str):
            raise DraftError(f"answer {number}: sent must be text")
        question, answer, sent = question.strip(), answer.strip(), sent.strip()
        if len(question) > MAX_QUESTION or len(answer) > MAX_ANSWER or len(sent) > MAX_ANSWER:
            raise DraftError(f"answer {number} is too long")
        out.append({"question": question, "answer": answer, **({"sent": sent} if sent else {})})
    return out


def clean_questions(value):
    """-> list of {"question", "answer", "used"}. Claude sends questions
    (answer usually empty); Glad fills the answers on the page."""
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise DraftError("questions must be a list of {question, answer, used}")
    if len(value) > MAX_QUESTIONS:
        raise DraftError(f"too many questions (max {MAX_QUESTIONS})")
    out = []
    for number, item in enumerate(value, start=1):
        if not isinstance(item, dict) or set(item) - {"question", "answer", "used"}:
            raise DraftError(f"question {number} must be {{question, answer, used}}")
        question = item.get("question")
        answer = item.get("answer") or ""
        used = item.get("used", False)
        if not isinstance(question, str) or not question.strip():
            raise DraftError(f"question {number} needs text")
        if not isinstance(answer, str):
            raise DraftError(f"question {number}: answer must be text")
        if not isinstance(used, bool):
            raise DraftError(f"question {number}: used must be true or false")
        question, answer = question.strip(), answer.strip()
        if len(question) > MAX_QUESTION or len(answer) > MAX_ANSWER:
            raise DraftError(f"question {number} is too long")
        out.append({"question": question, "answer": answer, "used": used})
    return out


def clean(data, partial=False):
    """Validate a draft -> {column: value}. Unknown keys are refused."""
    if not isinstance(data, dict):
        raise DraftError("expected an object")
    allowed = set(SHARED_FIELDS) | set(TEXT_LIMITS) | {"answers", "questions"}
    unknown = [k for k in data if k not in allowed]
    if unknown:
        raise DraftError(f"unknown field(s): {', '.join(sorted(unknown))}")
    shared = {k: v for k, v in data.items() if k in SHARED_FIELDS}
    try:
        out = jobs.clean(shared, partial=True)
    except jobs.JobError as err:
        raise DraftError(str(err))
    if not partial:
        for name in jobs.REQUIRED:
            if not out.get(name):
                raise DraftError(f"{name} is required")
    for name, limit in TEXT_LIMITS.items():
        if name not in data:
            continue
        value = data[name]
        if value is None or value == "":
            out[name] = None
            continue
        if not isinstance(value, str):
            raise DraftError(f"{name} must be text")
        value = value.strip()
        if len(value) > limit:
            raise DraftError(f"{name} is too long (max {limit} characters)")
        out[name] = value or None
    if "answers" in data:
        out["answers"] = json.dumps(clean_answers(data["answers"]), ensure_ascii=False)
    if "questions" in data:
        out["questions"] = json.dumps(clean_questions(data["questions"]), ensure_ascii=False)
    return out


def answers_of(row):
    try:
        value = json.loads(row.get("answers") or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def questions_of(row):
    try:
        value = json.loads(row.get("questions") or "[]")
    except ValueError:
        return []
    return [q for q in value if isinstance(q, dict) and q.get("question")] if isinstance(value, list) else []


def unanswered(row):
    """Questions still waiting for Glad's answer."""
    return [q for q in questions_of(row) if not (q.get("answer") or "").strip()]


def serialize(row, full=False):
    """DB row -> JSON-safe dict for the connector (no file bytes). The job
    description is long, so lists only say it's there; full=True (one
    draft asked for by id) includes it."""
    if row is None:
        return None
    out = {name: row.get(name) for name in ("id", "status", "application_id") + SHARED_FIELDS}
    out["fit_notes"] = row.get("fit_notes")
    out["cover_letter"] = row.get("cover_letter")
    out["answers"] = answers_of(row)
    questions = questions_of(row)
    out["questions"] = questions
    out["questions_to_read"] = sum(1 for q in questions if q.get("answer") and not q.get("used"))
    out["questions_unanswered"] = len(unanswered(row))
    out["resume_file_attached"] = bool(row.get("resume_file_name"))
    out["tailor_requested"] = bool(row.get("tailor_requested_at"))
    out["has_job_description"] = bool(row.get("job_description"))
    if full:
        out["job_description"] = row.get("job_description")
    created = row.get("created_at")
    out["created_at"] = created.isoformat() if created else None
    return out


# --- reads ----------------------------------------------------------------------

def list_drafts(status=None, limit=MAX_LIST):
    params = []
    sql = f"SELECT {_LIST_COLUMNS} FROM job_drafts"
    if status:
        if status not in STATUSES:
            raise DraftError(f"status must be one of: {', '.join(STATUSES)}")
        sql += " WHERE status = %s"
        params.append(status)
    try:
        limit = max(1, min(int(limit), MAX_LIST))
    except (TypeError, ValueError):
        limit = MAX_LIST
    sql += " ORDER BY id DESC LIMIT %s"
    return query(sql, tuple(params) + (limit,))


def get_draft(draft_id):
    return query_one(f"SELECT {_LIST_COLUMNS} FROM job_drafts WHERE id = %s", (draft_id,))


def get_resume_file(draft_id):
    return query_one("SELECT resume_file_name, resume_file FROM job_drafts WHERE id = %s AND resume_file IS NOT NULL",
                     (draft_id,))


def find_open_duplicate(company, role):
    """A draft for the same company + role that isn't Skipped."""
    return query_one(f"SELECT {_LIST_COLUMNS} FROM job_drafts WHERE company = %s AND role = %s "
                     "AND status <> 'Skipped' LIMIT 1", (company.strip(), role.strip()))


def status_counts():
    rows = query("SELECT status, COUNT(*) AS n FROM job_drafts GROUP BY status")
    counts = {s: 0 for s in STATUSES}
    for row in rows:
        if row["status"] in counts:
            counts[row["status"]] = row["n"]
    return counts


# --- writes ---------------------------------------------------------------------

def add_draft(data, allow_duplicate=False):
    """-> {"saved": True, "id", "already_in_tracker"} or
    {"saved": False, "duplicate": True, "existing": row}."""
    values = clean(data)
    existing = find_open_duplicate(values["company"], values["role"])
    if existing and not allow_duplicate:
        return {"saved": False, "duplicate": True, "existing": existing}
    tracked = jobs.find_duplicate(values["company"], values["role"])
    now = utc_now()
    values.update({"status": "To review", "created_at": now, "updated_at": now})
    columns = list(values)
    draft_id = execute(f"INSERT INTO job_drafts ({', '.join(columns)}) "
                       f"VALUES ({', '.join(['%s'] * len(columns))})", tuple(values.values()))
    return {"saved": True, "id": draft_id, "already_in_tracker": tracked}


def update_draft(draft_id, data, extra=None):
    """Glad's edits on the review page (cover letter, answers, notes...).
    extra = system columns set alongside (e.g. clearing the tailor request)."""
    values = clean(data, partial=True)
    if not values:
        raise DraftError("nothing to change")
    _set(draft_id, {**values, **(extra or {})})


EDITABLE_BY_CLAUDE = ("To review", "Approved")


def update_from_claude(draft_id, data):
    """The connector's update_draft: fill in fields later (e.g. the cover
    letter once Glad picks the role). Only drafts still To review or
    Approved; never the status. -> row, or None when there's no such draft."""
    if not clean(data, partial=True):  # bad input fails before any lookup
        raise DraftError("nothing to change")
    row = get_draft(draft_id)
    if not row:
        return None
    if row["status"] not in EDITABLE_BY_CLAUDE:
        raise DraftError(f"This draft is {row['status']}; only drafts To review or Approved can be changed.")
    if "questions" in data:
        data = {**data, "questions": keep_answers(questions_of(row), clean_questions(data["questions"]))}
    if "answers" in data:
        data = {**data, "answers": keep_sent(answers_of(row), clean_answers(data["answers"]))}
    if TAILOR_FIELDS & set(data):
        update_draft(draft_id, data, {"tailor_requested_at": None})  # done: Claude filled it in
    else:
        update_draft(draft_id, data)
    return get_draft(draft_id)


# Sending any of these counts as Claude having tailored the draft.
TAILOR_FIELDS = {"cover_letter", "answers", "resume"}


def keep_sent(old, new):
    """Only Glad writes what she sent: Claude's list keeps her "sent" text
    (matched by question), and a question she answered is never dropped."""
    sent = {a["question"]: a["sent"] for a in old if a.get("sent")}
    out = [{**{k: v for k, v in a.items() if k != "sent"},
            **({"sent": sent[a["question"]]} if a["question"] in sent else {})} for a in new]
    asked = {a["question"] for a in new}
    return out + [a for a in old if a.get("sent") and a["question"] not in asked]


def keep_answers(old, new):
    """Claude resending the list never wipes an answer Glad already gave:
    a question sent with an empty answer keeps the saved one (same text)."""
    saved = {q["question"]: q.get("answer") or "" for q in old}
    return [{**q, "answer": q["answer"] or saved.get(q["question"], "")} for q in new]


def save_question_answers(draft_id, answers):
    """Glad's answers from the page: {question text: answer}. Matched by
    text, so a list Claude changed meanwhile can't put an answer under the
    wrong question. Editing an answer makes it unread again. -> row."""
    row = get_draft(draft_id)
    if not row:
        return None
    changed = False
    questions = questions_of(row)
    for q in questions:
        if q["question"] not in answers:
            continue
        answer = (answers[q["question"]] or "").strip()
        if len(answer) > MAX_ANSWER:
            raise DraftError("That answer is too long (max 5,000 characters).")
        if answer != (q.get("answer") or ""):
            q["answer"], q["used"] = answer, False
            changed = True
    if changed:
        _set(draft_id, {"questions": json.dumps(questions, ensure_ascii=False)})
        row = get_draft(draft_id)
    return row


def _set(draft_id, values):
    values = {**values, "updated_at": utc_now()}
    assignments = ", ".join(f"{name} = %s" for name in values)  # names come from known fields only
    execute(f"UPDATE job_drafts SET {assignments} WHERE id = %s", tuple(values.values()) + (draft_id,))


def attach_resume(draft_id, filename, raw):
    """Validate type (extension + file signature) and size, then store it."""
    name = (filename or "").strip().replace("\\", "/").split("/")[-1]
    ext = name[name.rfind("."):].lower() if "." in name else ""
    if ext not in FILE_TYPES:
        raise DraftError("Attach a .docx or .pdf file.")
    if len(raw) > MAX_FILE_BYTES:
        raise DraftError("That file is too big (max 2 MB).")
    if not raw.startswith(FILE_TYPES[ext][1]):
        raise DraftError(f"That doesn't look like a real {ext} file.")
    _set(draft_id, {"resume_file_name": name[:255], "resume_file": raw})


def mimetype_for(filename):
    ext = filename[filename.rfind("."):].lower() if "." in filename else ""
    return FILE_TYPES.get(ext, ("application/octet-stream", b""))[0]


def approve(draft_id, today):
    """Put the role in the tracker as "To apply" (or link the row already
    there) and mark the draft Approved. -> the tracker row id."""
    row = get_draft(draft_id)
    if not row:
        return None
    app_id = row.get("application_id")
    if not app_id:
        existing = jobs.find_duplicate(row["company"], row["role"])
        if existing:
            app_id = existing["id"]
        else:
            data = {k: row.get(k) for k in SHARED_FIELDS + ("job_description",) if row.get(k) not in (None, "")}
            data["next_step"] = APPROVED_STEP
            app_id = jobs.add_application(data, today)["id"]
    _set(draft_id, {"status": "Approved", "application_id": app_id})
    return app_id


APPROVED_STEP = "Approved in the apply queue. Apply on the company's page, then tap I submitted."
# Tracker fields "I submitted" changes, saved first so undo_submitted can put them back.
SNAPSHOT_FIELDS = ("status", "next_step", "applied_on")


def _tracker_snapshot(app_id):
    row = jobs.get_application(app_id) or {}
    out = {name: row.get(name) for name in SNAPSHOT_FIELDS}
    if out["applied_on"] is not None:
        out["applied_on"] = out["applied_on"].isoformat()
    return json.dumps(out)


def mark_submitted(draft_id, today):
    """Glad applied on the company's page: the tracker row becomes Applied.
    The row's status/next step/applied date from before are kept on the draft
    (before_submit) so a mistaken tap can be undone exactly."""
    app_id = approve(draft_id, today)  # also fine if it was approved already
    if app_id is None:
        return None
    before = _tracker_snapshot(app_id)
    jobs.update_application(app_id, {"status": "Applied", "next_step": "Applied. Waiting to hear back."}, today)
    _set(draft_id, {"status": "Submitted", "before_submit": before, "submitted_at": utc_now()})
    return app_id


def undo_submitted(draft_id, today):
    """Undo "I submitted": the draft goes back to Approved and the tracker
    row back to what it was before. A tracker row that has moved on since
    (Interviewing, Rejected...) is left alone. -> True, or False when the
    draft isn't Submitted."""
    row = get_draft(draft_id)
    if not row or row.get("status") != "Submitted":
        return False
    app_id = row.get("application_id")
    tracker = jobs.get_application(app_id) if app_id else None
    if tracker and tracker.get("status") == "Applied":
        try:
            before = json.loads(row.get("before_submit") or "null")
        except ValueError:
            before = None
        if not isinstance(before, dict) or before.get("status") not in jobs.STATUSES:
            before = {"status": "To apply", "next_step": APPROVED_STEP, "applied_on": None}
        jobs.update_application(app_id, {name: before.get(name) for name in SNAPSHOT_FIELDS}, today)
    _set(draft_id, {"status": "Approved", "before_submit": None, "submitted_at": None})
    return True


def request_tailor(draft_id):
    """Glad tapped Tailor: Claude sees tailor_requested in list_drafts."""
    _set(draft_id, {"tailor_requested_at": utc_now()})


def tailor_for_application(app_row):
    """Tailor from an Applications row: reuse its draft (linked, or the same
    company + role and not Skipped), else start one from the row. -> draft id."""
    found = query_one("SELECT id FROM job_drafts WHERE application_id = %s OR (company = %s AND role = %s "
                      "AND status <> 'Skipped') ORDER BY id DESC LIMIT 1",
                      (app_row["id"], app_row["company"], app_row["role"]))
    if found:
        request_tailor(found["id"])
        return found["id"]
    now = utc_now()
    values = {k: app_row.get(k) for k in SHARED_FIELDS + ("job_description",) if app_row.get(k) not in (None, "")}
    values.update({"status": "Approved" if app_row.get("status") == "To apply" else "To review",
                   "application_id": app_row["id"], "tailor_requested_at": now, "created_at": now, "updated_at": now})
    columns = list(values)
    return execute(f"INSERT INTO job_drafts ({', '.join(columns)}) "
                   f"VALUES ({', '.join(['%s'] * len(columns))})", tuple(values.values()))


def draft_ids_by_application():
    """{application_id: newest draft id}, for the Applications page's links."""
    rows = query("SELECT application_id, MAX(id) AS id FROM job_drafts WHERE application_id IS NOT NULL "
                 "GROUP BY application_id")
    return {r["application_id"]: r["id"] for r in rows}


def skip(draft_id):
    _set(draft_id, {"status": "Skipped"})


def delete_draft(draft_id):
    """Admin page only; the connector never deletes."""
    execute("DELETE FROM job_drafts WHERE id = %s", (draft_id,))
