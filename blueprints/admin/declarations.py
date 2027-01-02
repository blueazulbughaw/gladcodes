"""Declarations page (Faith → Declarations, by request Jan 2027): Glad's own
list, "Speaking life over my circumstances", 3 a day. Add, edit, reorder and
remove here; reading and ticking happens on My dashboard's Today. Plain form
POSTs (work with no JS; routes.csrf_protect checks the token). Data access is
services/declarations.py. Private; never log the text.
"""
from flask import abort, redirect, render_template, request, url_for

from services import declarations

from . import admin_bp
from .checkin import local_today

STEPS = {"up": -1, "down": 1}


def _page(error=None, draft=None, status=200):
    rows = declarations.all_rows()
    return render_template(
        "declarations.html", rows=rows, error=error, draft=draft or {}, title=declarations.TITLE,
        today_ids={r["id"] for r in declarations.for_day(local_today(), rows)}, per_day=declarations.PER_DAY,
        limits={"body": declarations.BODY_MAX, "ref": declarations.REF_MAX}), status


@admin_bp.route("/declarations", methods=["GET", "POST"])
def declarations_page():
    if request.method == "GET":
        return _page()
    action = request.form.get("action")
    body, ref = request.form.get("body", ""), request.form.get("verse_ref", "")
    row_id = request.form.get("id", type=int)
    if action != "add" and row_id is None:
        abort(400)
    try:
        if action == "add":
            declarations.add(body, ref)
        elif action == "save":
            declarations.update(row_id, body, ref)
        elif action in STEPS:
            declarations.move(row_id, STEPS[action])
        elif action == "remove":
            declarations.delete(row_id)
        else:
            abort(400)
    except declarations.DeclarationError as e:
        return _page(error=str(e), draft={"id": row_id, "body": body, "verse_ref": ref}, status=400)
    anchor = f"d-{row_id}" if action == "save" or action in STEPS else None
    return redirect(url_for("admin.declarations_page", _anchor=anchor))
