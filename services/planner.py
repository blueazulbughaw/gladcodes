"""2027 Planner (/gc-admin/planner): storage for the planner page.

The planner itself is one HTML file Glad uploads (it holds private details,
and this repo is public, so it never lives in the repo). This module only
touches planner_files and planner_state, and reads daily_checkins and
job_applications so nothing is kept in two places:

- the daily devotion task ("c" + MMDD in the planner) is ticked when that
  day's devotion is done the same way My dashboard counts it
  (personal.devotion_state), and those ticks are never stored here;
- the "jobs applied" count per day comes from job_applications.applied_on.

Never log planner text.
"""
import json
import re
from datetime import date

from database.db import execute, query, query_one, utc_now

FILE_NAME = "planner"
MAX_FILE_BYTES = 3 * 1024 * 1024
MAX_DOC_BYTES = 1024 * 1024
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# The planner's daily devotion task ids: "c" + month + day, e.g. c0105.
DEVOTION_TICK_RE = re.compile(r"^c\d{4}$")
TICKS_KEY = "ticks"


class PlannerError(ValueError):
    """Bad input; the message is safe to show."""


def get_file():
    """The uploaded planner as {"body", "updated_at"}, or None."""
    return query_one("SELECT body, updated_at FROM planner_files WHERE name = %s", (FILE_NAME,))


def save_file(raw: bytes) -> None:
    if not raw:
        raise PlannerError("The file is empty.")
    if len(raw) > MAX_FILE_BYTES:
        raise PlannerError("The file is too big (3 MB at most).")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise PlannerError("The file isn't readable text (UTF-8).") from None
    if "<script" not in text.lower() or "<html" not in text.lower():
        raise PlannerError("That doesn't look like the planner's .html file.")
    execute(
        "INSERT INTO planner_files (name, body, updated_at) VALUES (%s, %s, %s) "
        "ON DUPLICATE KEY UPDATE body = VALUES(body), updated_at = VALUES(updated_at)",
        (FILE_NAME, text, utc_now()),
    )


def clean_doc(key: str, data):
    """Validate one saved document. Returns the dict to store."""
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise PlannerError("bad key")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise PlannerError("data must be JSON") from None
    if not isinstance(data, dict):
        raise PlannerError("data must be a JSON object")
    if key == TICKS_KEY:
        # Devotion ticks come from the Devotions page; never store a copy.
        data = {k: v for k, v in data.items() if not DEVOTION_TICK_RE.match(str(k))}
    if len(json.dumps(data).encode("utf-8")) > MAX_DOC_BYTES:
        raise PlannerError("data is too big")
    return data


def save_doc(key: str, data) -> None:
    data = clean_doc(key, data)
    execute(
        "INSERT INTO planner_state (doc_key, data, updated_at) VALUES (%s, %s, %s) "
        "ON DUPLICATE KEY UPDATE data = VALUES(data), updated_at = VALUES(updated_at)",
        (key, json.dumps(data), utc_now()),
    )


def load_docs() -> dict:
    docs = {}
    for row in query("SELECT doc_key, data FROM planner_state"):
        try:
            value = json.loads(row["data"])
        except ValueError:
            continue
        if isinstance(value, dict):
            docs[row["doc_key"]] = value
    return docs


def devotion_days(year: int) -> list:
    """Days of `year` whose devotion is done (My dashboard's green check)."""
    from blueprints.admin.personal import devotion_state

    rows = query(
        "SELECT checkin_date, devotion_thoughts, bible_passage, devotion_markdown FROM daily_checkins "
        "WHERE checkin_date BETWEEN %s AND %s",
        (date(year, 1, 1), date(year, 12, 31)),
    )
    return sorted(r["checkin_date"].isoformat() for r in rows if devotion_state(r) == "done")


def applied_by_day(year: int) -> dict:
    """{"YYYY-MM-DD": number of roles applied that day} from the job tracker."""
    rows = query(
        "SELECT applied_on, COUNT(*) AS n FROM job_applications "
        "WHERE applied_on BETWEEN %s AND %s GROUP BY applied_on",
        (date(year, 1, 1), date(year, 12, 31)),
    )
    return {r["applied_on"].isoformat(): int(r["n"]) for r in rows}


def merged_docs(year: int) -> dict:
    """Saved documents, with the devotion ticks filled in from the Devotions page."""
    docs = load_docs()
    ticks = {k: v for k, v in docs.get(TICKS_KEY, {}).items() if not DEVOTION_TICK_RE.match(k)}
    for day in devotion_days(year):
        ticks["c" + day[5:7] + day[8:10]] = 1
    docs[TICKS_KEY] = ticks
    return docs
