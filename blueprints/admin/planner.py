"""The yearly Planner (/gc-admin/planner?year=, by request Dec 2026; per year
and part of the site since Jan 2027). static/js/planner.js draws it in the
admin with the site's own look. A year's words live in the DB (planner_files
"content"), its tasks in planner_tasks, ticks, edits and answers in
planner_state, goals and repeating tasks in services/planner_goals.py, never
in this public repo. The first open of a year moves the words out of that
year's uploaded file once (static/js/planner-import.js). ?classic=1 still
shows the old file (planner-host.js) as a way back; both share saved state."""
import json

from flask import Response, jsonify, redirect, render_template, request, url_for

from services import day_summaries, planner, planner_goals, shoot_plans

from . import admin_bp
from .checkin import local_today


def _year():
    """The year in the link, else this year."""
    return planner.clean_year(request.args.get("year"), max(planner.FIRST_YEAR, local_today().year))


def _no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@admin_bp.route("/planner")
def planner_page(error=None, status=200):
    year = _year()
    row = planner.get_file(year)
    has_content = planner.get_content(year) is not None
    info = planner.year_info(year)
    classic = bool(row) and request.args.get("classic") == "1"
    return render_template("planner.html", year=year, first_year=planner.FIRST_YEAR, last_year=planner.LAST_YEAR,
                           has_file=bool(row), has_content=has_content, updated_at=row["updated_at"] if row else None,
                           classic=classic, live=(has_content or bool(row)) and not classic,
                           week2=info["week2_start"].isoformat(),
                           job_start=info["job_start"].isoformat() if info["job_start"] else "",
                           goal_titles=[g["title"] for g in planner_goals.goals(year)],
                           saved=request.args.get("saved") == "goals", error=error), status


@admin_bp.route("/planner/file")
def planner_file():
    row = planner.get_file(_year())
    if not row:
        return Response("", status=404)
    # Plain text: the host script parses it; the browser never renders it as a page.
    return _no_store(Response(row["body"], mimetype="text/plain"))


@admin_bp.route("/planner/file", methods=["POST"])
def planner_upload():
    year = _year()
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return planner_page(error="Choose the planner's .html file first.", status=400)
    if not upload.filename.lower().endswith((".html", ".htm")):
        return planner_page(error="That isn't an .html file.", status=400)
    try:
        # Read in memory only, never written to disk.
        planner.save_file(upload.stream.read(planner.MAX_FILE_BYTES + 1), year)
    except planner.PlannerError as e:
        return planner_page(error=str(e), status=400)
    # The next open moves the new file's words and tasks; edits and ticks are kept.
    planner.clear_tasks(year)
    planner.clear_content(year)
    return redirect(url_for("admin.planner_page", year=year))


@admin_bp.route("/planner/content")
def planner_content():
    year = _year()
    # Not jsonify: it sorts keys, and the order of the words (areas, tools...) is the planner's own.
    body = json.dumps({"content": planner.get_content(year), "has_file": planner.get_file(year) is not None},
                      ensure_ascii=False)
    return _no_store(Response(body, mimetype="application/json"))


@admin_bp.route("/planner/content", methods=["POST"])
def planner_content_save():
    """A year's planner words, moved out of its file once by planner-import.js
    (a file part: bigger than a form field may be)."""
    upload = request.files.get("data")
    try:
        raw = upload.stream.read(planner.MAX_FILE_BYTES + 1) if upload else b""
        if not raw or len(raw) > planner.MAX_FILE_BYTES:
            raise planner.PlannerError("bad size")
        planner.save_content(raw, _year())
    except planner.PlannerError:
        return jsonify({"ok": False}), 400
    return jsonify({"ok": True})


@admin_bp.route("/planner/setup", methods=["POST"])
def planner_setup():
    """Goals, repeating tasks and declarations from Glad's own .json file
    (private, so it's uploaded, never in the repo). The file says its year."""
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return planner_page(error="Choose the goals .json file first.", status=400)
    try:
        saved = planner_goals.save_setup(upload.stream.read(planner_goals.MAX_SETUP_BYTES + 1))
    except planner.PlannerError as e:
        return planner_page(error=str(e), status=400)
    return redirect(url_for("admin.planner_page", year=saved["year"], saved="goals"))


@admin_bp.route("/planner/next-year", methods=["POST"])
def planner_next_year():
    """Start the next year with this one's goals and repeating tasks."""
    year = _year()
    if year >= planner.LAST_YEAR:
        return planner_page(error="There's no next year to set up.", status=400)
    planner_goals.copy_year(year, year + 1)
    return redirect(url_for("admin.planner_page", year=year + 1))


@admin_bp.route("/planner/state")
def planner_state():
    year = _year()
    # summaries: Today's summary tab (newest first), saved by Duet through the connector.
    return _no_store(jsonify({"docs": planner.merged_docs(year), "applied": planner.applied_by_day(year),
                              "summaries": day_summaries.for_year(year)}))


@admin_bp.route("/planner/state/<key>", methods=["POST"])
def planner_save(key):
    try:
        planner.save_doc(key, json.loads(request.form.get("data") or "null"), _year())
    except (planner.PlannerError, ValueError):
        return jsonify({"ok": False}), 400
    return jsonify({"ok": True})


@admin_bp.route("/planner/tasks")
def planner_tasks():
    """The year's tasks (an empty list when the page should send them), plus
    the goals, tags and repeating tasks added to the file."""
    year = _year()
    goals = planner_goals.goals(year)
    return _no_store(jsonify({"year": year, "tasks": planner.load_tasks(year), "extra": planner_goals.extras(year),
                              "goals": goals, "areas": planner_goals.areas(goals),
                              "shoot": shoot_plans.plans_for(year)}))


@admin_bp.route("/planner/tasks", methods=["POST"])
def planner_tasks_import():
    """The planner file's own year of tasks, sent once by planner-host.js
    (as a file part: it is bigger than a form field may be)."""
    upload = request.files.get("data")
    try:
        raw = upload.stream.read(planner.MAX_FILE_BYTES + 1) if upload else b""
        if not raw or len(raw) > planner.MAX_FILE_BYTES:
            raise planner.PlannerError("bad size")
        count = planner.import_tasks(json.loads(raw.decode("utf-8")), _year())
    except (planner.PlannerError, ValueError):
        return jsonify({"ok": False}), 400
    return jsonify({"ok": True, "count": count})


@admin_bp.route("/planner/tick", methods=["POST"])
def planner_tick():
    """Tick or untick one of today's tasks, or today's declarations, from
    Today (the same tick the planner shows)."""
    by_script = request.headers.get("X-Requested-With") == "fetch"
    try:
        planner.set_tick(request.form.get("id") or "", request.form.get("done") == "1", local_today().year)
    except planner.PlannerError:
        return (jsonify({"ok": False}), 400) if by_script else redirect(url_for("admin.personal_dashboard"))
    return jsonify({"ok": True}) if by_script else redirect(url_for("admin.personal_dashboard"))
