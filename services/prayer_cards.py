"""Prayer Cards (Faith → Prayer Cards, /gc-admin/prayer-cards, by request Jan 2027).

Modelled on the prayer cards in Paul E. Miller's *A Praying Life*: one card
per person or concern, a line or two of what you're asking, the Scripture you
want to see working in their life, and the month the card was made. A few
cards are prayed **every day**; the rest sit on one weekday each, so a day
never holds more than a handful. Cards are **retired**, not deleted, so the
Retired shelf shows the story God wrote.

Kept very simple (by request, Jan 2027): a card is one box, the prayer
(`ask`); a verse is optional. No titles: `title` is only kept for cards made
before, and editing one folds its title into the prayer (merged_prayer).
Tabs are Monday to Sunday with a "Pray this every day" tick. kind,
desire_id and the weekday themes (prayer_card_days) stay in the schema but
nothing shows them.
Cards stay short (TITLE_MAX / ASK_MAX), Pray mode shows one card at a time,
and an Amen tap (prayer_card_prays, one row per card per day) is a small win
with no streak to keep up.

Private like all of /gc-admin; nothing public reads these tables. The card
text is Glad's: never log it. Claude Duet reaches it only through the
get_prayer_cards / save_prayer_card / mark_cards_prayed connector tools.
"""
import re
from datetime import date

from database.db import execute, query, query_one, utc_now

# Weekday keys in date.weekday() order, then the every-day group.
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAILY = "daily"
GROUPS = (DAILY,) + WEEKDAYS
GROUP_NAMES = {"daily": "Every day", "mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday",
               "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}
SHORT_NAMES = {"daily": "Every day", "mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri",
               "sat": "Sat", "sun": "Sun"}

# Paul Miller's weekly rhythm (A Praying Life, appendix), shown as each
# weekday's theme until Glad renames it.
MILLER_THEMES = {
    "mon": "Church, small group, missions",
    "tue": "Friends, stewardship",
    "wed": "People who are suffering",
    "thu": "Non-Christians, the world",
    "fri": "Work and coworkers",
    "sat": "Family, repentance",
    "sun": "Thanks and worship",
}

KINDS = ("person", "concern", "repentance", "thanks")
KIND_EMOJI = {"person": "🙋", "concern": "🕊️", "repentance": "🤍", "thanks": "🙌"}
KIND_NAMES = {"person": "A person", "concern": "A concern", "repentance": "Repentance", "thanks": "Thanks"}

# Miller starts with 3-4 daily cards and adds 2-3 per weekday. Past these the
# page shows a gentle note; nothing is refused.
SOFT_LIMITS = {DAILY: 4, "weekday": 3}

TITLE_MAX = 60
ASK_MAX = 300
VERSE_REF_MAX = 60
VERSE_TEXT_MAX = 500
THEME_MAX = 60
NOTE_MAX = 240
MAX_ACTIVE = 80


class CardError(ValueError):
    """Bad input; the message is safe to show (it never repeats card text)."""


def merged_prayer(card: dict) -> str:
    """An older card's title and prayer as one prayer (no titles any more)."""
    title, ask = (card.get("title") or "").strip(), (card.get("ask") or "").strip()
    if title and ask:
        return f"{title}: {ask}"
    return title or ask


def weekday_key(day: date) -> str:
    return WEEKDAYS[day.weekday()]


def soft_limit(group: str) -> int:
    return SOFT_LIMITS[DAILY] if group == DAILY else SOFT_LIMITS["weekday"]


def made_label(made_on) -> str:
    """Miller's card date: month/2-digit year, e.g. 1/27."""
    return f"{made_on.month}/{made_on.strftime('%y')}" if made_on else ""


def _keep_lines(value: str) -> str:
    """Tidy the spaces in each line but keep the line breaks as typed (at most
    one blank line in a row)."""
    lines = [" ".join(line.split()) for line in value.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _text(value, limit, label, required=False, lines=False):
    if value is not None and not isinstance(value, str):
        raise CardError(f"{label} must be text")
    if lines:
        value = _keep_lines(value or "")
    else:
        value = " ".join((value or "").split()) if label != "Verse" else (value or "").strip()
    if required and not value:
        raise CardError(f"{label} is empty. Write a few words.")
    if len(value) > limit:
        raise CardError(f"{label} is too long ({len(value)} of {limit} characters). Keep a card to a line or two.")
    return value


def clean_card(data: dict, partial=False) -> dict:
    """The fields a card may hold, checked. partial=True (an edit from Duet)
    keeps only the keys that were sent."""
    if not isinstance(data, dict):
        raise CardError("card must be an object")
    out = {}

    def sent(key):
        return not partial or key in data

    if sent("title"):
        out["title"] = _text(data.get("title"), TITLE_MAX, "Name")
    if sent("ask"):
        out["ask"] = _text(data.get("ask"), ASK_MAX, "The prayer", lines=True)
    if not partial and not (out.get("title") or out.get("ask")):
        raise CardError("The prayer is empty. Write a few words.")
    if sent("verse_ref"):
        out["verse_ref"] = _text(data.get("verse_ref"), VERSE_REF_MAX, "Verse reference")
    if sent("verse_text"):
        out["verse_text"] = _text(data.get("verse_text"), VERSE_TEXT_MAX, "Verse")
    if sent("kind"):
        kind = data.get("kind") or "person"
        if kind not in KINDS:
            raise CardError("kind must be one of: " + ", ".join(KINDS))
        out["kind"] = kind
    if sent("day"):
        group = data.get("day") or DAILY
        if group not in GROUPS:
            raise CardError("day must be one of: " + ", ".join(GROUPS))
        out["day_key"] = group
    if sent("desire_id"):
        desire_id = data.get("desire_id")
        if desire_id in ("", None, 0, "0"):
            out["desire_id"] = None
        else:
            try:
                desire_id = int(desire_id)
            except (TypeError, ValueError):
                raise CardError("desire_id must be a number from list_desires")
            if isinstance(data.get("desire_id"), bool) or desire_id < 1:
                raise CardError("desire_id must be a number from list_desires")
            out["desire_id"] = desire_id
    return out


# ---------- reading ----------

_COLUMNS = ("id, title, ask, verse_ref, verse_text, kind, day_key, desire_id, sort_order, made_on, "
            "retired_at, retired_note, last_prayed, created_at, updated_at")


def _decorate(rows, today=None):
    for row in rows:
        row["made"] = made_label(row.get("made_on"))
        row["emoji"] = KIND_EMOJI.get(row.get("kind"), "🙋")
        row["prayed_today"] = bool(today and row.get("last_prayed") == today)
    return rows


def active_cards(today=None) -> list:
    rows = query(f"SELECT {_COLUMNS} FROM prayer_cards WHERE retired_at IS NULL "
                 "ORDER BY sort_order, id")
    return _decorate(rows, today)


def retired_cards() -> list:
    return _decorate(query(f"SELECT {_COLUMNS} FROM prayer_cards WHERE retired_at IS NOT NULL "
                           "ORDER BY retired_at DESC, id DESC"))


def get_card(card_id: int, today=None):
    row = query_one(f"SELECT {_COLUMNS} FROM prayer_cards WHERE id = %s", (card_id,))
    return _decorate([row], today)[0] if row else None


def by_group(cards) -> dict:
    out = {g: [] for g in GROUPS}
    for card in cards:
        out.setdefault(card["day_key"], []).append(card)
    return out


def cards_for_weekday(key: str, cards) -> list:
    """A weekday's stack: the every-day cards first, then that day's own."""
    groups = by_group(cards)
    return groups[DAILY] + groups[key]


def cards_for_day(day: date, cards=None) -> list:
    """Today's stack: the every-day cards first, then that weekday's."""
    cards = active_cards(day) if cards is None else cards
    return cards_for_weekday(weekday_key(day), cards)


def themes() -> dict:
    """Each weekday's theme: Glad's own name if she set one, else Miller's."""
    out = dict(MILLER_THEMES)
    for row in query("SELECT day_key, theme FROM prayer_card_days"):
        if row["day_key"] in out:
            out[row["day_key"]] = row["theme"] or ""
    return out


# ---------- writing ----------

def create_card(data: dict, today: date) -> int:
    fields = clean_card(data)
    count = query_one("SELECT COUNT(*) AS n FROM prayer_cards WHERE retired_at IS NULL")
    if count and count["n"] >= MAX_ACTIVE:
        raise CardError(f"You already have {MAX_ACTIVE} cards. Retire one before adding another.")
    top = query_one("SELECT COALESCE(MAX(sort_order), 0) AS n FROM prayer_cards")
    now = utc_now()
    return execute(
        "INSERT INTO prayer_cards (title, ask, verse_ref, verse_text, kind, day_key, desire_id, sort_order, "
        "made_on, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (fields["title"], fields["ask"], fields["verse_ref"], fields["verse_text"], fields["kind"],
         fields["day_key"], fields["desire_id"], (top["n"] if top else 0) + 1, today, now, now))


def update_card(card_id: int, data: dict, partial=False) -> bool:
    """Change a card. Column names come from clean_card's fixed keys only."""
    fields = clean_card(data, partial=partial)
    if not fields:
        return get_card(card_id) is not None
    sets = ", ".join(f"{column} = %s" for column in fields)
    params = tuple(fields.values()) + (utc_now(), card_id)
    execute(f"UPDATE prayer_cards SET {sets}, updated_at = %s WHERE id = %s", params)
    return True


def retire_card(card_id: int, note=None):
    note = _text(note, NOTE_MAX, "Note")
    execute("UPDATE prayer_cards SET retired_at = %s, retired_note = %s, updated_at = %s "
            "WHERE id = %s AND retired_at IS NULL", (utc_now(), note, utc_now(), card_id))


def restore_card(card_id: int):
    execute("UPDATE prayer_cards SET retired_at = NULL, retired_note = '', updated_at = %s WHERE id = %s",
            (utc_now(), card_id))


def delete_card(card_id: int):
    """Only from the page (Retired shelf), never from the connector."""
    execute("DELETE FROM prayer_card_prays WHERE card_id = %s", (card_id,))
    execute("DELETE FROM prayer_card_verses WHERE card_id = %s", (card_id,))
    execute("DELETE FROM prayer_cards WHERE id = %s", (card_id,))


def move_card(card_id: int, direction: str):
    """Swap a card with its neighbour in the same group (up/down buttons,
    easier on a phone than dragging)."""
    card = get_card(card_id)
    if not card or card.get("retired_at") or direction not in ("up", "down"):
        return
    group = [c for c in by_group(active_cards())[card["day_key"]]]
    ids = [c["id"] for c in group]
    i = ids.index(card_id)
    j = i - 1 if direction == "up" else i + 1
    if not 0 <= j < len(group):
        return
    a, b = group[i], group[j]
    order_a, order_b = a["sort_order"], b["sort_order"]
    if order_a == order_b:  # old ties: spread them out first
        order_b = order_a + (1 if j > i else -1)
    execute("UPDATE prayer_cards SET sort_order = %s WHERE id = %s", (order_b, a["id"]))
    execute("UPDATE prayer_cards SET sort_order = %s WHERE id = %s", (order_a, b["id"]))


def mark_prayed(card_id: int, day: date) -> bool:
    """Amen: one row per card per day (a second tap changes nothing)."""
    card = get_card(card_id)
    if not card or card.get("retired_at"):
        return False
    execute("INSERT IGNORE INTO prayer_card_prays (card_id, pray_date, prayed_at) VALUES (%s, %s, %s)",
            (card_id, day, utc_now()))
    execute("UPDATE prayer_cards SET last_prayed = %s WHERE id = %s AND (last_prayed IS NULL OR last_prayed < %s)",
            (day, card_id, day))
    return True


def unmark_prayed(card_id: int, day: date):
    execute("DELETE FROM prayer_card_prays WHERE card_id = %s AND pray_date = %s", (card_id, day))
    row = query_one("SELECT MAX(pray_date) AS d FROM prayer_card_prays WHERE card_id = %s", (card_id,))
    execute("UPDATE prayer_cards SET last_prayed = %s WHERE id = %s", (row["d"] if row else None, card_id))


def set_theme(group: str, theme):
    if group not in WEEKDAYS:
        raise CardError("Only a weekday has a theme")
    theme = _text(theme, THEME_MAX, "Theme")
    execute("INSERT INTO prayer_card_days (day_key, theme) VALUES (%s, %s) "
            "ON DUPLICATE KEY UPDATE theme = VALUES(theme)", (group, theme))


# ---------- the devotion's verse for each card ----------

def verses_for(day: date) -> dict:
    """{card_id: {"ref", "text"}} the morning devotion picked for that day."""
    rows = query("SELECT card_id, verse_ref, verse_text FROM prayer_card_verses WHERE verse_date = %s", (day,))
    return {r["card_id"]: {"ref": r["verse_ref"] or "", "text": r["verse_text"] or ""} for r in rows}


def attach_verses(cards, day: date):
    """Give each card today's picked verse (card["verse"]), else the verse an
    older card was saved with, else nothing."""
    picked = verses_for(day) if cards else {}
    for card in cards:
        verse = picked.get(card["id"])
        if not verse and (card.get("verse_ref") or card.get("verse_text")):
            verse = {"ref": card.get("verse_ref") or "", "text": card.get("verse_text") or ""}
        card["verse"] = verse
    return cards


def save_verses(day: date, verses) -> dict:
    """The devotion's verse for each card that day (replaces that day's pick)."""
    if not isinstance(verses, list) or not 1 <= len(verses) <= 40:
        raise CardError("verses must be a list of 1 to 40 {card_id, verse_ref, verse_text}")
    active = {c["id"] for c in active_cards()}
    saved, unknown = [], []
    for item in verses:
        if not isinstance(item, dict):
            raise CardError("each verse must be an object")
        card_id = item.get("card_id")
        if not isinstance(card_id, int) or isinstance(card_id, bool):
            raise CardError("card_id must be a number from get_prayer_cards")
        ref = _text(item.get("verse_ref"), VERSE_REF_MAX, "Verse reference", required=True)
        text = _text(item.get("verse_text"), VERSE_TEXT_MAX, "Verse")
        if card_id not in active:
            unknown.append(card_id)
            continue
        execute("INSERT INTO prayer_card_verses (card_id, verse_date, verse_ref, verse_text) VALUES (%s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE verse_ref = VALUES(verse_ref), verse_text = VALUES(verse_text)",
                (card_id, day, ref, text))
        saved.append(card_id)
    return {"saved": saved, "unknown": unknown}


# ---------- what Duet sees ----------

def serialize(card: dict) -> dict:
    out = {"id": card["id"], "prayer": merged_prayer(card), "day": card["day_key"],
           "every_day": card["day_key"] == DAILY, "made": card.get("made", ""),
           "prayed_today": bool(card.get("prayed_today")),
           "last_prayed": card["last_prayed"].isoformat() if card.get("last_prayed") else None}
    if "verse" in card:
        out["verse"] = card["verse"]
    return out


def for_duet(day: date, which: str = "today") -> dict:
    if which not in ("today", "all") + GROUPS:
        raise CardError("which must be today, all, or one of: " + ", ".join(GROUPS))
    cards = active_cards(day)
    if which == "today":
        stack = cards_for_day(day, cards)
    elif which == "all":
        stack = cards
    else:
        stack = by_group(cards)[which]
    attach_verses(stack, day)
    key = weekday_key(day)
    return {"date": day.isoformat(), "weekday": GROUP_NAMES[key], "weekday_theme": themes()[key],
            "cards": [serialize(c) for c in stack],
            "prayed_today": sum(1 for c in stack if c["prayed_today"]), "total": len(stack)}
