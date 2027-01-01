"""2027 Planner (/gc-admin/planner): storage for the planner page.

The planner itself is one HTML file Glad uploads (it holds private details,
and this repo is public, so it never lives in the repo). This module only
touches planner_files and planner_state, and reads daily_checkins and
job_applications so nothing is kept in two places:

- the daily devotion task ("c" + MMDD in the planner) is ticked when that
  day's devotion is done the same way My dashboard counts it
  (personal.devotion_state), and those ticks are never stored here;
- the "jobs applied" count per day comes from job_applications.applied_on.

Tasks (Jan 2027, so the Planner is Glad's one list): the file used to work
out every day's tasks in the browser. The first time the Planner page opens
after this, planner-host.js sends the whole year here (planner_tasks, one row
per task, both sides of the planner's job switch) and the page reads them
back from then on. Today on My dashboard (day_tasks) and the connector read
the same rows. Changes never touch those rows: like the planner's own edit
box, they go in the "edits" document (e = changed or hidden, a = added), and
ticks in "ticks", all keyed by task id, so the planner page, Today and
Claude always agree. Uploading a new file clears the rows, so the next open
sends the new file's tasks (edits and ticks stay).

Never log planner text.
"""
import json
import re
import time
from datetime import date, timedelta

from database.db import execute, query, query_one, transaction, utc_now

FILE_NAME = "planner"
MAX_FILE_BYTES = 3 * 1024 * 1024
MAX_DOC_BYTES = 1024 * 1024
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# The planner's daily devotion task ids: "c" + month + day, e.g. c0105.
DEVOTION_TICK_RE = re.compile(r"^c\d{4}$")
TICKS_KEY = "ticks"
EDITS_KEY = "edits"
YEAR = 2027
# The planner's job switch: which side of it a task belongs to.
VARIANTS = {"working": "W", "search": "S"}
FIELD_RE = re.compile(r"^[A-Za-z_]{1,16}$")
MAX_TASK_BYTES = 16 * 1024
MAX_TASKS = 8000
MAX_TEXT = 500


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


# ---------- tasks ----------

def _year_day(value):
    """A YYYY-MM-DD in the planner's year, or None."""
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return None
    return day if day.year == YEAR else None


def tasks_ready() -> bool:
    return query_one("SELECT task_id FROM planner_tasks LIMIT 1") is not None


def clear_tasks() -> None:
    execute("DELETE FROM planner_tasks")


def _clean_task(task):
    """(task_id, JSON text) for one task the planner file worked out."""
    if not isinstance(task, dict):
        raise PlannerError("each task must be an object")
    task_id = task.get("id")
    if not isinstance(task_id, str) or not KEY_RE.match(task_id):
        raise PlannerError("bad task id")
    data = {k: v for k, v in task.items() if k != "id"}
    if not all(FIELD_RE.match(k) for k in data):
        raise PlannerError("bad task field")
    if not isinstance(data.get("t"), str) or not data["t"].strip():
        raise PlannerError("a task needs its words")
    text = json.dumps(data, ensure_ascii=False, sort_keys=True)
    if len(text.encode("utf-8")) > MAX_TASK_BYTES:
        raise PlannerError("a task is too big")
    return task_id, text


def import_tasks(payload) -> int:
    """Store the year the planner file worked out: {"working": {day: [task,
    ...]}, "search": {...}}, one list per day in the planner's order.
    Replaces whatever was there. Returns how many rows were stored."""
    if not isinstance(payload, dict) or set(payload) != set(VARIANTS):
        raise PlannerError("send both sides of the job switch")
    sides = {}
    for side, days in payload.items():
        if not isinstance(days, dict):
            raise PlannerError("days must be an object")
        found = {}
        for day_text, tasks in days.items():
            day = _year_day(day_text)
            if day is None or not isinstance(tasks, list):
                raise PlannerError("bad day")
            for pos, task in enumerate(tasks):
                task_id, text = _clean_task(task)
                if task_id in found:
                    raise PlannerError("a task id is there twice")
                found[task_id] = (day, pos, text)
        sides[VARIANTS[side]] = found
    rows = []
    working, search = sides["W"], sides["S"]
    for task_id, value in working.items():
        if search.get(task_id) == value:
            rows.append((task_id, "", ) + value)
        else:
            rows.append((task_id, "W") + value)
    for task_id, value in search.items():
        if working.get(task_id) != value:
            rows.append((task_id, "S") + value)
    if not rows:
        raise PlannerError("no tasks")
    if len(rows) > MAX_TASKS:
        raise PlannerError("too many tasks")
    with transaction() as cursor:
        cursor.execute("DELETE FROM planner_tasks")
        cursor.executemany(
            "INSERT INTO planner_tasks (task_id, variant, day, pos, data) VALUES (%s, %s, %s, %s, %s)", rows)
    return len(rows)


def load_tasks() -> list:
    """Every stored task for the planner page: {"id", "v", "d", "t"}."""
    out = []
    for row in query("SELECT task_id, variant, day, pos, data FROM planner_tasks ORDER BY day, pos, variant"):
        try:
            data = json.loads(row["data"])
        except ValueError:
            continue
        out.append({"id": row["task_id"], "v": row["variant"], "d": row["day"].isoformat(), "t": data})
    return out


# The planner's own rules, so Today shows the same list as the planner page.
RISE_RE = re.compile(r"^[eflijpo]\d")


def _rank(task_id):
    if RISE_RE.match(task_id):
        return 0
    if re.match(r"^[agyx]\d", task_id):
        return 1
    if re.match(r"^[rd]\d", task_id):
        return 2
    if re.match(r"^[tzn]", task_id) or re.match(r"^[bhw]\d", task_id):
        return 3
    return 4


def week_of(day: date) -> int:
    if day < date(YEAR, 1, 11):
        return 1
    return min(52, 2 + ((day - date(YEAR, 1, 1)).days - 10) // 7)


def is_working(day: date, docs: dict) -> bool:
    job = (docs.get("set") or {}).get("job") or "plan"
    return job == "working" or (job == "plan" and day >= date(YEAR, 3, 1))


def _number(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return int(number) if number else default


def day_tasks(day: date, docs=None) -> list:
    """One day's tasks as the planner page shows them (edits, added tasks,
    light weeks and the job switch applied), each with "done"."""
    if day.year != YEAR:
        return []
    docs = merged_docs(YEAR) if docs is None else docs
    edits = docs.get(EDITS_KEY) or {}
    changed = edits.get("e") if isinstance(edits.get("e"), dict) else {}
    added = edits.get("a") if isinstance(edits.get("a"), dict) else {}
    ticks = docs.get(TICKS_KEY) or {}
    iso = day.isoformat()
    moved_here = [k for k, e in changed.items() if isinstance(e, dict) and e.get("d") == iso and KEY_RE.match(k)]
    sql = "SELECT task_id, variant, day, pos, data FROM planner_tasks WHERE day = %s"
    params = [day]
    if moved_here:
        sql += " OR task_id IN (" + ", ".join(["%s"] * len(moved_here)) + ")"
        params += moved_here
    rows = query(sql + " ORDER BY day, pos", tuple(params))

    tasks = []
    for row in rows:
        side = "W" if is_working(row["day"], docs) else "S"
        if row["variant"] and row["variant"] != side:
            continue
        try:
            task = json.loads(row["data"])
        except ValueError:
            continue
        target = row["day"]
        edit = changed.get(row["task_id"])
        if isinstance(edit, dict):
            if edit.get("h"):
                continue
            task = dict(task, t=edit.get("t") or task.get("t"), m=edit.get("m") or task.get("m"), ed=1)
            target = _year_day(edit.get("d")) or target
        if target == day:
            tasks.append(dict(task, id=row["task_id"]))
    for task_id, extra in added.items():
        if isinstance(extra, dict) and extra.get("d") == iso:
            tasks.append(dict(extra, m=_number(extra.get("m"), 15), f=extra.get("f") or "Done", id=task_id, mine=1))
    tasks.sort(key=lambda t: (-1 if t.get("faith") else 0, _rank(t["id"])))
    for task in tasks:
        task["done"] = bool(ticks.get(task["id"]))
    if (docs.get("w%d" % week_of(day)) or {}).get("light"):
        tasks = [t for t in tasks if t.get("key") or t.get("mine") or t["done"]]
    return tasks


def set_tick(task_id: str, done: bool) -> None:
    """Tick or untick one task, the same tick the planner page shows."""
    if not isinstance(task_id, str) or not KEY_RE.match(task_id):
        raise PlannerError("bad task id")
    ticks = load_docs().get(TICKS_KEY, {})
    if done:
        ticks[task_id] = 1
    else:
        ticks.pop(task_id, None)
    save_doc(TICKS_KEY, ticks)


# ---------- changes from the connector (same "edits" document as the page) ----------

def _text(value, name, limit=MAX_TEXT):
    if not isinstance(value, str) or not value.strip():
        raise PlannerError(f"{name} must be some words")
    value = value.strip()
    if len(value) > limit:
        raise PlannerError(f"{name} is too long ({limit} characters at most)")
    return value


def _minutes(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 600:
        raise PlannerError("minutes must be a number from 1 to 600")
    return int(value)


def _edits():
    edits = load_docs().get(EDITS_KEY) or {}
    edits["e"] = edits.get("e") if isinstance(edits.get("e"), dict) else {}
    edits["a"] = edits.get("a") if isinstance(edits.get("a"), dict) else {}
    return edits


def add_task(day_text, text, minutes=None, finish=None, area=None) -> str:
    """Add a task of Glad's own, like the planner's "Add a task". Returns its id."""
    day = _year_day(day_text)
    if day is None:
        raise PlannerError(f"date must be a day in {YEAR}, YYYY-MM-DD")
    task = {"d": day.isoformat(), "t": _text(text, "text"), "m": _minutes(minutes) if minutes is not None else 15}
    if finish is not None:
        task["f"] = _text(finish, "finish")
    if area is not None:
        if not isinstance(area, str) or not re.match(r"^[A-Z]$", area):
            raise PlannerError("area must be one capital letter, copied from a task of the same kind")
        task["a"] = area
    edits = _edits()
    task_id = "u" + _base36(int(time.time() * 1000))
    while task_id in edits["a"]:
        task_id += "x"
    edits["a"][task_id] = task
    save_doc(EDITS_KEY, edits)
    return task_id


def _base36(n):
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"


def change_task(task_id, day_text=None, text=None, minutes=None, remove=False, restore=False) -> dict:
    """Change one task's words, minutes or day, remove it, or put a planned
    task back the way the planner had it. Returns what is saved for it."""
    if not isinstance(task_id, str) or not KEY_RE.match(task_id):
        raise PlannerError("id must be a task id from get_planner_tasks")
    edits = _edits()
    own = edits["a"].get(task_id)
    planned = query_one("SELECT task_id FROM planner_tasks WHERE task_id = %s LIMIT 1", (task_id,))
    if own is None and planned is None:
        raise PlannerError(f"No planner task with id {task_id}")
    if remove:
        if own is not None:
            del edits["a"][task_id]
        else:
            edits["e"].setdefault(task_id, {})["h"] = 1
        save_doc(EDITS_KEY, edits)
        return {"removed": True}
    if restore:
        if own is not None:
            raise PlannerError("restore is only for planned tasks; this one is Glad's own")
        edits["e"].pop(task_id, None)
        save_doc(EDITS_KEY, edits)
        return {"restored": True}
    fields = {}
    if text is not None:
        fields["t"] = _text(text, "text")
    if minutes is not None:
        fields["m"] = _minutes(minutes)
    if day_text is not None:
        day = _year_day(day_text)
        if day is None:
            raise PlannerError(f"date must be a day in {YEAR}, YYYY-MM-DD")
        fields["d"] = day.isoformat()
    if not fields:
        raise PlannerError("say what to change: text, minutes or date")
    target = own if own is not None else edits["e"].setdefault(task_id, {})
    target.update(fields)
    save_doc(EDITS_KEY, edits)
    return dict(target)


def days_between(start: date, end: date):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)
