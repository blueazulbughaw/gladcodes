"""Glad's job search tracker: every role she is considering or has applied
to (`job_applications` table). Used by the private Job search page
(blueprints/admin/jobs.py) and by the Claude connector's job tools
(services/mcp_server.py), so a daily job-search task can add new roles and
update statuses.

Private like everything under /gc-admin: nothing in blueprints/public reads
this table. The connector can list, add and update, never delete (only the
admin page can delete a row).
"""
import json
import re
from datetime import date, timedelta
from urllib.parse import quote

from database.db import execute, execute_count, query, query_one, utc_now

STATUSES = ("To apply", "Applied", "Interviewing", "Offer", "Rejected", "Withdrawn", "Skipped")
# CSS modifier per status (admin.css .job-status--<key>)
STATUS_KEYS = {s: s.lower().replace(" ", "-") for s in STATUSES}
LEAD_STATUS = "To apply"  # Job leads page; everything after it is on Applications
APPLIED_STATUSES = tuple(s for s in STATUSES if s != LEAD_STATUS)
SKIPPED_STATUS = "Skipped"  # a lead Glad passed on (Skip on Job leads)
# Shown in their own sections below the main Applications list.
SECTION_STATUSES = (SKIPPED_STATUS, "Rejected")

# column -> (kind, max length / range)
FIELDS = {
    "company": ("text", 200),
    "role": ("text", 300),
    "location": ("text", 200),
    "pay_min": ("money", None),
    "pay_max": ("money", None),
    "fit": ("fit", None),
    "status": ("status", None),
    "applied_on": ("date", None),
    "posted_on": ("date", None),
    "last_update": ("date", None),
    "next_step": ("text", 2000),
    "job_url": ("url", 1000),
    "resume": ("text", 1000),  # a link or a file name (often a .docx in the Resume Project)
    "source": ("text", 100),
    # The posting, saved so it survives the role closing. Never in lists sent
    # to Claude (has_job_description says it's there).
    "job_description": ("text", 30000),
    # Claude's prep, kept on the role itself (the separate apply queue was
    # folded in here, Dec 2026): fit check, cover letter, and answers to open
    # questions like "Why Anthropic?" ({question, answer = Claude's
    # suggestion, sent = what Glad actually submitted}).
    "fit_notes": ("text", 5000),
    "cover_letter": ("text", 20000),
    "answers": ("answers", None),
    # Who to reach out to (by request, Dec 17 2026): the likely hiring manager
    # Claude found on LinkedIn, with an outreach draft. A list of
    # {name, title, linkedin_url, email, email_source, basis, draft}. Email
    # only when it's published somewhere (email_source says where): never a
    # guessed name@company pattern. Nothing is ever sent; Glad sends it.
    "hiring_contacts": ("contacts", None),
}
# Long text: lists only say it's there (has_<name>); serialize(full=True) has it.
LONG_FIELDS = ("job_description", "fit_notes", "cover_letter", "answers", "hiring_contacts")
MAX_ANSWERS = 20
MAX_ANSWER = 5000
MAX_CONTACTS = 5
# contact key -> max length; name is required, the rest optional.
CONTACT_FIELDS = {"name": 200, "title": 300, "linkedin_url": 1000, "email": 254, "email_source": 500,
                  "basis": 200, "draft": 5000}
_EMAIL = re.compile(r"^[^@\s<>\"']+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
APPLIED_STEP = "Applied. Waiting to hear back."
# Claude sending any of these = it tailored the role (clears the Tailor request).
TAILOR_FIELDS = {"answers", "resume"}
# Cover letters are on demand (Glad, Dec 14 2026, to save credits): Claude
# writes one only after she taps "Write cover letter" (cover_requested) or
# when the posting asks for one. Sending cover_letter clears the request.
POSTED_WITHIN = {"7": 7, "14": 14, "30": 30}  # filter: posted in the last N days
# Job leads filters (by request, Jan 2027). Fit: (lowest, highest) score shown;
# "6" is the stretch band, 6 only. Found: added today or in the last N days.
FIT_FILTERS = {"9": (9, 10), "8": (8, 10), "7": (7, 10), "6": (6, 6)}
FOUND_WITHIN = {"today": 0, "3": 3, "7": 7, "14": 14, "30": 30}
REQUIRED = ("company", "role")
MAX_IMPORT_BYTES = 2_000_000
MAX_LIST = 500


class JobError(ValueError):
    """Bad input; the message is safe to show Glad or Claude."""


def _clean_value(name, value):
    kind, limit = FIELDS[name]
    if kind == "answers":
        return _clean_answers(value)
    if kind == "contacts":
        return _clean_contacts(value)
    if value is None or (isinstance(value, str) and not value.strip()):
        if kind == "status":
            raise JobError(f"status must be one of: {', '.join(STATUSES)}")
        return None
    if kind in ("text", "url"):
        if not isinstance(value, str):
            raise JobError(f"{name} must be text")
        value = value.strip()
        if len(value) > limit:
            raise JobError(f"{name} is too long (max {limit} characters)")
        # Shown as a link on the page: only real web addresses, never javascript: etc.
        if kind == "url" and not value.lower().startswith(("https://", "http://")):
            raise JobError(f"{name} must start with https:// or http://")
        return value
    if kind == "status":
        match = next((s for s in STATUSES if isinstance(value, str) and s.lower() == value.strip().lower()), None)
        if not match:
            raise JobError(f"status must be one of: {', '.join(STATUSES)}")
        return match
    if kind == "date":
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value).strip()[:10])
        except ValueError:
            raise JobError(f"{name} must be a date, YYYY-MM-DD")
    if kind in ("money", "fit"):
        if isinstance(value, bool):
            raise JobError(f"{name} must be a whole number")
        try:
            number = int(str(value).replace(",", "").replace("$", "").strip()) if not isinstance(value, int) else value
        except ValueError:
            raise JobError(f"{name} must be a whole number")
        if kind == "fit" and not 1 <= number <= 10:
            raise JobError("fit must be 1 to 10")
        if kind == "money" and not 0 <= number <= 10_000_000:
            raise JobError(f"{name} looks wrong (yearly pay in dollars, e.g. 150000)")
        return number
    raise JobError(f"unknown field {name}")


def _clean_answers(value):
    """A list of {question, answer[, sent]} -> JSON text (None when empty)."""
    if value in (None, "", []):
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise JobError("answers must be a list of {question, answer}")
    if not isinstance(value, list):
        raise JobError("answers must be a list of {question, answer}")
    if len(value) > MAX_ANSWERS:
        raise JobError(f"too many answers (max {MAX_ANSWERS})")
    out = []
    for number, item in enumerate(value, start=1):
        if not isinstance(item, dict) or set(item) - {"question", "answer", "sent"}:
            raise JobError(f"answer {number} must be {{question, answer}}")
        texts = {k: item.get(k) or "" for k in ("question", "answer", "sent")}
        if not all(isinstance(v, str) for v in texts.values()):
            raise JobError(f"answer {number} must be text")
        texts = {k: v.strip() for k, v in texts.items()}
        if not texts["question"]:
            raise JobError(f"answer {number} needs a question")
        if len(texts["question"]) > 1000 or len(texts["answer"]) > MAX_ANSWER or len(texts["sent"]) > MAX_ANSWER:
            raise JobError(f"answer {number} is too long")
        out.append({"question": texts["question"], "answer": texts["answer"],
                    **({"sent": texts["sent"]} if texts["sent"] else {})})
    return json.dumps(out, ensure_ascii=False) if out else None


def _clean_contacts(value):
    """A list of hiring contacts -> JSON text (None when empty)."""
    if value in (None, "", []):
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise JobError("hiring_contacts must be a list of {name, title, linkedin_url, ...}")
    if not isinstance(value, list):
        raise JobError("hiring_contacts must be a list of {name, title, linkedin_url, ...}")
    if len(value) > MAX_CONTACTS:
        raise JobError(f"too many hiring contacts (max {MAX_CONTACTS})")
    out = []
    for number, item in enumerate(value, start=1):
        if not isinstance(item, dict) or set(item) - set(CONTACT_FIELDS):
            raise JobError(f"hiring contact {number} may only have: {', '.join(CONTACT_FIELDS)}")
        texts = {k: item.get(k) or "" for k in CONTACT_FIELDS}
        if not all(isinstance(v, str) for v in texts.values()):
            raise JobError(f"hiring contact {number} must be text")
        texts = {k: v.strip() for k, v in texts.items()}
        if not texts["name"]:
            raise JobError(f"hiring contact {number} needs a name")
        for key, limit in CONTACT_FIELDS.items():
            if len(texts[key]) > limit:
                raise JobError(f"hiring contact {number}: {key} is too long (max {limit} characters)")
        # Shown as a link: only real web addresses, never javascript: etc.
        if texts["linkedin_url"] and not texts["linkedin_url"].lower().startswith("https://"):
            raise JobError(f"hiring contact {number}: linkedin_url must start with https://")
        if texts["email"]:
            if not _EMAIL.match(texts["email"]):
                raise JobError(f"hiring contact {number}: email doesn't look like an email address")
            # Published emails only (Glad, Dec 17 2026): say where it was found.
            if not texts["email_source"]:
                raise JobError(f"hiring contact {number}: say where the email is published (email_source); "
                               "never guess one from a name pattern")
        out.append({k: v for k, v in texts.items() if v})
    return json.dumps(out, ensure_ascii=False) if out else None


def contacts_of(row):
    try:
        value = json.loads((row or {}).get("hiring_contacts") or "[]")
    except ValueError:
        return []
    return [c for c in value if isinstance(c, dict)] if isinstance(value, list) else []


def answers_of(row):
    try:
        value = json.loads((row or {}).get("answers") or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def keep_sent(old, new):
    """Only Glad writes what she sent: Claude's list keeps her "sent" text
    (matched by question), and a question she answered is never dropped."""
    sent = {a["question"]: a["sent"] for a in old if a.get("sent")}
    out = [{**{k: v for k, v in a.items() if k != "sent"},
            **({"sent": sent[a["question"]]} if a["question"] in sent else {})} for a in new]
    asked = {a["question"] for a in new}
    return out + [a for a in old if a.get("sent") and a["question"] not in asked]


def clean(data, partial=False):
    """Validate input -> {column: value}. Unknown keys are refused so a typo
    never silently does nothing. partial=True (updates) skips required."""
    if not isinstance(data, dict):
        raise JobError("expected an object")
    unknown = [k for k in data if k not in FIELDS]
    if unknown:
        raise JobError(f"unknown field(s): {', '.join(sorted(unknown))}")
    out = {name: _clean_value(name, value) for name, value in data.items()}
    if not partial:
        for name in REQUIRED:
            if not out.get(name):
                raise JobError(f"{name} is required")
        out.setdefault("status", "To apply")
    else:
        for name in REQUIRED:
            if name in out and not out[name]:
                raise JobError(f"{name} can't be empty")
    if out.get("pay_min") and out.get("pay_max") and out["pay_min"] > out["pay_max"]:
        raise JobError("pay_min is more than pay_max")
    return out


def serialize(row, full=False):
    """DB row -> plain JSON-safe dict (dates as YYYY-MM-DD). Long text only
    with full=True (one role asked for by id); lists say has_<name>."""
    if row is None:
        return None
    out = {"id": row["id"]}
    for name in FIELDS:
        if name in LONG_FIELDS:
            out[f"has_{name}"] = bool(row.get(name))
            if not full:
                continue
        if name == "answers":
            value = answers_of(row)
        elif name == "hiring_contacts":
            value = contacts_of(row)
        else:
            value = row.get(name)
        out[name] = value.isoformat() if isinstance(value, date) else value
    out["tailor_requested"] = bool(row.get("tailor_requested_at"))
    out["cover_requested"] = bool(row.get("cover_requested_at"))
    applied_at = row.get("applied_at")
    out["applied_at"] = applied_at.isoformat() + "Z" if applied_at else None  # UTC
    return out


# --- reads ----------------------------------------------------------------------

_ORDER = "ORDER BY COALESCE(last_update, applied_on, DATE(created_at)) DESC, id DESC"
_FOUND_ORDER = "ORDER BY created_at DESC, id DESC"

# Sortable Applications columns (by request, Dec 15 2026): key -> (SQL
# expression, first direction when its header is clicked). Keys are only
# ever looked up here, never put into SQL themselves. Empty values sort last
# in both directions.
_STATUS_ORDER = "FIELD(status, " + ", ".join("'" + s.replace("'", "") + "'" for s in STATUSES) + ")"
SORTS = {
    "company": ("company", "asc"),
    "role": ("role", "asc"),
    "status": (_STATUS_ORDER, "asc"),
    "fit": ("fit", "desc"),
    "posted": ("posted_on", "desc"),
    "board": ("NULLIF(source, '')", "asc"),
    "applied": ("COALESCE(applied_at, applied_on)", "desc"),
}


def sort_order(sort, direction):
    """(sort, direction) made safe: an unknown sort means the default order
    (sort None); direction is 'asc' or 'desc', defaulting to the column's own."""
    if sort not in SORTS:
        return None, None
    if direction not in ("asc", "desc"):
        direction = SORTS[sort][1]
    return sort, direction


def _sort_sql(sort, direction):
    expr = SORTS[sort][0]
    return f"ORDER BY ({expr}) IS NULL, {expr} {direction.upper()}, id DESC"


def list_applications(status=None, company=None, limit=MAX_LIST, source=None, posted_days=None, today=None,
                      applied_only=False, newest_found=False, sort=None, direction=None, fit_range=None):
    """Filters: status, part of a company name, job board (source, exact),
    posted within the last posted_days days (needs today). applied_only =
    everything past To apply (the Applications page); newest_found sorts by
    when the role was added (the Job leads page). sort/direction = a SORTS
    column header (the Applications page). fit_range = (lowest, highest)
    fit score, a FIT_FILTERS value (the Job leads page)."""
    where, params = [], []
    if applied_only and not status:
        where.append("status <> %s")
        params.append(LEAD_STATUS)
    if status:
        where.append("status = %s")
        params.append(_clean_value("status", status))
    if source:
        where.append("source = %s")
        params.append(str(source).strip())
    if posted_days and today:
        where.append("posted_on >= %s")
        params.append(today - timedelta(days=int(posted_days)))
    if fit_range:
        where.append("fit BETWEEN %s AND %s")
        params.extend(fit_range)
    if company:
        where.append("company LIKE %s")
        params.append("%" + str(company).strip().replace("%", r"\%").replace("_", r"\_") + "%")
    try:
        limit = max(1, min(int(limit), MAX_LIST))
    except (TypeError, ValueError):
        limit = MAX_LIST
    sql = "SELECT * FROM job_applications"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sort, direction = sort_order(sort, direction)
    order = _sort_sql(sort, direction) if sort else (_FOUND_ORDER if newest_found else _ORDER)
    sql += f" {order} LIMIT %s"
    return query(sql, tuple(params) + (limit,))


def get_application(job_id):
    return query_one("SELECT * FROM job_applications WHERE id = %s", (job_id,))


def find_duplicate(company, role):
    """Same company + role (the table's collation ignores case). A live row
    comes before a skipped one, which only rules out that exact opening."""
    return query_one("SELECT * FROM job_applications WHERE company = %s AND role = %s "
                     "ORDER BY status = %s, id DESC LIMIT 1",
                     (company.strip(), role.strip(), SKIPPED_STATUS))


def sources():
    """The job boards in use, for the filter (most used first)."""
    rows = query("SELECT source, COUNT(*) AS n FROM job_applications WHERE source IS NOT NULL AND source <> %s "
                 "GROUP BY source ORDER BY n DESC, source", ("",))
    return [r["source"] for r in rows]


def application_for_draft(draft_id):
    """Old apply-queue links (/jobs/queue/<id>): the role that draft became."""
    row = query_one("SELECT application_id FROM job_drafts WHERE id = %s", (draft_id,))
    return row["application_id"] if row else None


def status_counts():
    rows = query("SELECT status, COUNT(*) AS n FROM job_applications GROUP BY status")
    counts = {s: 0 for s in STATUSES}
    for row in rows:
        counts[row["status"]] = row["n"]
    return counts


# --- writes ---------------------------------------------------------------------

def _insert(values):
    now = utc_now()
    columns = list(values) + ["created_at", "updated_at"]
    params = tuple(values.values()) + (now, now)
    sql = (f"INSERT INTO job_applications ({', '.join(columns)}) "
           f"VALUES ({', '.join(['%s'] * len(columns))})")
    return execute(sql, params)


def add_application(data, today, allow_duplicate=False):
    """-> {"saved": True, "id"} or {"saved": False, "duplicate": True, "existing": row}."""
    values = clean(data)
    existing = find_duplicate(values["company"], values["role"])
    if existing and not allow_duplicate:
        return {"saved": False, "duplicate": True, "existing": existing}
    if values["status"] == "Applied":
        if not values.get("applied_on"):
            values["applied_on"] = today
        if values["applied_on"] == today:  # not for roles applied to long ago (imports)
            values["applied_at"] = utc_now()
    values.setdefault("last_update", today)
    return {"saved": True, "id": _insert(values)}


def update_application(job_id, data, today, extra=None):
    """Change some fields. last_update becomes today unless given; moving
    to Applied fills applied_on with today if it was empty. extra = system
    columns set alongside (e.g. clearing the Tailor request). -> row or None."""
    row = get_application(job_id)
    if not row:
        return None
    values = clean(data, partial=True)
    if not values:
        raise JobError("nothing to change")
    if values.get("status") == "Applied" and not row.get("applied_on") and "applied_on" not in values:
        values["applied_on"] = today
    # The exact moment it became Applied (UTC), set once, and only when that
    # was today (marking an old application doesn't invent a time).
    if (values.get("status") == "Applied" and not row.get("applied_at")
            and values.get("applied_on", row.get("applied_on")) == today):
        values["applied_at"] = utc_now()
    # Back to "To apply" = not applied after all (e.g. a mistaken tap).
    if values.get("status") == "To apply":
        if "applied_on" not in values:
            values["applied_on"] = None
        values["applied_at"] = None
    # Skipped = nothing left for Claude to prepare: drop any open request.
    if values.get("status") == SKIPPED_STATUS:
        values["tailor_requested_at"] = None
        values["cover_requested_at"] = None
    values.setdefault("last_update", today)
    values.update(extra or {})
    values["updated_at"] = utc_now()
    assignments = ", ".join(f"{name} = %s" for name in values)  # names come from FIELDS + fixed system columns
    execute(f"UPDATE job_applications SET {assignments} WHERE id = %s", tuple(values.values()) + (job_id,))
    return get_application(job_id)


def update_from_claude(job_id, data, today):
    """The connector's update_application: Glad's "What I sent" answers are
    kept whatever Claude sends, and filling in the prep answers her Tailor
    request. -> row or None."""
    row = get_application(job_id)
    if not row:
        return None
    if "answers" in data:
        new = json.loads(_clean_answers(data["answers"]) or "[]")
        data = {**data, "answers": keep_sent(answers_of(row), new)}
    extra = {}
    if TAILOR_FIELDS & set(data):
        extra["tailor_requested_at"] = None
    if "cover_letter" in data:
        extra["cover_requested_at"] = None
    extra = extra or None
    return update_application(job_id, data, today, extra)


def request_cover(job_id):
    """Glad tapped Write cover letter: Claude sees cover_requested."""
    execute("UPDATE job_applications SET cover_requested_at = %s WHERE id = %s", (utc_now(), job_id))


def request_tailor(job_id):
    """Glad tapped Tailor: Claude sees tailor_requested in list_applications."""
    execute("UPDATE job_applications SET tailor_requested_at = %s WHERE id = %s", (utc_now(), job_id))


def mark_applied(job_id, today):
    """Glad applied on the company's page (after confirming): Applied, with
    the exact time."""
    return update_application(job_id, {"status": "Applied", "next_step": APPLIED_STEP}, today)


def undo_applied(job_id, today):
    """A mistaken Applied: back to To apply, applied date and time cleared.
    Only from Applied (a role that has moved on is left alone). -> bool."""
    row = get_application(job_id)
    if not row or row.get("status") != "Applied":
        return False
    next_step = row.get("next_step")
    update_application(job_id, {"status": "To apply", "next_step": None if next_step == APPLIED_STEP else next_step},
                       today)
    return True


def skip_lead(job_id, today):
    """Glad passed on a lead: it moves to Skipped on Applications. Only from
    To apply (an application she already sent is never skipped). -> bool."""
    row = get_application(job_id)
    if not row or row.get("status") != LEAD_STATUS:
        return False
    update_application(job_id, {"status": SKIPPED_STATUS}, today)
    return True


def undo_skip(job_id, today):
    """Put a skipped role back on Job leads. -> bool."""
    row = get_application(job_id)
    if not row or row.get("status") != SKIPPED_STATUS:
        return False
    update_application(job_id, {"status": LEAD_STATUS}, today)
    return True


def delete_application(job_id):
    """Admin page only; the connector never deletes."""
    execute("DELETE FROM job_applications WHERE id = %s", (job_id,))


# --- import ---------------------------------------------------------------------
# The old tracker's JSON (a list of rows) used slightly different names.
IMPORT_ALIASES = {"url": "job_url", "posted": "posted_on"}
IMPORT_IGNORED = {"id"}


def import_json(raw_bytes):
    """Add rows from the old tracker's applications.json. Skips any row whose
    company + role already exists, so importing twice is safe.
    -> {"added", "skipped", "errors": ["row 3: ..."]}"""
    if len(raw_bytes) > MAX_IMPORT_BYTES:
        raise JobError("That file is too big (max 2 MB).")
    try:
        rows = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise JobError("That file isn't valid JSON.")
    if isinstance(rows, dict) and isinstance(rows.get("rows"), list):
        rows = rows["rows"]
    if not isinstance(rows, list):
        raise JobError("Expected a JSON list of applications.")
    added = skipped = 0
    errors = []
    for number, item in enumerate(rows, start=1):
        if not isinstance(item, dict):
            errors.append(f"row {number}: not an object")
            continue
        data = {IMPORT_ALIASES.get(k, k): v for k, v in item.items() if k not in IMPORT_IGNORED}
        data = {k: v for k, v in data.items() if k in FIELDS and v not in (None, "")}
        try:
            values = clean(data)
        except JobError as err:
            errors.append(f"row {number}: {err}")
            continue
        if find_duplicate(values["company"], values["role"]):
            skipped += 1
            continue
        _insert(values)
        added += 1
    return {"added": added, "skipped": skipped, "errors": errors}


# Manual search (Job leads button, by request Dec 15 2026): at most once
# every 8 hours. The site never searches; the button records the request
# and opens a Claude chat on Glad's plan, which runs it and calls
# finish_manual_search. Times are UTC, kept in checkin_app_state.
SEARCH_COOLDOWN = timedelta(hours=8)
_ADD_RULES = (
    "Follow all my job search rules (no contract roles, 7/10 or better, follow Apply to the employer's real "
    "page and use that link). Leave out openings already in my glad.codes tracker (check list_applications first). "
    "A Skipped one rules out only that exact opening: similar roles, the same title elsewhere and other openings "
    "at that company are fine. "
    "Add each new role with add_application. Every role MUST include job_description: the posting's full "
    "text, word for word, from the employer's own page (fit_notes as one 'Label: details' per line). "
)
SEARCH_PROMPT = (
    "Manual job search, job boards only (no email): search EVERY board now, no caps, no 'top few'. Every role "
    "family, Los Angeles + US remote, posted in the last 24 hours: LinkedIn, Dice (one search per title), "
    "ZipRecruiter, Indeed, Glassdoor, Built In LA, Wellfound, Remotive, Dynamite Jobs, We Work Remotely, AI "
    "Native Builder, Greenhouse/Lever/Ashby boards of my watch-list companies, plus Christian, school and "
    "government boards (governmentjobs.com, CalCareers, USAJobs, HigherEdJobs, EDJOIN, Christian Tech Jobs). "
    + _ADD_RULES +
    "When done, call finish_manual_search with how many you added, and tell me what you found, with a "
    "coverage line (boards searched, any that couldn't be opened)."
)
SEARCH_URL = "https://claude.ai/new?q=" + quote(SEARCH_PROMPT, safe="")

# Email Search (by request, Dec 15 2026): its own button, separate from
# Manual Search. Only Gmail; no cooldown and no flag, it just opens the chat.
EMAIL_SEARCH_PROMPT = (
    "Email job search: scan my Gmail now. Open EVERY job alert and recruiter email from the last 7 days "
    "(LinkedIn digests and picks, Indeed, Glassdoor, Dice, ZipRecruiter, Monster, TalentHop, Built In, "
    "Wellfound, HigherEdJobs, governmentjobs.com, USAJobs, CalCareers, and recruiter outreach), page by page, "
    "and score every job inside each one, not just the subject lines. Also note replies to my applications "
    "and update those roles' status with update_application. "
    + _ADD_RULES +
    "When done, tell me what you found, with a coverage line (emails opened, jobs scored, any that couldn't "
    "be opened)."
)
EMAIL_SEARCH_URL = "https://claude.ai/new?q=" + quote(EMAIL_SEARCH_PROMPT, safe="")

# Backup Search (by request, Dec 17 2026: "just for desperate thing"): its own
# button. Lower-paid but real tech roles at small LA-area businesses, fit 5+,
# kept apart from the main list by "Backup role" on the first line of
# fit_notes. No cooldown and no flag, like Email Search.
BACKUP_SEARCH_PROMPT = (
    "Backup job search: find lower-paid but real tech (STEM) roles I could get hired for now, kept separate "
    "from my main search. Roles: CRM administrator or specialist (Zoho, HubSpot), IT or systems administrator "
    "or coordinator, web developer or WordPress, marketing technology or ops coordinator, automation or "
    "integration specialist, database or data coordinator, implementation or technical project coordinator. "
    "The duties must be real IT/tech work so they qualify for my OPT (not admin or sales). Focus on small and "
    "mid-size businesses in the Los Angeles area (on-site or hybrid is fine) or remote, for example "
    "construction and home-services companies, legal funding companies, law firms, clinics, real estate, "
    "insurance agencies, nonprofits and schools, but not only those. Any full-time pay is fine. Search every "
    "board, posted in the last 7 days. Still no contract or staffing-contract roles; flag 'no sponsorship' "
    "wording. Score honestly; 5/10 or better counts here. Follow Apply to the employer's real page and use "
    "that link. Leave out openings already in my glad.codes tracker (check list_applications first). Add each "
    "with add_application, fit_notes starting with the line 'Backup role' (then one 'Label: details' per "
    "line), and job_description = the posting's full text, word for word. No resumes unless I tap Tailor. "
    "When done, tell me what you found, with a coverage line (boards searched, any that couldn't be opened)."
)
BACKUP_SEARCH_URL = "https://claude.ai/new?q=" + quote(BACKUP_SEARCH_PROMPT, safe="")


def manual_search_state(now=None):
    """{requested_at, done_at, pending, can_run, next_at} (UTC, naive)."""
    now = now or utc_now()
    row = query_one("SELECT job_search_requested_at, job_search_done_at FROM checkin_app_state WHERE id = 1") or {}
    requested, done = row.get("job_search_requested_at"), row.get("job_search_done_at")
    next_at = requested + SEARCH_COOLDOWN if requested else None
    return {"requested_at": requested, "done_at": done,
            "pending": bool(requested and (not done or done < requested)),
            "can_run": not next_at or now >= next_at, "next_at": next_at}


def request_manual_search(now=None):
    """Record a manual search. Returns False (and changes nothing) while
    the 8-hour wait since the last one is still running. The UPDATE checks
    the time itself, so two quick taps can't both get through."""
    now = now or utc_now()
    changed = execute_count("UPDATE checkin_app_state SET job_search_requested_at = %s WHERE id = 1 AND "
                      "(job_search_requested_at IS NULL OR job_search_requested_at <= %s)",
                      (now, now - SEARCH_COOLDOWN))
    return bool(changed)


def finish_manual_search(now=None):
    execute("UPDATE checkin_app_state SET job_search_done_at = %s WHERE id = 1", (now or utc_now(),))
# Fit notes shown as bold labels with their details on the next line (by
# request, Dec 15 2026). Claude writes one "Label: details" per line; older
# notes start with "Fit 7/10. Pay $X. Posted ~Dec 7." sentences, which are
# split the same way. Anything without a label stays with the item above it.
_FIT_LABEL = re.compile(r"^\s*[-*•]?\s*([A-Za-z][A-Za-z0-9 /&'()-]{0,40}?)\s*:\s*(.*)$")
_LEAD_WORDS = re.compile(r"^(Fit|Pay|Salary|Posted|Location|Level|Score)\s+(\S.*)$", re.IGNORECASE)


def _label(text):
    text = text.strip()
    if text.isupper() and len(text) > 3:
        text = text.capitalize()
    return text[:1].upper() + text[1:]


def fit_sections(notes):
    """[{"label": str or None, "text": str}] for the role page."""
    items = []

    def add(label, text):
        text = text.strip()
        text = text[:1].upper() + text[1:]
        if label is None and items:
            before = items[-1]["text"]
            joiner = " " if not before or before[-1] in ".!?;:" else ". "
            items[-1]["text"] = (before + joiner + text).strip()
        elif label is not None or text:
            items.append({"label": label, "text": text})

    for line in (notes or "").splitlines():
        if not line.strip():
            continue
        m = _FIT_LABEL.match(line)
        if m and not re.search(r"https?$", m.group(1), re.IGNORECASE):
            add(_label(m.group(1)), m.group(2))
            continue
        pieces = re.split(r"(?<=\.)\s+(?=[A-Z])", line.strip())
        for piece in pieces:
            lead = _LEAD_WORDS.match(piece)
            if lead:
                add(_label(lead.group(1)), lead.group(2).rstrip("."))
            else:
                add(None, piece)
    return items


def chat_url(row, kind):
    """A pre-filled Claude chat (on Glad's plan) that does this role's
    Tailor or cover letter right away (by request, Dec 15 2026: tapping the
    button must build it now, not wait for the morning run). The button also
    sets the request flag, so a closed chat is still picked up later."""
    who = f"{row.get('company') or ''} - {row.get('role') or ''}".strip(" -")
    ref = f"glad.codes role #{row['id']} ({who})"
    if kind == "cover":
        prompt = (f"Write my cover letter now for {ref}. Read the role in full with list_applications id "
                  f"{row['id']} and my facts with get_resume_sources, follow my cover letter rules, and save it "
                  f"with update_application (cover_letter). Then show it to me here.")
    else:
        prompt = (f"Tailor my resume now for {ref}. Read the role in full with list_applications id {row['id']} "
                  f"and my facts with get_resume_sources, follow all my resume rules (2 pages max, exact posted "
                  f"title in the headline), save the .docx in my resume folder on Google Drive, and link it with "
                  f"update_application (resume). Don't write a cover letter unless the posting requires one.")
    return "https://claude.ai/new?q=" + quote(prompt, safe="")
