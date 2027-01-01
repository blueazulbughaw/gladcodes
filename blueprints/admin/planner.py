"""2027 Planner (/gc-admin/planner, by request Dec 2026). The page shows the
planner file Glad uploaded (services/planner.py keeps it in the DB, never in
this public repo) inside a shadow root, styled in the site's colours by
static/css/planner-theme.css; static/js/planner-host.js gives it what the
Claude artifact used to give it: saving ticks and edits, and the job tracker.
Its tasks come from planner_tasks once the page has sent them (services/planner.py)."""
import json

from flask import Response, jsonify, redirect, render_template, request, url_for

from services import planner

from . import admin_bp

PLANNER_YEAR = 2027


@admin_bp.route("/planner")
def planner_page(error=None, status=200):
    row = planner.get_file()
    return render_template("planner.html", has_file=bool(row),
                           updated_at=row["updated_at"] if row else None, error=error), status


@admin_bp.route("/planner/file")
def planner_file():
    row = planner.get_file()
    if not row:
        return Response("", status=404)
    # Plain text: the host script parses it; the browser never renders it as a page.
    response = Response(row["body"], mimetype="text/plain")
    response.headers["Cache-Control"] = "no-store"
    return response


@admin_bp.route("/planner/file", methods=["POST"])
def planner_upload():
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return planner_page(error="Choose the planner's .html file first.", status=400)
    if not upload.filename.lower().endswith((".html", ".htm")):
        return planner_page(error="That isn't an .html file.", status=400)
    try:
        # Read in memory only, never written to disk.
        planner.save_file(upload.stream.read(planner.MAX_FILE_BYTES + 1))
    except planner.PlannerError as e:
        return planner_page(error=str(e), status=400)
    # The next open sends the new file's tasks; edits and ticks are kept.
    planner.clear_tasks()
    return redirect(url_for("admin.planner_page"))


@admin_bp.route("/planner/state")
def planner_state():
    response = jsonify({
        "docs": planner.merged_docs(PLANNER_YEAR),
        "applied": planner.applied_by_day(PLANNER_YEAR),
    })
    response.headers["Cache-Control"] = "no-store"
    return response


@admin_bp.route("/planner/state/<key>", methods=["POST"])
def planner_save(key):
    try:
        planner.save_doc(key, json.loads(request.form.get("data") or "null"))
    except (planner.PlannerError, ValueError):
        return jsonify({"ok": False}), 400
    return jsonify({"ok": True})


@admin_bp.route("/planner/tasks")
def planner_tasks():
    """The year's tasks, or an empty list when the page should send them."""
    response = jsonify({"tasks": planner.load_tasks()})
    response.headers["Cache-Control"] = "no-store"
    return response


@admin_bp.route("/planner/tasks", methods=["POST"])
def planner_tasks_import():
    """The planner file's own year of tasks, sent once by planner-host.js
    (as a file part: it is bigger than a form field may be)."""
    upload = request.files.get("data")
    try:
        raw = upload.stream.read(planner.MAX_FILE_BYTES + 1) if upload else b""
        if not raw or len(raw) > planner.MAX_FILE_BYTES:
            raise planner.PlannerError("bad size")
        count = planner.import_tasks(json.loads(raw.decode("utf-8")))
    except (planner.PlannerError, ValueError):
        return jsonify({"ok": False}), 400
    return jsonify({"ok": True, "count": count})


@admin_bp.route("/planner/tick", methods=["POST"])
def planner_tick():
    """Tick or untick a task from Today (the same tick the planner shows)."""
    by_script = request.headers.get("X-Requested-With") == "fetch"
    try:
        planner.set_tick(request.form.get("id") or "", request.form.get("done") == "1")
    except planner.PlannerError:
        return (jsonify({"ok": False}), 400) if by_script else redirect(url_for("admin.personal_dashboard"))
    return jsonify({"ok": True}) if by_script else redirect(url_for("admin.personal_dashboard"))
