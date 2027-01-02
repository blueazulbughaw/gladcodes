from datetime import date

from flask import abort, current_app, g, redirect, render_template, request, url_for

from database.db import query_one
from services import jobs, planner, streaks
from services.metrics import get_chart_series

from . import admin_bp
from .checkin import SECTION_ENDPOINTS, has_checked_in, local_today
from .auth import (
    COOKIE_NAME,
    PENDING_COOKIE,
    PENDING_MINUTES,
    clear_attempts,
    is_rate_limited,
    issue_pending_token,
    record_failed_attempt,
    verify_credentials,
)
from .mfa import NEXT_COOKIE, current_admin, finish_sign_in, needs_code
from .csrf import CSRF_COOKIE_NAME, csrf_cookie_missing, get_or_create_csrf_token, validate_csrf

# Auth flow (login/logout/silent-redirect/CSRF) plus the dashboard landing
# page. Every other editor lives in its own module (now_card.py, journal.py,
# metrics.py, resume.py, settings.py, simple_crud.py) but shares this
# blueprint, so they all get the auth gate and CSRF protection for free.


# Phone automations (personal.py): no browser session, so no JWT cookie or
# CSRF cookie — they authenticate with a bearer token instead.
# The Claude connector (connector.py) checks its own OAuth bearer tokens.
# The Gemini trivia cron script (trivia.py) has its own bearer key.
TOKEN_ENDPOINTS = {"admin.track_sleep", "admin.track_app", "admin.mcp", "admin.oauth_token", "admin.oauth_register",
                   "admin.track_trivia"}

# Reachable without a session: the login form, the installable app's
# manifest and service worker, and the cron-pinged reminder tick (see
# app_shell.py for why each is safe), plus the token-checked endpoints and
# the connector's OAuth metadata + approval page (which asks for the
# password itself when there's no session; see connector.py).
PUBLIC_ENDPOINTS = {"admin.login", "admin.login_verify", "admin.manifest", "admin.service_worker", "admin.reminders_tick",
                    "admin.oauth_authorize", "admin.oauth_metadata"} | TOKEN_ENDPOINTS


@admin_bp.before_request
def require_auth():
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None
    payload = current_admin()  # session + trusted device when the authenticator is on
    if payload is None:
        response = redirect(url_for("admin.login"))
        if request.method == "GET":
            # Remember the page (e.g. a tapped notification's) for after
            # sign-in. A cookie, not a query param: the login URL stays bare.
            response.set_cookie(NEXT_COOKIE, request.full_path.rstrip("?"), max_age=15 * 60, httponly=True,
                                secure=not current_app.debug, samesite="Lax")
        return response
    g.admin_user = payload["sub"]
    g.token_exp = payload["exp"]
    g.token_iat = payload["iat"]


@admin_bp.before_request
def csrf_protect():
    if request.method == "POST" and request.endpoint not in TOKEN_ENDPOINTS and not validate_csrf():
        abort(400)


@admin_bp.context_processor
def inject_csrf():
    return {"csrf_token": get_or_create_csrf_token()}


# Pages that are a "home" (no Back button) and personal resources whose
# lists sit under Today rather than the site dashboard.
NO_BACK_ENDPOINTS = {"admin.personal_dashboard", "admin.index", "admin.login", "admin.login_verify"}
PERSONAL_RESOURCES = {"medications", "app_ideas"}
MONEY_RESOURCES = {"recurring_bills", "credit_cards"}


def _job_list_url(job_id):
    """A role's page goes back to the list it's on (Job leads or Applications)."""
    row = jobs.get_application(job_id)
    if row and row["status"] == jobs.LEAD_STATUS:
        return url_for("admin.jobs_leads")
    return url_for("admin.jobs_index")


def back_url():
    """Where the Back button goes: the page's parent, not browser history
    (history.back() after saving a form lands on the stale form, and the
    installed app has no browser back button). Edit/create → its list;
    personal pages → My dashboard; site editors → their index or the site dashboard."""
    endpoint = request.endpoint or ""
    if endpoint in NO_BACK_ENDPOINTS:
        return None
    resource = (request.view_args or {}).get("resource")
    if resource and endpoint != "admin.simple_list":
        return url_for("admin.simple_list", resource=resource)
    if resource in MONEY_RESOURCES:
        return url_for("admin.money_index")
    if (resource in PERSONAL_RESOURCES or endpoint in SECTION_ENDPOINTS
            or endpoint in ("admin.connectors", "admin.dashboard_settings", "admin.security", "admin.notifications",
                            "admin.money_index", "admin.money_dashboard", "admin.jobs_index", "admin.trivia_page",
                            "admin.praise_page", "admin.faithfulness_page", "admin.planner_page", "admin.prayer_cards_index",
                            "admin.declarations_page",
                            "admin.deploy_index")):
        return url_for("admin.personal_dashboard")
    if endpoint == "admin.jobs_edit":
        return url_for("admin.jobs_view", job_id=request.view_args["job_id"])
    if endpoint == "admin.deploy_edit":
        return url_for("admin.deploy_view", app_id=request.view_args["app_id"])
    if endpoint == "admin.jobs_sources":
        return url_for("admin.jobs_leads")
    if endpoint == "admin.jobs_leads":
        return url_for("admin.personal_dashboard")
    if endpoint in ("admin.jobs_view", "admin.jobs_applied"):
        return _job_list_url(request.view_args["job_id"])
    name = endpoint.split(".", 1)[-1]
    index = f"admin.{name.rsplit('_', 1)[0]}_index"  # journal_edit -> journal_index
    if index != endpoint and index in current_app.view_functions:
        return url_for(index)
    return url_for("admin.index")


@admin_bp.context_processor
def inject_back_url():
    return {"back_url": back_url()}


@admin_bp.context_processor
def inject_planner_year():
    """The menu's "<year> Planner" (server date: no DB query on every page)."""
    return {"planner_year": max(planner.FIRST_YEAR, date.today().year)}


@admin_bp.after_request
def set_csrf_cookie(response):
    if csrf_cookie_missing():
        response.set_cookie(
            CSRF_COOKIE_NAME,
            get_or_create_csrf_token(),
            httponly=False,
            samesite="Lax",
            secure=not current_app.debug,
        )
    return response


@admin_bp.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        username = request.form.get("username", "").strip()
        if is_rate_limited(ip, username):
            error = "Too many attempts. Try again later."
        else:
            password = request.form.get("password", "")
            if verify_credentials(username, password):
                remember = request.form.get("remember") == "1"
                if needs_code(username):
                    # New device: the authenticator code comes next (mfa.py).
                    # Failed-attempt count is cleared only after the code.
                    response = redirect(url_for("admin.login_verify"))
                    response.set_cookie(PENDING_COOKIE, issue_pending_token(username, remember), httponly=True,
                                        secure=not current_app.debug, samesite="Lax", max_age=PENDING_MINUTES * 60)
                    return response
                clear_attempts(ip)
                # Land on My dashboard: its Today strip shows what's left to do.
                return finish_sign_in(username, remember)
            record_failed_attempt(ip, username)
            error = "Invalid username or password."
    return render_template("login.html", error=error)


@admin_bp.route("/logout")
def logout():
    response = redirect(url_for("admin.login"))
    response.delete_cookie(COOKIE_NAME)
    return response


@admin_bp.route("/")
def index():
    # Opening /gc-admin/ from outside the admin (typed, bookmarked, or a
    # remembered sign-in) lands on My dashboard, like signing in does. The
    # sidebar's "Site dashboard" link and Back buttons come from an admin page
    # (same-origin referrer), so they still show the site dashboard.
    if not (request.referrer or "").startswith(request.host_url.rstrip("/") + url_for("admin.index")):
        return redirect(url_for("admin.personal_dashboard"))
    post_count = query_one("SELECT COUNT(*) AS c FROM journal_posts")["c"]
    subscriber_count = query_one("SELECT COUNT(*) AS c FROM subscribers WHERE is_active = 1")["c"]
    project_count = query_one("SELECT COUNT(*) AS c FROM projects")["c"]
    now_row = query_one("SELECT updated_at FROM now_card WHERE id = 1")
    coding_hours = get_chart_series("coding_hours_weekly")
    today_date = local_today()

    return render_template(
        "index.html",
        token_exp=g.token_exp,
        checked_in_today=has_checked_in(today_date),
        year_days=streaks.year_streaks(today_date)["total"],
        today_year=today_date.year,
        post_count=post_count,
        subscriber_count=subscriber_count,
        project_count=project_count,
        now_updated_at=now_row["updated_at"] if now_row else None,
        coding_hours=coding_hours,
    )
