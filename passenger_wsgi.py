import logging

from app import app as application
from database.db import apply_schema
from services.push import ensure_vapid_keys
from services.tracking import ensure_ingest_token
from services.trivia_agent import ensure_token as ensure_trivia_agent_token

# Self-setup on every app start (deploy restarts trigger it): bring the DB
# schema up to date and make sure push keys exist, so a deploy needs no
# manual SQL import or key generation. Never let it stop the site booting.
with application.app_context():
    try:
        apply_schema()
        ensure_vapid_keys()
        ensure_ingest_token()
        ensure_trivia_agent_token()
    except Exception:
        logging.getLogger(__name__).exception("Startup self-setup failed")
