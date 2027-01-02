"""Goals and repeating tasks added to the planner (by request Jan 2027).

The planner file brings its own goals and dated tasks. This module adds to
them, per year, without changing the file:

- planner_goals: one goal card each (area letter, its name and tag colour,
  the card's texts). A goal whose area the file already has replaces that
  card; otherwise it's a new one.
- planner_routines: repeating tasks. kind "add" makes a new task on some
  weekdays, going around its "sets" week by week; kind "replace" gives the
  file's own tasks with a prefix + MMDD id (the "d0105" voice drills) new
  words on some weekdays, so nothing is added to those days.
- the day's declarations (services/declarations.py), as one task.

They reach the planner page, Today and the connector through extras(), and
Glad's edits and ticks apply to them like to any other task. The content is
private (the repo is public): it comes from a .json file Glad uploads on the
Planner page (save_setup). Never log it.
"""
import json
import re
from datetime import date, timedelta

from database.db import query, transaction

from . import declarations
from .planner import FIRST_YEAR, LAST_YEAR, PlannerError, default_week2

MAX_SETUP_BYTES = 256 * 1024
MAX_WORDS = 1000
AREA_RE = re.compile(r"^[A-Z]$")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
NAME_RE = re.compile(r"^[a-z][a-z_]{1,19}$")
PREFIX_RE = re.compile(r"^[a-z]{1,8}$")
MONTH_DAY_RE = re.compile(r"^\d{2}-\d{2}$")
GOAL_TEXTS = ("title", "what", "success", "time", "control", "not_control", "rule")


# ---------- checking a setup file ----------

def _words(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_WORDS:
        raise PlannerError(f"{name} must be some words ({MAX_WORDS} characters at most).")
    return value.strip()


def _match(pattern, value, name):
    if not isinstance(value, str) or not pattern.match(value):
        raise PlannerError(f"{name} isn't right in that file.")
    return value


def _count(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PlannerError(f"{name} must be a number from {low} to {high}.")
    return value


def _month_day(value, name):
    _match(MONTH_DAY_RE, value, name)
    try:
        date(FIRST_YEAR, int(value[:2]), int(value[3:]))
    except ValueError:
        raise PlannerError(f"{name} isn't a day of the year.") from None
    return value


def _part(raw, name):
    """An optional nested object as a dict ({} makes the checks refuse it)."""
    return raw[name] if isinstance(raw[name], dict) else {}


def _clean_goal(raw):
    if not isinstance(raw, dict):
        raise PlannerError("Each goal must be an object.")
    goal = {name: _words(raw.get(name), f"A goal's {name}") for name in GOAL_TEXTS}
    goal["area"] = _match(AREA_RE, raw.get("area"), "A goal's area")
    goal["area_name"] = _words(raw.get("area_name"), "A goal's area name")
    goal["short"] = _words(raw.get("short"), "A goal's short name")
    if raw.get("color") is not None:
        goal["color"] = _match(COLOR_RE, raw["color"], "A goal's color")
    if raw.get("hours") is not None:
        goal["hours"] = _count(raw["hours"], "A goal's hours", 1, 60)
    if raw.get("progress") is not None:
        progress = _part(raw, "progress")
        goal["progress"] = {"prefix": _match(PREFIX_RE, progress.get("prefix"), "A goal's progress"),
                            "total": _count(progress.get("total"), "A goal's total", 1, 400),
                            "unit": _words(progress.get("unit"), "A goal's unit")}
    if raw.get("weekly_number") is not None:
        number = _part(raw, "weekly_number")
        goal["weekly_number"] = {"key": _match(NAME_RE, number.get("key"), "The weekly number"),
                                 "label": _words(number.get("label"), "The weekly number's label")}
    return _match(NAME_RE, raw.get("key"), "A goal's key"), goal


def _clean_replace(raw, routine):
    words = {**routine, "text": _words(raw.get("text"), "A routine's text"),
             "finish": _words(raw.get("finish"), "A routine's finish")}
    if raw.get("first_of_month") is not None:
        first = _part(raw, "first_of_month")
        words["first_of_month"] = {"text": _words(first.get("text"), "The monthly text"),
                                   "finish": _words(first.get("finish"), "The monthly finish")}
    return words


def _clean_steps(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise PlannerError("A set's steps must be a list.")
    return [_words(step, "A step") for step in value]


def _clean_add(raw, routine):
    sets, finish = raw.get("sets"), raw.get("finish")
    if not isinstance(sets, dict) or set(sets) != {str(d) for d in routine["weekdays"]}:
        raise PlannerError("A routine needs its sets, one list per weekday.")
    if not isinstance(finish, list) or not finish or not all(isinstance(f, dict) for f in finish):
        raise PlannerError("A routine must say what done looks like.")
    clean = {}
    for weekday, options in sets.items():
        if not isinstance(options, list) or not options or not all(isinstance(o, dict) for o in options):
            raise PlannerError("A routine's sets must be lists.")
        clean[weekday] = [{"text": _words(o.get("text"), "A set's text"), "steps": _clean_steps(o.get("steps"))}
                          for o in options]
    return {**routine, "area": _match(AREA_RE, raw.get("area"), "A routine's area"),
            "minutes": _count(raw.get("minutes"), "A routine's minutes", 1, 600), "sets": clean,
            "finish": [{"from": _month_day(f.get("from"), "A finish date"), "text": _words(f.get("text"), "A finish")}
                       for f in finish]}


def _clean_routine(raw):
    if not isinstance(raw, dict) or raw.get("kind") not in ("add", "replace"):
        raise PlannerError("Each routine must say add or replace.")
    days = raw.get("weekdays")
    if not isinstance(days, list) or not days:
        raise PlannerError("A routine needs its weekdays.")
    routine = {"kind": raw["kind"], "prefix": _match(PREFIX_RE, raw.get("prefix"), "A routine's prefix"),
               "weekdays": sorted({_count(d, "A weekday", 1, 7) for d in days}),
               "start": _month_day(raw.get("start") or "01-01", "A routine's start")}
    key = _match(NAME_RE, raw.get("key"), "A routine's key")
    return key, (_clean_add if raw["kind"] == "add" else _clean_replace)(raw, routine)


def _clean_setup(raw: bytes):
    if not raw or len(raw) > MAX_SETUP_BYTES:
        raise PlannerError("That file is empty or too big.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except ValueError:
        raise PlannerError("That isn't a .json file I can read.") from None
    if not isinstance(data, dict) or not all(isinstance(data.get(k) or [], list) for k in ("goals", "routines")):
        raise PlannerError("That doesn't look like a planner goals file.")
    try:
        spoken = declarations.clean_list(data.get("declarations") or [])
    except declarations.DeclarationError as e:
        raise PlannerError(str(e)) from None
    goal_list = [_clean_goal(g) for g in data.get("goals") or []]
    routines = [_clean_routine(r) for r in data.get("routines") or []]
    if not goal_list and not routines and not spoken:
        raise PlannerError("There's nothing to add in that file.")
    return _count(data.get("year"), "The year", FIRST_YEAR, LAST_YEAR), goal_list, routines, spoken


def save_setup(raw: bytes) -> dict:
    """Store an uploaded setup file: {"year", "goals", "routines",
    "declarations"}. Goals and routines with the same key are updated, new
    declarations are added. Everything is checked before anything is saved."""
    year, goal_list, routines, spoken = _clean_setup(raw)
    with transaction() as cursor:
        for n, (key, goal) in enumerate(goal_list, 1):
            cursor.execute(
                "INSERT INTO planner_goals (plan_year, goal_key, data, sort_order) VALUES (%s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE data = VALUES(data), sort_order = VALUES(sort_order)",
                (year, key, json.dumps(goal, ensure_ascii=False), n))
        for key, routine in routines:
            cursor.execute(
                "INSERT INTO planner_routines (plan_year, routine_key, data) VALUES (%s, %s, %s) "
                "ON DUPLICATE KEY UPDATE data = VALUES(data)",
                (year, key, json.dumps(routine, ensure_ascii=False)))
    return {"year": year, "goals": len(goal_list), "declarations": declarations.add_missing(spoken)}


def copy_year(old: int, new: int) -> None:
    """Start a new year with the old one's goals and repeating tasks
    (declarations carry over by themselves). What the new year already has stays."""
    with transaction() as cursor:
        cursor.execute("INSERT IGNORE INTO planner_years (plan_year, week2_start, job_start) VALUES (%s, %s, NULL)",
                       (new, default_week2(new)))
        cursor.execute("INSERT IGNORE INTO planner_goals (plan_year, goal_key, data, sort_order) "
                       "SELECT %s, goal_key, data, sort_order FROM planner_goals WHERE plan_year = %s", (new, old))
        cursor.execute("INSERT IGNORE INTO planner_routines (plan_year, routine_key, data) "
                       "SELECT %s, routine_key, data FROM planner_routines WHERE plan_year = %s", (new, old))


# ---------- reading ----------

def _load(rows):
    out = []
    for row in rows:
        try:
            out.append(json.loads(row["data"]))
        except ValueError:
            continue
    return out


def goals(year: int) -> list:
    return _load(query("SELECT data FROM planner_goals WHERE plan_year = %s ORDER BY sort_order, goal_key", (year,)))


def areas(goal_list) -> dict:
    """{letter: {"name", "color"}} for the tags the planner file doesn't have."""
    spoken = {declarations.AREA: {"name": declarations.AREA_NAME, "color": declarations.AREA_COLOR}}
    return {**spoken, **{g["area"]: {"name": g["area_name"], "color": g.get("color")} for g in goal_list}}


def _first_day(year, routine):
    return date(year, int(routine["start"][:2]), int(routine["start"][3:]))


def _monday(day):
    return day - timedelta(days=day.weekday())


def _added(year, routine):
    """The tasks of an "add" routine: each weekday goes around its own sets, one per week."""
    day = start = _first_day(year, routine)
    while day.year == year:
        if day.isoweekday() in routine["weekdays"]:
            options = routine["sets"][str(day.isoweekday())]
            chosen = options[(_monday(day) - _monday(start)).days // 7 % len(options)]
            finish = [f["text"] for f in routine["finish"] if f["from"] <= f"{day:%m-%d}"] or [routine["finish"][0]["text"]]
            task = {"a": routine["area"], "m": routine["minutes"], "t": chosen["text"], "f": finish[-1]}
            if chosen["steps"]:
                task["how"] = chosen["steps"]
            yield {"id": f"{routine['prefix']}{day:%m%d}", "d": day.isoformat(), "t": task}
        day += timedelta(days=1)


def _replaced(year, routine):
    """{task id: new words} for a "replace" routine, only for tasks that exist."""
    rows = query("SELECT DISTINCT task_id, day FROM planner_tasks WHERE plan_year = %s AND task_id LIKE %s ORDER BY day",
                 (year, routine["prefix"] + "%"))
    start, months, out = _first_day(year, routine), set(), {}
    for row in rows:
        day = row["day"]
        if (row["task_id"] != f"{routine['prefix']}{day:%m%d}" or day < start
                or day.isoweekday() not in routine["weekdays"]):
            continue
        words = routine["first_of_month"] if routine.get("first_of_month") and day.month not in months else routine
        months.add(day.month)
        out[row["task_id"]] = {"t": words["text"], "f": words["finish"]}
    return out


def _spoken(year):
    """The declarations, one task a day from the day the list was started."""
    rows = declarations.all_rows()
    if not rows:
        return
    day = max(date(year, 1, 1), min(r["created_at"] for r in rows).date())
    while day.year == year:
        yield {"id": declarations.tick_id(day), "d": day.isoformat(), "t": declarations.planner_task(day, rows)}
        day += timedelta(days=1)


def extras(year: int) -> dict:
    """{"add": [{"id", "d", "t"}], "over": {id: {"t", "f"}}} for the year."""
    add, over = list(_spoken(year)), {}
    for routine in _load(query("SELECT data FROM planner_routines WHERE plan_year = %s ORDER BY routine_key", (year,))):
        if routine["kind"] == "add":
            add.extend(_added(year, routine))
        else:
            over.update(_replaced(year, routine))
    return {"add": add, "over": over}
