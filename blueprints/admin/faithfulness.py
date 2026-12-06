"""Faithfulness Journal pages: Praise report (/gc-admin/praise, several a
day, so not one of checkin.SECTIONS) and the heart page (/gc-admin/faithfulness)
with its desire panel. All data access is services/faithfulness.py; the
site never calls an AI (Claude Duet tags prayers through the connector).

Every POST carries the CSRF token (routes.csrf_protect). The praise page
works as plain forms; its script only makes it smoother. Private like all
of /gc-admin: nothing public reads these tables.
"""
from datetime import timedelta

from flask import abort, jsonify, redirect, render_template, request, url_for

from services import faithfulness as faith

from . import admin_bp
from .checkin import local_today, parse_day, save_checkin

TIMELINE_ICONS = {"morning": "🌅", "evening": "🌙", "devotion": "📖", "grateful": "🙏", "praise": "✨", "closed": "🚪"}


def _wants_json() -> bool:
    return request.headers.get("X-Requested-With") == "fetch"


def _int_field(name):
    try:
        return int(request.form.get(name, ""))
    except ValueError:
        return None


def _praise_url(day, today):
    return url_for("admin.praise_page") if day == today else url_for("admin.praise_page", date=day.isoformat())


def _desire_choices(today):
    """Every desire for the "This answers a prayer…" picker, praying ones first."""
    return faith.compact_list(today, include_answered=True)


@admin_bp.route("/praise", methods=["GET", "POST"])
def praise_page():
    today = local_today()
    if request.method == "POST":
        return _praise_post(today)
    day = parse_day(request.args.get("date"), today)
    grateful = faith.text_for(day, "grateful")
    return render_template(
        "praise.html",
        reports=faith.reports_for_day(day),
        grateful=grateful if (grateful or "").strip() else None,
        desires=_desire_choices(today),
        endpoint="admin.praise_page",
        day=day,
        is_today=day == today,
        today_date=today,
        prev_day=day - timedelta(days=1),
        next_day=day + timedelta(days=1) if day < today else None,
    )


def _praise_post(today):
    action = request.form.get("action")
    day = parse_day(request.form.get("report_date"), today)
    error = None
    new_id = None
    try:
        if action == "add":
            new_id = faith.add_praise_report(day, request.form.get("body", ""))
        elif action == "edit":
            report_id = _int_field("report_id")
            if report_id is None or not faith.update_praise_report(report_id, request.form.get("body", "")):
                abort(404)
        elif action == "delete":
            report_id = _int_field("report_id")
            if report_id is None or not faith.delete_praise_report(report_id):
                abort(404)
        elif action == "link":
            report_id = _int_field("report_id")
            desire_id = _int_field("desire_id")
            new_title = (request.form.get("new_title") or "").strip()
            if report_id is None or faith.get_praise_report(report_id) is None:
                abort(404)
            if new_title:
                desire_id = faith.find_or_create_desire(new_title, request.form.get("new_kind") or "life")
            if desire_id is None:
                raise faith.FaithError("Choose the prayer it answers.")
            # Unticked = the default for its kind (life: particular, daily: ordinary).
            particular = True if request.form.get("particular") == "1" else None
            faith.link_answer(desire_id, day, "praise", report_id, particular)
        elif action == "unlink":
            answer_id = _int_field("answer_id")
            if answer_id is None or not faith.unlink_answer(answer_id):
                abort(404)
        elif action == "grateful":
            # The day's grateful list (daily_checkins.grateful); only that
            # column, and only if changed since the page loaded (Duet may
            # have saved it meanwhile, checkin.DUET_BOXES).
            save_checkin(day, ("grateful",))
        else:
            abort(400)
    except faith.FaithError as err:
        error = str(err)
    if _wants_json():
        return jsonify({"ok": error is None, "error": error, "id": new_id}), (400 if error else 200)
    # Plain-form fallback: back to the day (an error just means nothing saved).
    return redirect(_praise_url(day, today))


# ---------- the heart page ----------

@admin_bp.route("/faithfulness")
def faithfulness_page():
    today = local_today()
    return render_template("faithfulness.html", data=faith.journal_data(today))


def _timeline_json(desire_id, today):
    story = faith.desire_timeline(desire_id, today)
    if story is None:
        abort(404)
    for event in story["events"]:
        event["icon"] = TIMELINE_ICONS.get(event["source"], "•")
        endpoint = {"morning": "admin.checkin_prayer", "evening": "admin.checkin_prayer",
                    "devotion": "admin.checkin_devotion",
                    "grateful": "admin.praise_page", "praise": "admin.praise_page"}.get(event["source"])
        event["url"] = url_for(endpoint, date=event["date"]) if endpoint else None
    return story


@admin_bp.route("/faithfulness/desire/<int:desire_id>.json")
def faithfulness_desire_json(desire_id):
    return jsonify(_timeline_json(desire_id, local_today()))


@admin_bp.route("/faithfulness/desire/<int:desire_id>", methods=["POST"])
def faithfulness_desire_update(desire_id):
    """The panel's edits. Answers with fresh page data so the scene redraws
    without a reload."""
    today = local_today()
    action = request.form.get("action")
    error = None
    try:
        if action == "update":
            kwargs = {}
            if "title" in request.form:
                kwargs["title"] = request.form["title"]
            if request.form.get("kind"):
                kwargs["kind"] = request.form["kind"]
            if request.form.get("status"):
                kwargs["status"] = request.form["status"]
            want = request.form.get("want")
            if want == "auto":
                kwargs["want_override"] = None
            elif want:
                kwargs["want_override"] = want
            if faith.update_desire(desire_id, today, **kwargs) is None:
                abort(404)
        elif action == "merge":
            keep_id = _int_field("merge_into_id")
            if keep_id is None:
                raise faith.FaithError("Choose the desire to merge into.")
            faith.merge_desires(keep_id, desire_id)
            desire_id = keep_id
        elif action == "close":
            # Glad marks it herself, in her own words (required, kept verbatim).
            day = parse_day(request.form.get("date"), today)
            faith.close_door(desire_id, day, request.form.get("words"), _int_field("redirected_to_id"))
        elif action == "closed_words":
            faith.set_closed_words(desire_id, request.form.get("words"))
        elif action == "redirect":
            # "Set where it led" picker; an empty choice is Clear.
            faith.set_redirect(desire_id, _int_field("redirected_to_id"))
        elif action == "unlink":
            answer_id = _int_field("answer_id")
            if answer_id is None or not faith.unlink_answer(answer_id):
                abort(404)
        else:
            abort(400)
    except faith.FaithError as err:
        error = str(err)
    if not _wants_json():
        return redirect(url_for("admin.faithfulness_page"))
    if error:
        return jsonify({"ok": False, "error": error}), 400
    return jsonify({"ok": True, "data": faith.journal_data(today), "desire": _timeline_json(desire_id, today)})
