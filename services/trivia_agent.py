"""The Gemini trivia agent's key (scripts/gemini_trivia.py, Jan 2027).

The cron script holds only this bearer key, never the database password. The
endpoint it opens (/gc-admin/track/trivia) can read past card titles and save
one day's Gemini cards, nothing else. Kept apart from the phone-tracking key
so either can be replaced without breaking the other.
"""
import secrets

from database.db import execute, query_one


def ensure_token() -> None:
    """Create the key on first start (race-safe, like tracking.ensure_ingest_token)."""
    execute(
        "UPDATE checkin_app_state SET trivia_agent_token = %s WHERE id = 1 AND trivia_agent_token IS NULL",
        (secrets.token_urlsafe(32),),
    )


def token():
    row = query_one("SELECT trivia_agent_token FROM checkin_app_state WHERE id = 1")
    return row["trivia_agent_token"] if row else None


def regenerate_token() -> None:
    execute("UPDATE checkin_app_state SET trivia_agent_token = %s WHERE id = 1", (secrets.token_urlsafe(32),))


def token_matches(presented) -> bool:
    expected = token()
    return bool(expected and presented) and secrets.compare_digest(expected, presented)
