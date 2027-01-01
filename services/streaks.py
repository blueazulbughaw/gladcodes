"""Yearly streaks for My dashboard (by request Jan 2027): instead of a run of
days in a row that breaks, each count is how many days this calendar year
Glad showed up, and it starts fresh every January 1. Missing a day never
sets it back.

Four categories, each with its own count, plus the total (a day counts once
if anything at all was logged):
- faith: a prayer written, a devotion, or a prayer card prayed
- wellbeing: body, nutrition, emotions, or a medicine dose ticked
- growth: learnings (reading, learning or a win) or the day's trivia
- jobs: a job application marked applied that day
Only dates are read here; no text leaves this module.
"""
from datetime import date

from database.db import query

CATEGORIES = (
    ("faith", "🙏", "Faith"),
    ("wellbeing", "🌿", "Wellbeing"),
    ("growth", "🌱", "Growth"),
    ("jobs", "💼", "Jobs"),
)


def _filled(row, *keys):
    for key in keys:
        value = row.get(key)
        if isinstance(value, str):
            if value.strip():
                return True
        elif value:
            return True
    return False


def _dates(sql, start, end):
    return {r["d"] for r in query(sql, (start, end)) if r["d"]}


def year_streaks(today: date) -> dict:
    """{"year", "total", "faith", "wellbeing", "growth", "jobs"}: days this year so far."""
    start, end = date(today.year, 1, 1), today
    days = {key: set() for key, _, _ in CATEGORIES}
    any_day = set()
    for row in query("SELECT * FROM daily_checkins WHERE checkin_date BETWEEN %s AND %s", (start, end)):
        d = row["checkin_date"]
        any_day.add(d)
        if _filled(row, "morning_prayer", "night_prayer", "morning_prayer_note", "night_prayer_note",
                   "devotion_thoughts", "bible_passage"):
            days["faith"].add(d)
        if _filled(row, "mood", "energy", "grateful", "mood_reason", "food_breakfast", "food_lunch",
                   "food_dinner", "food_snacks", "water_glasses", "exercised", "period_day"):
            days["wellbeing"].add(d)
        if _filled(row, "reading", "learnings", "win"):
            days["growth"].add(d)
    days["faith"] |= _dates("SELECT DISTINCT pray_date AS d FROM prayer_card_prays WHERE pray_date BETWEEN %s AND %s",
                            start, end)
    days["wellbeing"] |= _dates("SELECT DISTINCT dose_date AS d FROM medication_doses WHERE dose_date BETWEEN %s AND %s",
                                start, end)
    days["growth"] |= _dates("SELECT trivia_date AS d FROM daily_trivia WHERE trivia_date BETWEEN %s AND %s "
                             "AND cards IS NOT NULL AND cards <> '' AND cards <> '[]'", start, end)
    days["jobs"] |= _dates("SELECT DISTINCT applied_on AS d FROM job_applications WHERE applied_on BETWEEN %s AND %s",
                           start, end)
    for found in days.values():
        any_day |= found
    out = {key: len(found) for key, found in days.items()}
    out["total"] = len(any_day)
    out["year"] = today.year
    return out
