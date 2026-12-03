"""Daily trivia (/gc-admin/trivia): read-only cards Claude Duet saves through
the connector (services/mcp_server.py); all data access is in services/trivia.py."""
from datetime import timedelta

from flask import render_template, request

from services import trivia

from . import admin_bp
from .checkin import local_today, parse_day


@admin_bp.route("/trivia")
def trivia_page():
    today = local_today()
    day = parse_day(request.args.get("date"), today)
    return render_template(
        "trivia.html",
        cards=trivia.get_trivia(day),
        # For the shared day arrows (_day_nav.html).
        endpoint="admin.trivia_page",
        day=day,
        today_date=today,
        prev_day=day - timedelta(days=1),
        next_day=day + timedelta(days=1) if day < today else None,
    )
