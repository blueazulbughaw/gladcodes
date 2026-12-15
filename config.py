import os

from dotenv import load_dotenv

load_dotenv()


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


class Config:
    FLASK_ENV = os.environ.get("FLASK_ENV", "production")
    DEBUG = FLASK_ENV == "development"

    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-insecure-key")
    JWT_SECRET = os.environ.get("JWT_SECRET", "dev-only-insecure-jwt-secret")
    JWT_EXPIRY_MINUTES = 30
    # "Remember this device" on the login form: a long-lived token so the
    # installed Today app and its reminder taps don't hit the login page
    # every time. Rotate JWT_SECRET to sign out every remembered device.
    REMEMBER_DEVICE_DAYS = 30

    PUBLIC_SITE_URL = os.environ.get("PUBLIC_SITE_URL", "https://glad.codes/")

    DB_HOST = os.environ.get("DB_HOST", "localhost")
    DB_NAME = os.environ.get("DB_NAME", "gladcodes_maindb")
    DB_USER = os.environ.get("DB_USER", "gladcodes_admn")
    DB_PASSWORD = os.environ.get("DB_PASSWORD", "")

    # Google Drive folder where tailored resumes are saved (services/tailor.py
    # writes them; the connector also hands it to Claude). Kept out of the repo.
    JOB_RESUME_FOLDER_URL = os.environ.get("JOB_RESUME_FOLDER_URL", "")
    # Tailor resume on the site: Claude API key, and Glad's own Google Cloud
    # OAuth client for saving into Drive (services/google_drive.py).
    ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
    GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")

    GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
    GITHUB_CACHE_TTL_SECONDS = 15 * 60  # 15 minutes; the push webhook clears it sooner
    # Shared secret for the GitHub push webhook (POST /hooks/github). Empty =
    # the webhook answers 404 to everything.
    GITHUB_WEBHOOK_SECRET = os.environ.get("GITHUB_WEBHOOK_SECRET", "")

    # Fallback for which calendar day the daily check-in counts as "today",
    # used until the Today app reports the phone's timezone (checkin.py).
    LOCAL_TIMEZONE = os.environ.get("LOCAL_TIMEZONE") or "America/New_York"

    # Web Push for check-in reminders (services/push.py). Optional override:
    # leave empty and passenger_wsgi.py generates/stores a pair on startup.
    VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "")
    VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "")
    VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT") or "https://glad.codes"
    # Local hours (24h clock) when the reminder tick nudges (services/reminders.py).
    CHECKIN_MORNING_HOUR = int(os.environ.get("CHECKIN_MORNING_HOUR") or 6)
    CHECKIN_EVENING_HOUR = int(os.environ.get("CHECKIN_EVENING_HOUR") or 21)
    CHECKIN_TRIVIA_HOUR = int(os.environ.get("CHECKIN_TRIVIA_HOUR") or 7)

    # The Claude connector (/gc-admin/mcp + its OAuth token/register
    # endpoints) only answers these networks: Anthropic's published outbound
    # ranges (platform.claude.com/docs/en/api/ip-addresses). Empty = anyone.
    MCP_ALLOWED_NETWORKS = os.environ.get("MCP_ALLOWED_NETWORKS", "160.79.104.0/21,153.61.208.0/20")

    # Contact form delivery. Defaults assume a Python app on cPanel shared
    # hosting, where Exim already handles mail for the account and accepts
    # local, unauthenticated submission on localhost:25 — no external email
    # service needed. Override via env if the host requires authenticated
    # submission instead (e.g. SMTP_PORT=587 + SMTP_USER/SMTP_PASSWORD).
    # Fallback only: messages go to the "Contact email" set in admin
    # Settings; MAIL_TO is used just when that setting is empty.
    MAIL_TO = os.environ.get("MAIL_TO", "")
    MAIL_FROM = os.environ.get("MAIL_FROM", "noreply@glad.codes")
    SMTP_HOST = os.environ.get("SMTP_HOST", "localhost")
    SMTP_PORT = int(os.environ.get("SMTP_PORT", "25"))
    SMTP_USER = os.environ.get("SMTP_USER", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")

    MAX_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 MB upload ceiling

    UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), "static", "uploads")
    ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
    ALLOWED_RESUME_EXTENSIONS = {"pdf"}
