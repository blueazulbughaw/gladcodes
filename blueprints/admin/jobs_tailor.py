"""Tailor resume on the site (services/tailor.py): the Resume sources page
(/jobs/sources: master resume, bank, About me), the Google Drive sign-in
(/google/connect, /google/callback, /google/disconnect; its card is on the
Connectors page) and the tailoring run itself.

A press on Tailor resume only marks the role requested; the role page then
starts the run with a fetch and checks its progress, so a slow Claude call
or a dropped connection never leaves the page hanging: the run finishes and
saves on the server either way."""
import secrets

from flask import abort, current_app, jsonify, make_response, redirect, render_template, request, url_for

from services import google_drive, jobs, resume_sources, tailor

from . import admin_bp
from .checkin import local_today

STATE_COOKIE = "gc_google_state"


def _redirect_uri():
    return current_app.config["PUBLIC_SITE_URL"].rstrip("/") + url_for("admin.google_callback")


# --- Resume sources ---------------------------------------------------------------

@admin_bp.route("/jobs/sources", methods=["GET", "POST"])
def jobs_sources():
    notice = error = None
    if request.method == "POST":
        try:
            if request.form.get("action") == "master":
                upload = request.files.get("master")
                if not upload or not upload.filename:
                    raise resume_sources.SourceError("Choose your master resume (.docx) first.")
                if not upload.filename.lower().endswith(".docx"):
                    raise resume_sources.SourceError("That isn't a Word (.docx) file.")
                resume_sources.save_master(upload.filename, upload.stream.read(resume_sources.MAX_DOCX_BYTES + 1))
                notice = "Master resume saved."
            else:
                resume_sources.save_text(request.form.get("bank"), request.form.get("about_me"),
                                         request.form.get("career_history"))
                notice = "Saved."
        except resume_sources.SourceError as err:
            error = str(err)
    sources = resume_sources.get()
    return render_template("jobs_sources.html", sources=sources,
                           master_text=resume_sources.master_text(sources.get("master_docx")),
                           notice=notice, error=error)


# --- Google Drive sign-in -------------------------------------------------------

@admin_bp.route("/google/connect")
def google_connect():
    if not google_drive.configured():
        abort(404)
    state = secrets.token_urlsafe(24)
    response = make_response(redirect(google_drive.auth_url(_redirect_uri(), state)))
    response.set_cookie(STATE_COOKIE, state, httponly=True, secure=not current_app.debug, samesite="Lax",
                        max_age=600, path="/gc-admin/google")
    return response


@admin_bp.route("/google/callback")
def google_callback():
    expected = request.cookies.get(STATE_COOKIE) or ""
    state, code = request.args.get("state") or "", request.args.get("code")
    target = url_for("admin.connectors", google="error", _anchor="google")
    if code and expected and secrets.compare_digest(state, expected):
        try:
            google_drive.finish_connect(code, _redirect_uri())
            target = url_for("admin.connectors", google="connected", _anchor="google")
        except google_drive.DriveError:
            pass
    response = make_response(redirect(target))
    response.delete_cookie(STATE_COOKIE, path="/gc-admin/google")
    return response


@admin_bp.route("/google/disconnect", methods=["POST"])
def google_disconnect():
    google_drive.disconnect()
    return redirect(url_for("admin.connectors", _anchor="google"))


# --- Tailoring --------------------------------------------------------------------

def _row_or_404(job_id):
    row = jobs.get_application(job_id)
    if not row:
        abort(404)
    return row


@admin_bp.route("/jobs/<int:job_id>/tailor", methods=["POST"])
def jobs_tailor(job_id):
    """The Tailor resume button: mark it requested, back to the role page,
    which starts the run."""
    row = _row_or_404(job_id)
    tailor.start(job_id)
    if not tailor.runs_on_site():  # no API key: a Claude chat on her plan does it now
        return redirect(jobs.chat_url(row, "tailor"))
    return redirect(url_for("admin.jobs_view", job_id=job_id))


@admin_bp.route("/jobs/<int:job_id>/cover", methods=["POST"])
def jobs_cover(job_id):
    """Write cover letter: marks it requested and opens a Claude chat (the
    form posts to a new tab) that writes it now. Cover letters are on
    demand, so none are written unless she asks."""
    row = _row_or_404(job_id)
    jobs.request_cover(job_id)
    return redirect(jobs.chat_url(row, "cover"))


@admin_bp.route("/jobs/<int:job_id>/tailor/run", methods=["POST"])
def jobs_tailor_run(job_id):
    _row_or_404(job_id)
    try:
        result = tailor.run(job_id, local_today())
    except tailor.TailorError as err:
        return jsonify(state="error", error=str(err))
    return jsonify(state={"busy": "running", "queued": "queued"}.get(result, "done"))


@admin_bp.route("/jobs/<int:job_id>/tailor/status")
def jobs_tailor_status(job_id):
    row = _row_or_404(job_id)
    return jsonify(state=tailor.state(row), error=row.get("tailor_error"))
