"""Job search: Glad's private application tracker (/gc-admin/jobs).
The same table Claude reads and writes through the connector's job tools
(services/mcp_server.py); all data access is in services/jobs.py."""
from flask import abort, redirect, render_template, request, url_for

from services import job_drafts, jobs

from . import admin_bp
from .checkin import local_today
from .job_queue import claude_tailor_url

FORM_FIELDS = [name for name in jobs.FIELDS if name != "last_update"]


def _form_data():
    """Form -> dict for jobs.clean(). Empty boxes clear the field."""
    return {name: request.form.get(name, "") for name in FORM_FIELDS}


def _list_url(status=None):
    return url_for("admin.jobs_index", status=status) if status else url_for("admin.jobs_index")


@admin_bp.route("/jobs")
def jobs_index():
    status = request.args.get("status")
    if status not in jobs.STATUSES:
        status = None
    counts = jobs.status_counts()
    return render_template(
        "jobs.html",
        rows=jobs.list_applications(status=status),
        counts=counts,
        total=sum(counts.values()),
        status=status,
        statuses=jobs.STATUSES,
        status_keys=jobs.STATUS_KEYS,
        drafts=job_drafts.draft_ids_by_application(),
        import_result=None,
        error=None,
    )


@admin_bp.route("/jobs/<int:job_id>/tailor", methods=["POST"])
def jobs_tailor(job_id):
    """Tailor from an Applications row: reuse or start its draft, mark it
    for Claude, and open a pre-filled Claude chat (in a new tab)."""
    row = jobs.get_application(job_id)
    if not row:
        abort(404)
    draft_id = job_drafts.tailor_for_application(row)
    return redirect(claude_tailor_url(draft_id, row["company"], row["role"]))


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
            return redirect(_list_url())
    return render_template("jobs_form.html", row=row, error=error, duplicate=None, statuses=jobs.STATUSES, job_id=None)


@admin_bp.route("/jobs/<int:job_id>", methods=["GET", "POST"])
def jobs_edit(job_id):
    row = jobs.get_application(job_id)
    if not row:
        abort(404)
    error = None
    if request.method == "POST":
        data = _form_data()
        try:
            jobs.update_application(job_id, data, local_today())
        except jobs.JobError as err:
            error, row = str(err), {**row, **data}
        else:
            return redirect(_list_url())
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
    counts = jobs.status_counts()
    return render_template(
        "jobs.html",
        rows=jobs.list_applications(),
        counts=counts,
        total=sum(counts.values()),
        status=None,
        statuses=jobs.STATUSES,
        status_keys=jobs.STATUS_KEYS,
        drafts=job_drafts.draft_ids_by_application(),
        import_result=result,
        error=error,
    )
