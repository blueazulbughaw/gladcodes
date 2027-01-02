"""The yearly Planner (/gc-admin/planner): storage for the planner page.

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

Years (by request Jan 2027, so 2028 reuses this build): the file, tasks, ticks
and edits are kept per year (plan_year), because task ids only hold the month
and day. Each year's key dates are in planner_years (year_info). Goals and
repeating tasks added on top are services/planner_goals.py.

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
FIRST_YEAR = 2027
LAST_YEAR = 2100
# The planner's job switch: which side of it a task belongs to.
VARIANTS = {"working": "W", "search": "S"}
FIELD_RE = re.compile(r"^[A-Za-z_]{1,16}$")
MAX_TASK_BYTES = 16 * 1024
MAX_TASKS = 8000
MAX_TEXT = 500


class PlannerError(ValueError):
    """Bad input; the message is safe to show."""


def clean_year(value, default: int) -> int:
    """A planner year from a link or form, else the default."""
    try:
        year = int(value)
    except (TypeError, ValueError):
        return default
    return year if FIRST_YEAR <= year <= LAST_YEAR else default


def default_week2(year: int) -> date:
    """Week 2 starts on the first Monday from January 8 (week 1 is every day before it)."""
    day = date(year, 1, 8)
    return day + timedelta(days=-day.weekday() % 7)


def year_info(year: int) -> dict:
    """{"week2_start", "job_start"} for a year."""
    rows = query("SELECT week2_start, job_start FROM planner_years WHERE plan_year = %s", (year,))
    return rows[0] if rows else {"week2_start": default_week2(year), "job_start": None}


def get_file(year: int):
    """The year's uploaded planner as {"body", "updated_at"}, or None."""
    return query_one("SELECT body, updated_at FROM planner_files WHERE plan_year = %s AND name = %s", (year, FILE_NAME))


def save_file(raw: bytes, year: int) -> None:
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
        "INSERT INTO planner_files (plan_year, name, body, updated_at) VALUES (%s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE body = VALUES(body), updated_at = VALUES(updated_at)",
        (year, FILE_NAME, text, utc_now()),
    )


# ---------- the planner's words (Jan 2027) ----------
# The Planner is part of the site now (static/js/planner.js). A year's words
# (weekly themes, goals, tools, tickets, ideas, Private...) are moved out of
# that year's uploaded file once by planner-import.js and kept here, in
# planner_files under this name, never in the repo. The file stays in its own
# row, untouched, as the way back (?classic=1).
CONTENT_NAME = "content"
CONTENT_LISTS = ("milestones", "months", "accts", "main", "jobn", "strip", "goals", "hours")
CONTENT_MAPS = ("areas", "days", "tools", "priv", "weeks", "events", "pages")


def clean_content(data) -> str:
    """Validate a year's planner words; returns the JSON text to store."""
    if isinstance(data, (bytes, bytearray)):
        try:
            data = data.decode("utf-8")
        except UnicodeDecodeError:
            raise PlannerError("not UTF-8") from None
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise PlannerError("not JSON") from None
    if not isinstance(data, dict):
        raise PlannerError("content must be an object")
    for key in CONTENT_LISTS:
        if not isinstance(data.get(key, []), list):
            raise PlannerError("bad " + key)
    for key in CONTENT_MAPS:
        if not isinstance(data.get(key, {}), dict):
            raise PlannerError("bad " + key)
    for name, html in data.get("pages", {}).items():
        if not isinstance(html, str) or not KEY_RE.match(str(name)):
            raise PlannerError("bad page")
    for key in ("title", "lead"):
        if not isinstance(data.get(key, ""), str):
            raise PlannerError("bad " + key)
    if not data.get("weeks") or not data.get("areas"):
        raise PlannerError("the planner's words are missing")
    text = json.dumps(data, ensure_ascii=False)
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise PlannerError("content is too big")
    return text


def save_content(data, year: int) -> None:
    execute(
        "INSERT INTO planner_files (plan_year, name, body, updated_at) VALUES (%s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE body = VALUES(body), updated_at = VALUES(updated_at)",
        (year, CONTENT_NAME, clean_content(data), utc_now()),
    )


def clear_content(year: int) -> None:
    execute("DELETE FROM planner_files WHERE plan_year = %s AND name = %s", (year, CONTENT_NAME))


def get_content(year: int):
    """A year's planner words as a dict, or None before they were moved."""
    row = query_one("SELECT body FROM planner_files WHERE plan_year = %s AND name = %s", (year, CONTENT_NAME))
    if not row:
        return None
    try:
        value = json.loads(row["body"])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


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


def save_doc(key: str, data, year: int) -> None:
    data = clean_doc(key, data)
    execute(
        "INSERT INTO planner_state (plan_year, doc_key, data, updated_at) VALUES (%s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE data = VALUES(data), updated_at = VALUES(updated_at)",
        (year, key, json.dumps(data), utc_now()),
    )


def load_docs(year: int) -> dict:
    docs = {}
    for row in query("SELECT doc_key, data FROM planner_state WHERE plan_year = %s", (year,)):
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
    docs = load_docs(year)
    ticks = {k: v for k, v in docs.get(TICKS_KEY, {}).items() if not DEVOTION_TICK_RE.match(k)}
    for day in devotion_days(year):
        ticks["c" + day[5:7] + day[8:10]] = 1
    docs[TICKS_KEY] = ticks
    return docs


# ---------- tasks ----------

def _year_day(value, year: int):
    """A YYYY-MM-DD in that year, or None."""
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return None
    return day if day.year == year else None


def plan_day(value):
    """A YYYY-MM-DD in any planner year, or None."""
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return None
    return day if FIRST_YEAR <= day.year <= LAST_YEAR else None


def tasks_ready(year: int) -> bool:
    return query_one("SELECT task_id FROM planner_tasks WHERE plan_year = %s LIMIT 1", (year,)) is not None


def clear_tasks(year: int) -> None:
    execute("DELETE FROM planner_tasks WHERE plan_year = %s", (year,))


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


def import_tasks(payload, year: int) -> int:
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
            day = _year_day(day_text, year)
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
        cursor.execute("DELETE FROM planner_tasks WHERE plan_year = %s", (year,))
        cursor.executemany(
            "INSERT INTO planner_tasks (plan_year, task_id, variant, day, pos, data) VALUES (%s, %s, %s, %s, %s, %s)",
            [(year,) + row for row in rows])
    return len(rows)


def load_tasks(year: int) -> list:
    """Every stored task for the planner page: {"id", "v", "d", "t"}."""
    out = []
    for row in query("SELECT task_id, variant, day, pos, data FROM planner_tasks WHERE plan_year = %s "
                     "ORDER BY day, pos, variant", (year,)):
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


def week_of(day: date, week2_start: date) -> int:
    if day < week2_start:
        return 1
    return min(52, 2 + (day - week2_start).days // 7)


def is_working(day: date, docs: dict, job_start) -> bool:
    job = (docs.get("set") or {}).get("job") or "plan"
    return job == "working" or (job == "plan" and job_start is not None and day >= job_start)


def _number(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return int(number) if number else default


def _stored_rows(day, moved_here):
    sql = "SELECT task_id, variant, day, pos, data FROM planner_tasks WHERE plan_year = %s AND (day = %s"
    params = [day.year, day]
    if moved_here:
        sql += " OR task_id IN (" + ", ".join(["%s"] * len(moved_here)) + ")"
        params += moved_here
    for row in query(sql + ") ORDER BY day, pos", tuple(params)):
        try:
            yield row["task_id"], row["variant"], row["day"], json.loads(row["data"])
        except ValueError:
            continue


def _planned(day, docs, extra, job_start, moved_here) -> list:
    """[(id, its own day, task)]: the planner's tasks for the right side of
    the job switch (with replaced words) and the repeating ones."""
    found = []
    for task_id, variant, its_day, task in _stored_rows(day, moved_here):
        side = "W" if is_working(its_day, docs, job_start) else "S"
        if not variant or variant == side:
            found.append((task_id, its_day, {**task, **extra["over"].get(task_id, {})}))
    return found + [(x["id"], date.fromisoformat(x["d"]), x["t"]) for x in extra["add"]
                    if x["d"] == day.isoformat() or x["id"] in moved_here]


def day_tasks(day: date, docs=None, extra=None, info=None) -> list:
    """One day's tasks as the planner page shows them (edits, added tasks,
    repeating tasks, light weeks and the job switch applied), each with
    "done". Pass docs, extra and info when asking for several days."""
    from services import planner_goals

    docs = merged_docs(day.year) if docs is None else docs
    extra = planner_goals.extras(day.year) if extra is None else extra
    info = year_info(day.year) if info is None else info
    edits = docs.get(EDITS_KEY) or {}
    changed = edits.get("e") if isinstance(edits.get("e"), dict) else {}
    added = edits.get("a") if isinstance(edits.get("a"), dict) else {}
    ticks = docs.get(TICKS_KEY) or {}
    iso = day.isoformat()
    moved_here = [k for k, e in changed.items() if isinstance(e, dict) and e.get("d") == iso and KEY_RE.match(k)]

    tasks = []
    for task_id, target, task in _planned(day, docs, extra, info["job_start"], moved_here):
        edit = changed.get(task_id)
        if isinstance(edit, dict):
            if edit.get("h"):
                continue
            task = dict(task, t=edit.get("t") or task.get("t"), m=edit.get("m") or task.get("m"), ed=1)
            target = _year_day(edit.get("d"), day.year) or target
        if target == day:
            tasks.append(dict(task, id=task_id))
    for task_id, own in added.items():
        if isinstance(own, dict) and own.get("d") == iso:
            tasks.append(dict(own, m=_number(own.get("m"), 15), f=own.get("f") or "Done", id=task_id, mine=1))
    tasks.sort(key=lambda t: (-1 if t.get("faith") else 0, _rank(t["id"])))
    tasks = [dict(t, done=bool(ticks.get(t["id"]))) for t in tasks]
    if (docs.get("w%d" % week_of(day, info["week2_start"])) or {}).get("light"):
        tasks = [t for t in tasks if t.get("key") or t.get("mine") or t["done"]]
    return tasks


def is_ticked(task_id: str, year: int) -> bool:
    return bool((load_docs(year).get(TICKS_KEY) or {}).get(task_id))


def set_tick(task_id: str, done: bool, year: int) -> None:
    """Tick or untick one task, the same tick the planner page shows."""
    if not isinstance(task_id, str) or not KEY_RE.match(task_id):
        raise PlannerError("bad task id")
    ticks = load_docs(year).get(TICKS_KEY, {})
    if done:
        ticks[task_id] = 1
    else:
        ticks.pop(task_id, None)
    save_doc(TICKS_KEY, ticks, year)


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


def _edits(year):
    edits = load_docs(year).get(EDITS_KEY) or {}
    edits["e"] = edits.get("e") if isinstance(edits.get("e"), dict) else {}
    edits["a"] = edits.get("a") if isinstance(edits.get("a"), dict) else {}
    return edits


def add_task(day_text, text, minutes=None, finish=None, area=None) -> str:
    """Add a task of Glad's own, like the planner's "Add a task". Returns its id."""
    day = plan_day(day_text)
    if day is None:
        raise PlannerError(f"date must be a day from {FIRST_YEAR} on, YYYY-MM-DD")
    task = {"d": day.isoformat(), "t": _text(text, "text"), "m": _minutes(minutes) if minutes is not None else 15}
    if finish is not None:
        task["f"] = _text(finish, "finish")
    if area is not None:
        if not isinstance(area, str) or not re.match(r"^[A-Z]$", area):
            raise PlannerError("area must be one capital letter, copied from a task of the same kind")
        task["a"] = area
    edits = _edits(day.year)
    task_id = "u" + _base36(int(time.time() * 1000))
    while task_id in edits["a"]:
        task_id += "x"
    edits["a"][task_id] = task
    save_doc(EDITS_KEY, edits, day.year)
    return task_id


def _base36(n):
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"


def _is_planned(task_id, year) -> bool:
    """One of the planner's own tasks, or one of the repeating ones."""
    from services import planner_goals

    if query_one("SELECT task_id FROM planner_tasks WHERE plan_year = %s AND task_id = %s LIMIT 1", (year, task_id)):
        return True
    return any(x["id"] == task_id for x in planner_goals.extras(year)["add"])


def change_task(task_id, year: int, day_text=None, text=None, minutes=None, remove=False, restore=False) -> dict:
    """Change one task's words, minutes or day, remove it, or put a planned
    task back the way the planner had it. Returns what is saved for it."""
    if not isinstance(task_id, str) or not KEY_RE.match(task_id):
        raise PlannerError("id must be a task id from get_planner_tasks")
    edits = _edits(year)
    own = edits["a"].get(task_id)
    if own is None and not _is_planned(task_id, year):
        raise PlannerError(f"No planner task with id {task_id}")
    if remove:
        if own is not None:
            del edits["a"][task_id]
        else:
            edits["e"].setdefault(task_id, {})["h"] = 1
        save_doc(EDITS_KEY, edits, year)
        return {"removed": True}
    if restore:
        if own is not None:
            raise PlannerError("restore is only for planned tasks; this one is Glad's own")
        edits["e"].pop(task_id, None)
        save_doc(EDITS_KEY, edits, year)
        return {"restored": True}
    fields = {}
    if text is not None:
        fields["t"] = _text(text, "text")
    if minutes is not None:
        fields["m"] = _minutes(minutes)
    if day_text is not None:
        day = _year_day(day_text, year)
        if day is None:
            raise PlannerError(f"date must be a day in {year}, YYYY-MM-DD")
        fields["d"] = day.isoformat()
    if not fields:
        raise PlannerError("say what to change: text, minutes or date")
    target = own if own is not None else edits["e"].setdefault(task_id, {})
    target.update(fields)
    save_doc(EDITS_KEY, edits, year)
    return dict(target)


POST_PREFIX = "GladCodes: "
MAX_CAPTION = 4000
POST_STEPS = ("Fill in anything between [ ] and change every line that isn't true for you.",
              "Reply to the comments you get. None yet? Leave 5 kind ones on other people's posts.")


def save_post(task_id, year: int, text, hook, show, caption=None, tags=None, pin=None) -> dict:
    """Rewrite one planned GladCodes post (words, first line, what to film,
    caption, hashtags, pinned comment) in planner_tasks itself, so the Planner
    shows it as planned, not as an edit. Only tasks that are GladCodes posts.
    Glad's ticks and own edits are left as they are."""
    if not isinstance(task_id, str) or not KEY_RE.match(task_id):
        raise PlannerError("id must be a task id from get_planner_tasks")
    text = _text(text, "text")
    if not text.startswith(POST_PREFIX):
        text = POST_PREFIX + text
    hook, show = _text(hook, "hook"), _text(show, "show")
    caption = "" if caption is None else _text(caption, "caption", MAX_CAPTION)
    tags = None if tags is None else _text(tags, "tags")
    pin = None if pin is None else _text(pin, "pin")
    rows = query("SELECT variant, data FROM planner_tasks WHERE plan_year = %s AND task_id = %s", (year, task_id))
    if not rows:
        raise PlannerError(f"No planner task with id {task_id}")
    changed = []
    for row in rows:
        data = json.loads(row["data"])
        if data.get("a") != "N" or not str(data.get("t", "")).startswith(POST_PREFIX):
            raise PlannerError("only GladCodes posts can be changed this way")
        cap = {"topic": text[len(POST_PREFIX):], "hook": hook, "show": show, "cap": caption}
        if pin:
            cap["pin"] = pin
        data.update(t=text, cap=cap)
        if tags is not None:
            data["tags"] = tags
        where = data.get("where") or "GladCodes"
        data["how"] = ["Make it: " + show, 'Put this on the first slide or first second: "' + hook + '"',
                       POST_STEPS[0], "Tap Copy, paste, and post it here: " + where + "."] + \
                      (["Pin this as your first comment: " + pin] if pin else []) + [POST_STEPS[1]]
        stored = json.dumps(data, ensure_ascii=False, sort_keys=True)
        if len(stored.encode("utf-8")) > MAX_TASK_BYTES:
            raise PlannerError("the post is too big")
        changed.append((stored, year, task_id, row["variant"]))
    with transaction() as cursor:
        cursor.executemany("UPDATE planner_tasks SET data = %s WHERE plan_year = %s AND task_id = %s AND variant = %s",
                           changed)
    return {"text": text}


def days_between(start: date, end: date):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)
