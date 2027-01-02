"""Today's summary: one short note per day about what Glad did (by request,
Jan 2027). At night Glad tells Claude Duet about the day, often as a voice
note; Duet saves a summary here through the connector (save_day_summary):
what got done, what got in the way, and what should change tomorrow. The
Planner's "Today's summary" tab shows them, newest first, with nothing to
fill in. Duet reads them back (get_day_summaries) to suggest tomorrow's tasks
and, on the last day of each month, to firm up the next month.

Feelings are not kept here: they belong in the emotions summary. The words
are private, so they live only in the database, never in this public repo,
and are never logged.
"""
from datetime import date, timedelta

from database.db import execute, query, query_one, utc_now

PARTS = ("did", "in_the_way", "tomorrow")
MAX_TEXT = 4000
MAX_RANGE_DAYS = 31
IF_EXISTS = ("ask", "replace", "add")


class SummaryError(ValueError):
    """Bad input; the message is safe to show (it never repeats the summary)."""


def _text(value, name, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise SummaryError(f"{name} must be text")
    value = value.strip()
    if required and not value:
        raise SummaryError(f"{name} can't be empty")
    if len(value) > MAX_TEXT:
        raise SummaryError(f"{name} is too long ({MAX_TEXT} characters at most)")
    return value


def _row(r) -> dict:
    return {"date": r["summary_day"].isoformat(), "did": r["did"] or "",
            "in_the_way": r["in_the_way"] or "", "tomorrow": r["tomorrow"] or ""}


def get_day(day: date):
    r = query_one("SELECT summary_day, did, in_the_way, tomorrow FROM day_summaries WHERE summary_day = %s", (day,))
    return _row(r) if r else None


def save(day: date, did, in_the_way=None, tomorrow=None, if_exists="ask") -> dict:
    """Save one day's summary. A day that already has one asks first (like
    prayers and devotions): 'replace' swaps it, 'add' puts each new part
    below the old one."""
    if if_exists not in IF_EXISTS:
        raise SummaryError("if_exists must be ask, replace or add")
    new = {"did": _text(did, "did", required=True), "in_the_way": _text(in_the_way, "in_the_way"),
           "tomorrow": _text(tomorrow, "tomorrow")}
    old = get_day(day)
    if old and if_exists == "ask":
        return {"needs_choice": True, "existing": old}
    added = bool(old) and if_exists == "add"
    if added:
        for part in PARTS:
            if old[part] and new[part]:
                new[part] = old[part] + "\n\n" + new[part]
            elif old[part]:
                new[part] = old[part]
            if len(new[part]) > MAX_TEXT:
                raise SummaryError(f"{part} would be too long ({MAX_TEXT} characters at most); use replace")
    now = utc_now()
    execute(
        "INSERT INTO day_summaries (summary_day, did, in_the_way, tomorrow, created_at, updated_at) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE did = VALUES(did), in_the_way = VALUES(in_the_way), "
        "tomorrow = VALUES(tomorrow), updated_at = VALUES(updated_at)",
        (day, new["did"], new["in_the_way"], new["tomorrow"], now, now),
    )
    return {"needs_choice": False, "added": added, "replaced": bool(old) and not added}


def between(start: date, end: date, newest_first=False) -> list:
    """The summaries from start to end (both included)."""
    rows = query(
        "SELECT summary_day, did, in_the_way, tomorrow FROM day_summaries "
        "WHERE summary_day BETWEEN %s AND %s ORDER BY summary_day " + ("DESC" if newest_first else "ASC"),
        (start, end),
    )
    return [_row(r) for r in rows]


def for_year(year: int) -> list:
    """A planner year's summaries, newest first (the Planner tab)."""
    return between(date(year, 1, 1), date(year, 12, 31), newest_first=True)


def check_range(start: date, end: date):
    if end < start or (end - start) > timedelta(days=MAX_RANGE_DAYS - 1):
        raise SummaryError(f"end_date must be on or after date, at most {MAX_RANGE_DAYS} days")
