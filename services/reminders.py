"""Notification schedule, driven by GET /gc-admin/reminders/tick.

A cron job (installed by .cpanel.yml on deploy) pings that URL every 15
minutes. It runs inside the Passenger app on purpose: env vars set in the
cPanel Python App panel (DB password etc.) only exist there, not in a cron
shell.

Two kinds of notification (by request, Dec 2026), each switched on/off and
timed on Settings → Notifications (stored in checkin_app_state.reminder_settings):

- "Ready" ones: Claude Duet saved today's devotion / trivia. Sent right
  away by the connector (notify_ready), or by the next tick if Duet saved
  during quiet hours (22:00-06:00 by default), so nothing buzzes at night.
- Timed ones: prayers, declarations, praise report, water, medicines, meals, emotions, learnings. Each
  time is due for an hour after it (a late tick still sends it; a stale one
  doesn't) and is skipped when that thing is already logged today.

Every send is claimed once per day and kind in reminder_sends (INSERT
IGNORE), so repeated ticks, a stranger pinging the tick URL, or the
connector and a tick racing each other can't send it twice.
"""
import json
import logging
import math
import re
from datetime import datetime, time, timedelta
from urllib.parse import quote

from flask import url_for

from database.db import execute, query_one, transaction, utc_now

log = logging.getLogger(__name__)

DUE_WINDOW = timedelta(hours=1)
WATER_GOAL = 8

# key, emoji, label, kind ("ready" or "timed"), default times, endpoint
REMINDERS = (
    ("devotion_ready", "📖", "Devotion ready", "ready", (), "admin.checkin_devotion"),
    ("trivia_ready", "🧠", "Trivia ready", "ready", (), "admin.trivia_page"),
    ("morning_prayer", "🙏", "Morning prayer", "timed", ("06:00",), "admin.checkin_prayer"),
    ("declarations", "🗣️", "Declarations", "timed", ("07:00",), "admin.personal_dashboard"),
    ("evening_prayer", "🌙", "Evening prayer", "timed", ("21:00",), "admin.checkin_prayer"),
    ("praise_report", "✨", "Praise report", "timed", ("21:15",), "admin.praise_page"),
    ("water", "💧", "Water", "timed", ("10:00", "13:00", "16:00", "19:00"), "admin.checkin_food"),
    ("medicine", "💊", "Medicines", "timed", ("08:00", "20:00"), "admin.checkin_medicine"),
    ("breakfast", "🍳", "Breakfast", "timed", ("08:30",), "admin.checkin_food"),
    ("lunch", "🥗", "Lunch", "timed", ("12:30",), "admin.checkin_food"),
    ("dinner", "🍲", "Dinner", "timed", ("18:30",), "admin.checkin_food"),
    ("emotions", "😊", "Emotions", "timed", ("20:00",), "admin.checkin_emotions"),
    ("learnings", "📚", "Growth & learnings", "timed", ("20:30",), "admin.checkin_learnings"),
)
BY_KEY = {r[0]: r for r in REMINDERS}
MAX_TIMES = 8
DEFAULT_QUIET = {"from": "22:00", "until": "06:00"}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# Some reminders can open somewhere else (Settings → Notifications, "When I
# tap it, open"), stored as "open": the praise report a new Claude chat, the
# morning prayer Prayer Cards' Pray mode (by request, Jan 2027).
OPEN_CHOICES = ("page", "claude")
OPEN_OPTIONS = {"praise_report": ("page", "claude"), "morning_prayer": ("page", "cards")}
CLAUDE_PROMPT = "Evening check-in: I want to share my praise report and what I'm grateful for today."
CLAUDE_URL = "https://claude.ai/new?q=" + quote(CLAUDE_PROMPT, safe="")


# ---------- settings ----------

def clean_time(value):
    value = (value or "").strip()
    return value if _HHMM.match(value) else None


def defaults():
    out = {"reminders": {key: {"on": True, "times": list(times)} for key, _, _, _, times, _ in REMINDERS},
           "quiet": dict(DEFAULT_QUIET)}
    for key in OPEN_OPTIONS:
        out["reminders"][key]["open"] = "page"
    return out


def normalize(raw):
    """Settings from storage or a form, with unknown keys dropped and every
    missing value filled from defaults()."""
    out = defaults()
    raw = raw if isinstance(raw, dict) else {}
    for key, item in (raw.get("reminders") or {}).items():
        if key not in BY_KEY or not isinstance(item, dict):
            continue
        out["reminders"][key]["on"] = bool(item.get("on"))
        if BY_KEY[key][3] == "timed" and isinstance(item.get("times"), list):
            times = sorted({t for t in (clean_time(v) for v in item["times"]) if t})[:MAX_TIMES]
            out["reminders"][key]["times"] = times
        if key in OPEN_OPTIONS and item.get("open") in OPEN_OPTIONS[key]:
            out["reminders"][key]["open"] = item["open"]
    quiet = raw.get("quiet") or {}
    for edge in ("from", "until"):
        out["quiet"][edge] = clean_time(quiet.get(edge)) or DEFAULT_QUIET[edge]
    return out


def load_settings():
    row = query_one("SELECT reminder_settings FROM checkin_app_state WHERE id = 1")
    try:
        return normalize(json.loads(row["reminder_settings"]) if row and row["reminder_settings"] else {})
    except ValueError:
        return defaults()


def save_settings(settings):
    execute("UPDATE checkin_app_state SET reminder_settings = %s WHERE id = 1",
            (json.dumps(normalize(settings)),))


# ---------- what's due ----------

def _at(day, hhmm):
    hour, minute = map(int, hhmm.split(":"))
    return datetime.combine(day, time(hour, minute))


def in_quiet_hours(now, quiet):
    """True between quiet["from"] and quiet["until"] (wrapping past midnight)."""
    t = now.strftime("%H:%M")
    start, end = quiet["from"], quiet["until"]
    return (start <= t or t < end) if start > end else (start <= t < end)


def _text(entry, key):
    return bool(entry and (entry.get(key) or "").strip()) if entry else False


def medicines_left(meds, taken, day, due):
    """Doses still to take today (as-needed medicines never count)."""
    left = 0
    for med in meds:
        if med["frequency"] == "as_needed" or not due(med, day):
            continue
        left += max(0, med["doses"] - len(taken.get((med["id"], day), ())))
    return left


def is_done(key, entry, slot, slots, medicine_left=0, praise_count=0, declared=False):
    """Already logged, so skip it. slot/slots = which of the reminder's
    times this is (1-based) and how many there are (water spreads the goal).
    praise_count = today's praise reports (they're not in daily_checkins);
    the praise reminder is also done once today's grateful list is written.
    declared = today's declarations are read, or there are none."""
    if key == "declarations":
        return declared
    if key == "morning_prayer":
        return bool(entry and entry.get("morning_prayer"))
    if key == "evening_prayer":
        return bool(entry and entry.get("night_prayer"))
    if key == "water":
        glasses = (entry or {}).get("water_glasses") or 0
        return glasses >= min(WATER_GOAL, math.ceil(WATER_GOAL * slot / slots))
    if key == "medicine":
        return medicine_left == 0
    if key == "praise_report":
        return praise_count > 0 or _text(entry, "grateful")
    if key in ("breakfast", "lunch", "dinner"):
        return _text(entry, f"food_{key}")
    if key == "emotions":
        return bool(entry and entry.get("mood"))
    if key == "learnings":
        return any(_text(entry, k) for k in ("learnings", "reading", "win"))
    return False


def due_timed(now, settings, entry, medicine_left=0, praise_count=0, declared=False):
    """[(key, "HH:MM", slot, slots)] whose time passed less than an hour ago
    and that aren't done yet. Claiming (once per day) is the caller's job."""
    due = []
    for key, _, _, kind, _, _ in REMINDERS:
        item = settings["reminders"][key]
        if kind != "timed" or not item["on"]:
            continue
        times = item["times"]
        for slot, hhmm in enumerate(times, 1):
            start = _at(now.date(), hhmm)
            if start <= now.replace(tzinfo=None) < start + DUE_WINDOW and not is_done(key, entry, slot, len(times),
                                                                                       medicine_left, praise_count, declared):
                due.append((key, hhmm, slot, len(times)))
    return due


def message(key, entry=None, medicine_left=0):
    """(title, body) for a notification."""
    glasses = (entry or {}).get("water_glasses") or 0
    return {
        "devotion_ready": ("Today's devotion is ready 📖", "Claude Duet saved it. Read it, then write your own thoughts."),
        "trivia_ready": ("Today's trivia is ready 🧠", "Three new things to read."),
        "morning_prayer": ("Morning prayer 🙏", "Start the day with God, before anything else."),
        "declarations": ("Speaking life 🗣️", "Read today's three declarations out loud, then tick them."),
        "evening_prayer": ("Evening prayer 🌙", "Close the day with God: thank Him for today."),
        "praise_report": ("Praise report ✨", "What did God do today? And what are you grateful for?"
                          if not _text(entry, "grateful") else "What did God do today? Big or small, write it down."),
        "water": ("Time for water 💧", f"You're at {glasses} of {WATER_GOAL} glasses. Have one and tap it in."),
        "medicine": ("Medicine time 💊", f"{medicine_left} dose{'s' if medicine_left != 1 else ''} still to take today."),
        "breakfast": ("Breakfast 🍳", "What are you having? Log it."),
        "lunch": ("Lunch 🥗", "Take a break and log your lunch."),
        "dinner": ("Dinner 🍲", "Log what you had for dinner."),
        "emotions": ("How are you feeling? 😊", "Take a moment: your mood and your energy."),
        "learnings": ("What did you learn today? 📚", "Your reading, a learning and today's win."),
    }[key]


def tap_url(key, settings, page_url):
    """Where tapping the notification goes: its page, or for the praise
    report (if chosen) a new Claude chat with the evening check-in typed in."""
    if key == "praise_report" and settings["reminders"]["praise_report"].get("open") == "claude":
        return CLAUDE_URL
    if key == "morning_prayer" and settings["reminders"]["morning_prayer"].get("open") == "cards":
        return url_for("admin.prayer_cards_pray")
    if key == "declarations":
        return page_url + "#declarations"
    return page_url


# ---------- sending ----------

def claim(day, kind) -> bool:
    """True only for the first caller to claim this notification today."""
    with transaction() as cursor:
        cursor.execute("INSERT IGNORE INTO reminder_sends (send_date, kind, sent_at) VALUES (%s, %s, %s)",
                       (day, kind[:40], utc_now()))
        return cursor.rowcount == 1


def ready_now(key, day, now, settings):
    """Should the "ready" notification for `day` go out at `now`?"""
    return (settings["reminders"][key]["on"] and day == now.date()
            and not in_quiet_hours(now, settings["quiet"]))


def notify_ready(key, day):
    """Called by the connector right after Duet saves a devotion or trivia
    (only today's counts). Quiet hours: the next tick after them sends it instead. Never
    raises: a failed push must not fail Duet's save."""
    try:
        from flask import url_for

        from blueprints.admin.checkin import local_now
        from services import push

        if not push.enabled():
            return
        now = local_now()
        if ready_now(key, day, now, load_settings()) and claim(day, key):
            push.send_to_all(*message(key), url_for(BY_KEY[key][5]), tag=key)
    except Exception as e:  # noqa: BLE001
        log.warning("Ready notification failed (%s)", type(e).__name__)
