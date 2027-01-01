"""Daily trivia saved from Claude Duet (via the connector): 3 cards a day,
each a title and a Markdown post, read on /gc-admin/trivia. This module
only ever touches the daily_trivia table.

Private like everything under /gc-admin: nothing in blueprints/public reads
it. Never log the trivia text.
"""
import json
from datetime import date

from database.db import query, query_one, transaction, utc_now
from services.devotion import IF_EXISTS

CARDS_PER_SAVE = 3
# Every card has exactly these fields, all required. Value = max characters.
CARD_FIELDS = {"title": 200, "body": 3000}


class TriviaError(ValueError):
    """Bad input from the connector; the message is safe to show Claude."""


def _text(value, limit, where):
    if not isinstance(value, str) or not value.strip():
        raise TriviaError(f"{where} is required and must be text")
    value = value.strip()
    if len(value) > limit:
        raise TriviaError(f"{where} is too long (max {limit} characters)")
    return value


def clean_cards(cards) -> list:
    """Validate one save's cards and keep only known fields."""
    if isinstance(cards, str):
        try:
            cards = json.loads(cards)
        except ValueError:
            raise TriviaError("cards must be a list (or JSON text of one)") from None
    if not isinstance(cards, list) or len(cards) != CARDS_PER_SAVE:
        raise TriviaError(f"cards must be a list of exactly {CARDS_PER_SAVE} cards")
    cleaned = []
    for i, card in enumerate(cards):
        if not isinstance(card, dict):
            raise TriviaError(f"cards[{i}] must be an object")
        cleaned.append({name: _text(card.get(name), limit, f"cards[{i}].{name}")
                        for name, limit in CARD_FIELDS.items()})
    return cleaned


def _load(raw) -> list:
    """Stored column -> list of cards."""
    return json.loads(raw) if raw else []


def save_trivia(day: date, cards, if_exists: str = "ask") -> dict:
    """Save the day's 3 cards. If the day already has trivia and if_exists is
    "ask", nothing changes and the caller is told to ask Glad: replace, or
    add the new cards after the old ones."""
    cards = clean_cards(cards)
    if if_exists not in IF_EXISTS:
        raise TriviaError("if_exists must be ask, replace or add")

    with transaction() as cursor:
        # Make sure the day's row exists, then lock it, so two saves at the
        # same moment can't overwrite each other.
        cursor.execute(
            "INSERT INTO daily_trivia (trivia_date, updated_at) VALUES (%s, %s) "
            "ON DUPLICATE KEY UPDATE trivia_date = trivia_date",
            (day, utc_now()),
        )
        cursor.execute("SELECT cards FROM daily_trivia WHERE trivia_date = %s FOR UPDATE", (day,))
        existing = _load(cursor.fetchone()["cards"])
        if existing and if_exists == "ask":
            return {"saved": False, "needs_choice": True, "existing": existing}
        adding = bool(existing) and if_exists == "add"
        if adding:
            cards = existing + cards
        cursor.execute(
            "UPDATE daily_trivia SET cards = %s, updated_at = %s WHERE trivia_date = %s",
            (json.dumps(cards, ensure_ascii=False), utc_now(), day),
        )
    return {"saved": True, "added": adding, "cards": len(cards)}


def get_trivia(day: date) -> list:
    """The day's cards (Duet's), or an empty list."""
    row = query_one("SELECT cards FROM daily_trivia WHERE trivia_date = %s", (day,))
    return _load(row["cards"]) if row else []


# --- Gemini trivia agent (scripts/gemini_trivia.py) ---------------------------
# Its cards live in their own column, gemini_cards, so it can never change or
# delete Duet's cards, and Duet's save never sees (or asks about) Gemini's.

def get_gemini_trivia(day: date) -> list:
    """The day's Gemini cards, or an empty list."""
    row = query_one("SELECT gemini_cards FROM daily_trivia WHERE trivia_date = %s", (day,))
    return _load(row["gemini_cards"]) if row else []


def save_gemini_trivia(day: date, cards) -> dict:
    """Save the day's 3 Gemini cards, once. If the day already has Gemini
    cards nothing changes (the agent's daily cap). Only gemini_cards is
    written; the cards column (Duet's) is never touched."""
    cards = clean_cards(cards)
    with transaction() as cursor:
        cursor.execute(
            "INSERT INTO daily_trivia (trivia_date, updated_at) VALUES (%s, %s) "
            "ON DUPLICATE KEY UPDATE trivia_date = trivia_date",
            (day, utc_now()),
        )
        cursor.execute("SELECT gemini_cards FROM daily_trivia WHERE trivia_date = %s FOR UPDATE", (day,))
        if _load(cursor.fetchone()["gemini_cards"]):
            return {"saved": False, "already_saved": True}
        cursor.execute(
            "UPDATE daily_trivia SET gemini_cards = %s, updated_at = %s WHERE trivia_date = %s",
            (json.dumps(cards, ensure_ascii=False), utc_now(), day),
        )
    return {"saved": True, "cards": len(cards)}


def last_gemini_day():
    """The latest day with Gemini cards (for the Connectors card), or None."""
    row = query_one("SELECT MAX(trivia_date) AS day FROM daily_trivia WHERE gemini_cards IS NOT NULL")
    return row["day"] if row else None


def past_titles() -> list:
    """Every card title ever saved (Duet's and Gemini's), oldest first, no
    repeats. The agent sends these to Gemini as "topics already done"."""
    titles = []
    seen = set()
    for row in query("SELECT cards, gemini_cards FROM daily_trivia ORDER BY trivia_date"):
        for card in _load(row["cards"]) + _load(row["gemini_cards"]):
            title = (card.get("title") or "").strip() if isinstance(card, dict) else ""
            if title and title.lower() not in seen:
                seen.add(title.lower())
                titles.append(title)
    return titles
