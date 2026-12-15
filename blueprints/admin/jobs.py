"""Job search: Glad's private application tracker (/gc-admin/jobs).
The same table Claude reads and writes through the connector's job tools
(services/mcp_server.py); all data access is in services/jobs.py.

Each role has its own page (/jobs/<id>) holding Claude's prep: the posting,
fit notes, cover letter, tailored resume link and answers to open questions.
Glad applies on the company's own page herself, then taps Applied. (The
separate apply queue was folded in here, Dec 2026; its old links redirect.)"""
from urllib.parse import quote

from flask import abort, redirect, render_template, request, url_for

from services import jobs

from . import admin_bp
from .checkin import local_today

# The details form (not the prep text, which is edited on the role's page).
FORM_FIELDS = ["company", "role", "location", "pay_min", "pay_max", "fit", "status", "applied_on", "posted_on",
               "next_step", "job_url", "resume", "source", "job_description", "fit_notes"]


def _form_data():
    """Form -> dict for jobs.clean(). Empty boxes clear the field."""
    return {name: request.form.get(name, "") for name in FORM_FIELDS}


def _list_url(status=None):
    return url_for("admin.jobs_index", status=status) if status else url_for("admin.jobs_index")


def _row_or_404(job_id):
    row = jobs.get_application(job_id)
    if not row:
        abort(404)
    return row


def link_or_none(value):
    """Only http(s) values become links, never javascript: etc."""
    value = (value or "").strip()
    return value if value.lower().startswith(("https://", "http://")) else None


def claude_tailor_url(row):
    """A new Claude chat, pre-filled, asking it to tailor this role."""
    prompt = (f"Please tailor my application for {row['company']} – {row['role']} (job #{row['id']}) with the "
              f"Glad.Codes connector: read it with list_applications (id {row['id']}), save the tailored resume to "
              f"my resume folder, and update the role with the cover letter, resume link and suggested answers to "
              f"its open questions (like 'Why this company?').")
    return "https://claude.ai/new?q=" + quote(prompt, safe="")


def _render_list(import_result=None, error=None):
    status = request.args.get("status")
    if status not in jobs.STATUSES:
        status = None
    source = request.args.get("source") or None
    posted = request.args.get("posted")
    posted = posted if posted in jobs.POSTED_WITHIN else None
    counts = jobs.status_counts()
    rows = jobs.list_applications(status=status, source=source,
                                  posted_days=jobs.POSTED_WITHIN.get(posted), today=local_today())
    return render_template("jobs.html", rows=rows, counts=counts, total=sum(counts.values()), status=status,
                           statuses=jobs.STATUSES, status_keys=jobs.STATUS_KEYS, sources=jobs.sources(),
                           source=source, posted=posted, import_result=import_result, error=error)


@admin_bp.route("/jobs")
def jobs_index():
    return _render_list()


def _render_view(row, notice=None, error=None, confirm_applied=False):
    return render_template("jobs_view.html", row=row, answers=jobs.answers_of(row), resume_link=link_or_none(row.get("resume")),
                           status_keys=jobs.STATUS_KEYS, notice=notice, error=error, confirm_applied=confirm_applied)


@admin_bp.route("/jobs/<int:job_id>", methods=["GET", "POST"])
def jobs_view(job_id):
    """The role's page. POST saves the cover letter and the answers (each
    question, Claude's suggestion and what Glad actually sent)."""
    row = _row_or_404(job_id)
    if request.method == "GET":
        return _render_view(row)
    questions = request.form.getlist("question")
    suggested = request.form.getlist("answer")
    sent = request.form.getlist("sent")
    suggested += [""] * (len(questions) - len(suggested))
    sent += [""] * (len(questions) - len(sent))
    data = {"cover_letter": request.form.get("cover_letter", ""),
            "answers": [{"question": q, "answer": a, "sent": s}
                        for q, a, s in zip(questions, suggested, sent) if q.strip()]}
    try:
        jobs.update_application(job_id, data, local_today())
    except jobs.JobError as err:
        return _render_view(row, error=str(err))
    return _render_view(jobs.get_application(job_id), notice="Saved.")


@admin_bp.route("/jobs/<int:job_id>/applied", methods=["POST"])
def jobs_applied(job_id):
    """Applied asks once first (a mistaken tap once marked a role applied)."""
    row = _row_or_404(job_id)
    if request.form.get("confirm") != "yes":
        return _render_view(row, confirm_applied=True)
    jobs.mark_applied(job_id, local_today())
    return redirect(url_for("admin.jobs_view", job_id=job_id))


@admin_bp.route("/jobs/<int:job_id>/undo-applied", methods=["POST"])
def jobs_undo_applied(job_id):
    _row_or_404(job_id)
    jobs.undo_applied(job_id, local_today())
    return redirect(url_for("admin.jobs_view", job_id=job_id))


@admin_bp.route("/jobs/<int:job_id>/tailor", methods=["POST"])
def jobs_tailor(job_id):
    """Mark the role for Claude and open a pre-filled Claude chat (the form
    opens it in a new tab). The site never calls an AI itself."""
    row = _row_or_404(job_id)
    jobs.request_tailor(job_id)
    return redirect(claude_tailor_url(row))


@admin_bp.route("/jobs/new", methods=["GET", "POST"])
def jobs_new():
    error, row = None, {"status": "To apply"}
    if request.method == "POST":
        row = _form_data()
        try:
            result = jobs.add_application(row, local_today(), allow_duplicate=request.form.get("allow_duplicate") == "1")
        except jobs.JobError as err:
            error = str(err)
        else:
            if result.get("duplicate"):
                return render_template("jobs_form.html", row=row, error=None, duplicate=result["existing"],
                                       statuses=jobs.STATUSES, job_id=None)
            return redirect(url_for("admin.jobs_view", job_id=result["id"]))
    return render_template("jobs_form.html", row=row, error=error, duplicate=None, statuses=jobs.STATUSES, job_id=None)


@admin_bp.route("/jobs/<int:job_id>/edit", methods=["GET", "POST"])
def jobs_edit(job_id):
    row = _row_or_404(job_id)
    error = None
    if request.method == "POST":
        data = _form_data()
        try:
            jobs.update_application(job_id, data, local_today())
        except jobs.JobError as err:
            error, row = str(err), {**row, **data}
        else:
            return redirect(url_for("admin.jobs_view", job_id=job_id))
    return render_template("jobs_form.html", row=row, error=error, duplicate=None, statuses=jobs.STATUSES, job_id=job_id)


@admin_bp.route("/jobs/<int:job_id>/status", methods=["POST"])
def jobs_status(job_id):
    """The status dropdown on each row of the list."""
    try:
        if jobs.update_application(job_id, {"status": request.form.get("status", "")}, local_today()) is None:
            abort(404)
    except jobs.JobError:
        abort(400)
    return redirect(_list_url(request.form.get("filter") or None))


@admin_bp.route("/jobs/<int:job_id>/delete", methods=["POST"])
def jobs_delete(job_id):
    jobs.delete_application(job_id)
    return redirect(_list_url())


@admin_bp.route("/jobs/queue")
def jobs_queue_moved():
    """The apply queue was folded into Applications."""
    return redirect(_list_url())


@admin_bp.route("/jobs/queue/<int:draft_id>")
def jobs_draft_moved(draft_id):
    job_id = jobs.application_for_draft(draft_id)
    return redirect(url_for("admin.jobs_view", job_id=job_id) if job_id else _list_url())


@admin_bp.route("/jobs/import", methods=["POST"])
def jobs_import():
    """Upload the old tracker's applications.json. Read in memory only
    (size-checked first), never written to disk."""
    upload = request.files.get("file")
    error = result = None
    if not upload or not upload.filename:
        error = "Choose a .json file first."
    elif not upload.filename.lower().endswith(".json"):
        error = "That isn't a .json file."
    else:
        raw = upload.stream.read(jobs.MAX_IMPORT_BYTES + 1)
        try:
            result = jobs.import_json(raw)
        except jobs.JobError as err:
            error = str(err)
    return _render_list(import_result=result, error=error)
