"""Declarations, "Speaking life over my circumstances" (Faith → Declarations,
by request Jan 2027). Glad's own list, in her order, 3 a day: with 21 of them
Monday shows 1-3 and Sunday 19-21, so the whole list is read every week.

One "I read them" a day, kept as an ordinary planner tick ("say" + MMDD) so
Today, the planner page and the 7:00 notification all see the same one.
Private like all of /gc-admin; never log the text, never put it in the repo.
"""
from database.db import execute, query, query_one, transaction, utc_now

PER_DAY = 3
BODY_MAX = 400
REF_MAX = 120
MAX_ROWS = 200
TITLE = "Speaking life over my circumstances"
AREA = "D"
AREA_NAME = "Speaking life"
AREA_COLOR = "#E6DDF4"  # soft lilac, navy text on it


class DeclarationError(ValueError):
    """Bad input; the message is safe to show."""


def _clean(body, ref):
    body = body.strip() if isinstance(body, str) else ""
    ref = ref.strip() if isinstance(ref, str) else ""
    if not body:
        raise DeclarationError("Write the declaration first.")
    if len(body) > BODY_MAX:
        raise DeclarationError(f"That declaration is too long ({BODY_MAX} characters at most).")
    if len(ref) > REF_MAX:
        raise DeclarationError(f"That Bible reference is too long ({REF_MAX} characters at most).")
    return body, ref


def all_rows() -> list:
    return list(query("SELECT id, body, verse_ref, sort_order, created_at FROM declarations ORDER BY sort_order, id"))


def for_day(day, rows=None) -> list:
    """The day's 3, in order. toordinal() 1 is a Monday, so a list of 21
    always starts on Monday; any other length keeps going around in order."""
    rows = all_rows() if rows is None else rows
    if len(rows) <= PER_DAY:
        return list(rows)
    start = (day.toordinal() - 1) * PER_DAY % len(rows)
    return [rows[(start + i) % len(rows)] for i in range(PER_DAY)]


def tick_id(day) -> str:
    return f"say{day:%m%d}"


def planner_task(day, rows) -> dict:
    """The day's reading as a planner task (key = also shown in light weeks)."""
    return {"a": AREA, "m": 1, "t": TITLE, "f": "Today's declarations read out loud", "key": True,
            "how": [f"{r['body']} ({r['verse_ref']})" if r["verse_ref"] else r["body"] for r in for_day(day, rows)]}


def add(body, ref) -> None:
    body, ref = _clean(body, ref)
    row = query_one("SELECT COUNT(*) AS n, COALESCE(MAX(sort_order), 0) AS last FROM declarations")
    if row and row["n"] >= MAX_ROWS:
        raise DeclarationError(f"The list is full ({MAX_ROWS} at most).")
    now = utc_now()
    execute("INSERT INTO declarations (body, verse_ref, sort_order, created_at, updated_at) VALUES (%s, %s, %s, %s, %s)",
            (body, ref, (row["last"] if row else 0) + 1, now, now))


def update(row_id, body, ref) -> None:
    body, ref = _clean(body, ref)
    execute("UPDATE declarations SET body = %s, verse_ref = %s, updated_at = %s WHERE id = %s",
            (body, ref, utc_now(), row_id))


def delete(row_id) -> None:
    execute("DELETE FROM declarations WHERE id = %s", (row_id,))


def move(row_id, step) -> None:
    """Move one up (-1) or down (1); the whole order is written again."""
    ids = [r["id"] for r in all_rows()]
    if row_id not in ids:
        return
    new = ids.index(row_id) + step
    if not 0 <= new < len(ids):
        return
    others = [i for i in ids if i != row_id]
    order = others[:new] + [row_id] + others[new:]
    with transaction() as cursor:
        cursor.executemany("UPDATE declarations SET sort_order = %s WHERE id = %s",
                           [(n, i) for n, i in enumerate(order, 1)])


def clean_list(items) -> list:
    """[(body, ref)] from a setup file."""
    if not isinstance(items, list) or len(items) > MAX_ROWS or not all(isinstance(i, dict) for i in items):
        raise DeclarationError("The declarations must be a list.")
    return [_clean(i.get("text"), i.get("ref")) for i in items]


def add_missing(cleaned) -> int:
    """Add the ones not there yet (same words), after the existing ones, so
    uploading a file twice never doubles the list."""
    rows = all_rows()
    have = {r["body"] for r in rows}
    last = max([r["sort_order"] for r in rows] or [0])
    now = utc_now()
    new = [(body, ref) for body, ref in cleaned if body not in have]
    if new:
        with transaction() as cursor:
            cursor.executemany(
                "INSERT INTO declarations (body, verse_ref, sort_order, created_at, updated_at) VALUES (%s, %s, %s, %s, %s)",
                [(body, ref, last + n, now, now) for n, (body, ref) in enumerate(new, 1)])
    return len(new)
