"""2027 Planner (/gc-admin/planner, by request Dec 2026). The page shows the
planner file Glad uploaded (services/planner.py keeps it in the DB, never in
this public repo) inside a shadow root, styled in the site's colours by
static/css/planner-theme.css; static/js/planner-host.js gives it what the
Claude artifact used to give it: saving ticks and edits, and the job tracker."""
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
