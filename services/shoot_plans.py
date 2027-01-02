"""Shoot plans: "How to film it" on each GladCodes and Genri Labs post in the
Planner (by request, Jan 2027).

A plan is content (setup, clips and angles, the timed edit table, slides or
photos, Gemini prompts, posting steps), so it lives only in the database,
never in this public repo. It is keyed by the post's planned day and brand
("gladcodes" or "genri"), so uploading a new planner file keeps the plans;
a plan may name a task_id instead, for a day with two posts of one brand.
The Planner shows the section only on posts that have a plan.

Plans are loaded in the same JSON shape the video guide's month files use
(one object per post), through the connector (save_shoot_plans) or over SSH
with scripts/load_shoot_plans.py. Never log plan text.
"""
import json
import re
from datetime import date

from database.db import query, transaction, utc_now

BRANDS = ("gladcodes", "genri")
MAX_PLANS = 62          # one call / one file: a month of both brands
MAX_PLAN_BYTES = 64 * 1024
MAX_SHORT = 200
MAX_TEXT = 2000
MAX_PROMPT = 6000
MAX_ITEMS = 40
TASK_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
GEMINI_ID = re.compile(r"^[A-Za-z0-9_-]{1,20}$")

# field -> kind. Lists of rows keep only their own columns.
SHORT_FIELDS = ("type", "format", "hook", "length", "day")
TEXT_FIELDS = ("build", "face")
LIST_FIELDS = ("setup", "endings", "notes", "post")
ROW_FIELDS = {
    "clips": ("clip", "film", "angle"),
    "edit": ("section", "time", "clip", "words", "voice", "sound"),
    "photos": ("n", "shoot", "words"),
    "slides": ("n", "picture", "words"),
}


class PlanError(ValueError):
    """Bad input; the message is safe to show (it never repeats plan text)."""


def _str(value, name, limit):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        raise PlanError(f"{name} must be text")
    value = value.strip()
    if len(value) > limit:
        raise PlanError(f"{name} is too long ({limit} characters at most)")
    return value


def _list(value, name):
    if not isinstance(value, list):
        raise PlanError(f"{name} must be a list")
    if len(value) > MAX_ITEMS:
        raise PlanError(f"{name} has too many items ({MAX_ITEMS} at most)")
    return value


def _day(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        return None


def clean_plan(item) -> dict:
    """One post's plan, checked and trimmed to the known fields."""
    if not isinstance(item, dict):
        raise PlanError("each plan must be an object")
    day = _day(item.get("date"))
    if day is None:
        raise PlanError("date must be YYYY-MM-DD")
    where = f"{day.isoformat()}: "
    brand = str(item.get("brand") or "").strip().lower()
    if brand not in BRANDS:
        raise PlanError(where + 'brand must be "gladcodes" or "genri"')
    plan = {"date": day.isoformat(), "brand": brand}
    task_id = item.get("task_id")
    if task_id not in (None, ""):
        if not isinstance(task_id, str) or not TASK_RE.match(task_id):
            raise PlanError(where + "task_id must be a task id from get_planner_tasks")
        plan["task_id"] = task_id
    try:
        for f in SHORT_FIELDS:
            if item.get(f) not in (None, ""):
                plan[f] = _str(item[f], f, MAX_SHORT)
        for f in TEXT_FIELDS:
            if item.get(f) not in (None, ""):
                plan[f] = _str(item[f], f, MAX_TEXT)
        for f in LIST_FIELDS:
            if item.get(f):
                lines = [_str(x, f, MAX_TEXT) for x in _list(item[f], f)]
                if any(lines):
                    plan[f] = [x for x in lines if x]
        for f, cols in ROW_FIELDS.items():
            if not item.get(f):
                continue
            rows = []
            for row in _list(item[f], f):
                if not isinstance(row, dict):
                    raise PlanError(f"each row of {f} must be an object")
                clean = {c: _str(row[c], f + "." + c, MAX_TEXT) for c in cols if row.get(c) not in (None, "")}
                if clean:
                    rows.append(clean)
            if rows:
                plan[f] = rows
        if item.get("gemini"):
            prompts = []
            for g in _list(item["gemini"], "gemini"):
                if isinstance(g, str):
                    g = {"id": g}
                if not isinstance(g, dict):
                    raise PlanError("each gemini item must be an object or an id")
                one = {}
                if g.get("id") not in (None, ""):
                    gid = _str(g["id"], "gemini.id", 20)
                    if not GEMINI_ID.match(gid):
                        raise PlanError("gemini.id must be a short id like G01")
                    one["id"] = gid
                if g.get("title") not in (None, ""):
                    one["title"] = _str(g["title"], "gemini.title", MAX_SHORT)
                if g.get("prompt") not in (None, ""):
                    one["prompt"] = _str(g["prompt"], "gemini.prompt", MAX_PROMPT)
                if one:
                    prompts.append(one)
            if prompts:
                plan["gemini"] = prompts
    except PlanError as e:
        raise PlanError(where + str(e))
    if len(json.dumps(plan, ensure_ascii=False).encode("utf-8")) > MAX_PLAN_BYTES:
        raise PlanError(where + "the plan is too big")
    return plan


def plan_key(plan) -> str:
    return "id:" + plan["task_id"] if plan.get("task_id") else plan["date"] + "|" + plan["brand"]


def save_plans(items) -> dict:
    """Save (add or replace) up to MAX_PLANS plans. All are checked first, so
    a bad one saves nothing."""
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or not items:
        raise PlanError("send a list of plans")
    if len(items) > MAX_PLANS:
        raise PlanError(f"send at most {MAX_PLANS} plans at a time")
    plans = [clean_plan(x) for x in items]
    rows, now = [], utc_now()
    for p in plans:
        rows.append((int(p["date"][:4]), plan_key(p), p["date"], p["brand"], p.get("task_id"),
                     json.dumps(p, ensure_ascii=False, sort_keys=True), now))
    with transaction() as cursor:
        cursor.executemany(
            "INSERT INTO planner_shoot_plans (plan_year, plan_key, post_day, brand, task_id, data, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE post_day = VALUES(post_day), brand = VALUES(brand), task_id = VALUES(task_id), "
            "data = VALUES(data), updated_at = VALUES(updated_at)", rows)
    return {"saved": len(plans), "dates": sorted({p["date"] for p in plans})}


def remove_plan(day_text, brand, task_id=None) -> bool:
    day = _day(day_text)
    if day is None or brand not in BRANDS:
        raise PlanError('date must be YYYY-MM-DD and brand "gladcodes" or "genri"')
    key = plan_key({"date": day.isoformat(), "brand": brand, "task_id": task_id})
    with transaction() as cursor:
        cursor.execute("DELETE FROM planner_shoot_plans WHERE plan_year = %s AND plan_key = %s", (day.year, key))
        return cursor.rowcount > 0


def plans_for(year: int) -> dict:
    """{plan_key: plan} for the Planner page."""
    rows = query("SELECT plan_key, data FROM planner_shoot_plans WHERE plan_year = %s", (year,))
    out = {}
    for row in rows:
        try:
            out[row["plan_key"]] = json.loads(row["data"])
        except ValueError:
            continue
    return out
