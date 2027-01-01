"""Daily trivia (/gc-admin/trivia): read-only cards saved by Claude Duet
through the connector (services/mcp_server.py) and, side by side while Glad
compares them, by the Gemini trivia agent (scripts/gemini_trivia.py) through
/track/trivia. All data access is in services/trivia.py."""
from datetime import timedelta

from flask import abort, jsonify, redirect, render_template, request, url_for

from services import trivia, trivia_agent
from services.content import render_markdown

from . import admin_bp
from .checkin import local_today, parse_day

# Who made each group of cards, in the order they're shown: (source, label,
# name of the services.trivia loader, looked up at render time).
SOURCES = (("duet", "by Duet", "get_trivia"), ("gemini", "by Gemini", "get_gemini_trivia"))


def _cards(day):
    # Markdown sanitized by bleach, same as the written devotion.
    return [{"title": card.get("title"), "html": render_markdown(card.get("body")),
             "source": source, "label": label}
            for source, label, loader in SOURCES for card in getattr(trivia, loader)(day)]


@admin_bp.route("/trivia")
def trivia_page():
    today = local_today()
    day = parse_day(request.args.get("date"), today)
    return render_template(
        "trivia.html",
        cards=_cards(day),
        # For the shared day arrows (_day_nav.html).
        endpoint="admin.trivia_page",
        day=day,
        today_date=today,
        prev_day=day - timedelta(days=1),
        next_day=day + timedelta(days=1) if day < today else None,
    )


# --- Gemini trivia agent ------------------------------------------------------
# The cron script's only door in: bearer key, no session, no CSRF
# (routes.TOKEN_ENDPOINTS). It can read past titles and save today's Gemini
# cards once. Today is the site's own local day, never sent by the script.

def _require_agent_token():
    header = request.headers.get("Authorization", "")
    presented = header[7:].strip() if header.startswith("Bearer ") else ""
    if not trivia_agent.token_matches(presented):
        abort(404)  # same as any unknown URL: reveal nothing


@admin_bp.route("/track/trivia", methods=["GET", "POST"])
def track_trivia():
    """GET: {"date", "done_today", "titles"}. POST {"cards": [3 x {title, body}]}:
    201 saved, 409 today already has Gemini cards, 400 bad cards."""
    _require_agent_token()
    today = local_today()
    if request.method == "GET":
        return jsonify({"ok": True, "date": today.isoformat(),
                        "done_today": bool(trivia.get_gemini_trivia(today)),
                        "titles": trivia.past_titles()})
    data = request.get_json(silent=True) or {}
    try:
        result = trivia.save_gemini_trivia(today, data.get("cards"))
    except trivia.TriviaError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    if not result["saved"]:
        return jsonify({"ok": False, "error": "today already has Gemini cards"}), 409
    return jsonify({"ok": True, "date": today.isoformat(), "cards": result["cards"]}), 201


@admin_bp.route("/trivia/regenerate-key", methods=["POST"])
def regenerate_trivia_agent_key():
    trivia_agent.regenerate_token()
    return redirect(url_for("admin.connectors", _anchor="gemini"))
