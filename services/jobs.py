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
from datetime import date

from database.db import execute, query, query_one, utc_now

STATUSES = ("To apply", "Applied", "Interviewing", "Offer", "Rejected", "Withdrawn")
# CSS modifier per status (admin.css .job-status--<key>)
STATUS_KEYS = {s: s.lower().replace(" ", "-") for s in STATUSES}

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
}
REQUIRED = ("company", "role")
MAX_IMPORT_BYTES = 2_000_000
MAX_LIST = 500


class JobError(ValueError):
    """Bad input; the message is safe to show Glad or Claude."""


def _clean_value(name, value):
    kind, limit = FIELDS[name]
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


def serialize(row):
    """DB row -> plain JSON-safe dict (dates as YYYY-MM-DD)."""
    if row is None:
        return None
    out = {"id": row["id"]}
    for name in FIELDS:
        if name == "job_description":
            continue
        value = row.get(name)
        out[name] = value.isoformat() if isinstance(value, date) else value
    out["has_job_description"] = bool(row.get("job_description"))
    applied_at = row.get("applied_at")
    out["applied_at"] = applied_at.isoformat() + "Z" if applied_at else None  # UTC
    return out


# --- reads ----------------------------------------------------------------------

_ORDER = "ORDER BY COALESCE(last_update, applied_on, DATE(created_at)) DESC, id DESC"


def list_applications(status=None, company=None, limit=MAX_LIST):
    where, params = [], []
    if status:
        where.append("status = %s")
        params.append(_clean_value("status", status))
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
    sql += f" {_ORDER} LIMIT %s"
    return query(sql, tuple(params) + (limit,))


def get_application(job_id):
    return query_one("SELECT * FROM job_applications WHERE id = %s", (job_id,))


def find_duplicate(company, role):
    """Same company + role (the table's collation ignores case)."""
    return query_one("SELECT * FROM job_applications WHERE company = %s AND role = %s LIMIT 1",
                     (company.strip(), role.strip()))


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


def update_application(job_id, data, today):
    """Change some fields. last_update becomes today unless given; moving
    to Applied fills applied_on with today if it was empty. -> row or None."""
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
    values.setdefault("last_update", today)
    values["updated_at"] = utc_now()
    assignments = ", ".join(f"{name} = %s" for name in values)  # names come from FIELDS only
    execute(f"UPDATE job_applications SET {assignments} WHERE id = %s", tuple(values.values()) + (job_id,))
    return get_application(job_id)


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
