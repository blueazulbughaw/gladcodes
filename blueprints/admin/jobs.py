"""Job search: Glad's private application tracker (/gc-admin/jobs).
The same table Claude reads and writes through the connector's job tools
(services/mcp_server.py); all data access is in services/jobs.py.

Two lists over one table: Job leads (/jobs/leads, status To apply, roles
found today in their own section) and Applications (/jobs, Applied and
after). Each role has its own page (/jobs/<id>) with Claude's prep: the
posting, fit notes, cover letter, the tailored resume (previewed from
Drive) and answers to open questions. Glad applies on the company's own
page, then taps Mark as applied, which moves the role to Applications. Skip
on a lead moves it there too, into its own Skipped section; rejected roles
have their own section as well."""
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from flask import abort, redirect, render_template, request, url_for

from services import jobs, tailor

from . import admin_bp
from . import checkin
from .checkin import local_today

# The details form (not the prep text, which is edited on the role's page).
FORM_FIELDS = ["company", "role", "location", "pay_min", "pay_max", "fit", "status", "applied_on", "posted_on",
               "next_step", "job_url", "resume", "source", "job_description", "fit_notes"]


def _form_data():
    """Form -> dict for jobs.clean(). Empty boxes clear the field."""
    return {name: request.form.get(name, "") for name in FORM_FIELDS}


def _list_url(status=None, sort=None, direction=None):
    """Roles still to apply to live on Job leads; the rest on Applications
    (keeping its column sort, if one was picked)."""
    if status == jobs.LEAD_STATUS:
        return url_for("admin.jobs_leads")
    sort, direction = jobs.sort_order(sort, direction)
    args = {k: v for k, v in (("status", status), ("sort", sort), ("dir", direction)) if v}
    return url_for("admin.jobs_index", **args)


def _list_name(row):
    """Which nav item a role's pages light up."""
    return "leads" if (row or {}).get("status") == jobs.LEAD_STATUS else "applications"


def _row_or_404(job_id):
    row = jobs.get_application(job_id)
    if not row:
        abort(404)
    return row


def link_or_none(value):
    """Only http(s) values become links, never javascript: etc."""
    value = (value or "").strip()
    return value if value.lower().startswith(("https://", "http://")) else None


_DRIVE_ID = re.compile(r"(?:/d/|[?&]id=)([A-Za-z0-9_-]{10,})")


def drive_links(link):
    """A Google Drive / Docs link -> (embeddable preview, download) URLs,
    or (None, None) for anything else."""
    if not link or link.count("/") < 3:
        return None, None
    host = link.split("/")[2].lower()
    match = _DRIVE_ID.search(link)
    if host not in ("drive.google.com", "docs.google.com") or not match:
        return None, None
    file_id = match.group(1)
    if host == "docs.google.com" and "/document/" in link:
        base = f"https://docs.google.com/document/d/{file_id}"
        return base + "/preview", base + "/export?format=docx"
    return (f"https://drive.google.com/file/d/{file_id}/preview",
            f"https://drive.google.com/uc?export=download&id={file_id}")


def _filters():
    source = request.args.get("source") or None
    posted = request.args.get("posted")
    posted = posted if posted in jobs.POSTED_WITHIN else None
    return source, posted


def found_on(created_at):
    """The local day a role was added (created_at is stored in UTC)."""
    if not created_at:
        return None
    return created_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(checkin.local_tz_name())).date()


def _render_list(import_result=None, error=None):
    """Applications: roles Glad has applied to (Applied and after), with
    skipped and rejected ones in their own sections below. Picking a status
    shows just that one."""
    status = request.args.get("status")
    if status not in jobs.APPLIED_STATUSES:
        status = None
    source, posted = _filters()
    sort, direction = jobs.sort_order(request.args.get("sort"), request.args.get("dir"))
    counts = jobs.status_counts()
    rows = jobs.list_applications(status=status, source=source, posted_days=jobs.POSTED_WITHIN.get(posted),
                                  today=local_today(), applied_only=True, sort=sort, direction=direction)
    sections = []
    if not status:
        sections = [(s, [r for r in rows if r["status"] == s]) for s in jobs.SECTION_STATUSES]
        rows = [r for r in rows if r["status"] not in jobs.SECTION_STATUSES]
    return render_template("jobs.html", rows=rows, sections=sections, counts=counts, status=status, statuses=jobs.APPLIED_STATUSES,
                           total=sum(counts[s] for s in jobs.APPLIED_STATUSES), status_keys=jobs.STATUS_KEYS,
                           sources=jobs.sources(), source=source, posted=posted, sort=sort, direction=direction,
                           sort_defaults={k: v[1] for k, v in jobs.SORTS.items()},
                           import_result=import_result, error=error)


@admin_bp.route("/jobs")
def jobs_index():
    if request.args.get("status") == jobs.LEAD_STATUS:  # old links
        return redirect(url_for("admin.jobs_leads"))
    return _render_list()


@admin_bp.route("/jobs/leads")
def jobs_leads():
    """Job leads: roles Claude found that Glad hasn't applied to yet, with
    the ones found today in their own section at the top. Filters: job
    board, posted, fit score and date found."""
    source, posted = _filters()
    fit, found = _lead_filters(request.args)
    today = local_today()
    kwargs = {"fit_range": jobs.FIT_FILTERS[fit]} if fit else {}
    rows = jobs.list_applications(status=jobs.LEAD_STATUS, source=source, posted_days=jobs.POSTED_WITHIN.get(posted),
                                  today=today, newest_found=True, **kwargs)
    for r in rows:
        r["found_on"] = found_on(r.get("created_at"))
    if found:
        since = today - timedelta(days=jobs.FOUND_WITHIN[found])
        rows = [r for r in rows if r["found_on"] and r["found_on"] >= since]
    found_today = [r for r in rows if r["found_on"] == today]
    earlier = [r for r in rows if r["found_on"] != today]
    skipped_id = request.args.get("skipped", type=int)
    skipped = jobs.get_application(skipped_id) if skipped_id else None
    if skipped and skipped["status"] != jobs.SKIPPED_STATUS:
        skipped = None
    return render_template("jobs_leads.html", skipped=skipped, found_today=found_today, earlier=earlier, total=len(rows),
                           sources=jobs.sources(), source=source, posted=posted, fit=fit, found=found, today=today,
                           search=jobs.manual_search_state(), search_wait=request.args.get("search") == "wait",
                           email_search_url=jobs.EMAIL_SEARCH_URL,
                           backup_search_url=jobs.BACKUP_SEARCH_URL)


def _lead_filters(values):
    """Fit and Found filters (Job leads), only whitelisted keys."""
    fit = values.get("fit")
    found = values.get("found")
    return (fit if fit in jobs.FIT_FILTERS else None), (found if found in jobs.FOUND_WITHIN else None)


def _leads_url(**extra):
    """Job leads, keeping the filters the form was sent with."""
    posted = request.form.get("posted")
    fit, found = _lead_filters(request.form)
    return url_for("admin.jobs_leads", source=request.form.get("source") or None,
                   posted=posted if posted in jobs.POSTED_WITHIN else None, fit=fit, found=found, **extra)


@admin_bp.route("/jobs/<int:job_id>/skip", methods=["POST"])
def jobs_skip(job_id):
    """Skip a lead: moves it to Skipped on Applications. Job leads then
    offers Undo, in case it was a mistaken tap."""
    _row_or_404(job_id)
    done = jobs.skip_lead(job_id, local_today())
    return redirect(_leads_url(skipped=job_id if done else None))


@admin_bp.route("/jobs/<int:job_id>/unskip", methods=["POST"])
def jobs_unskip(job_id):
    _row_or_404(job_id)
    jobs.undo_skip(job_id, local_today())
    return redirect(_leads_url())


@admin_bp.route("/jobs/leads/search", methods=["POST"])
def jobs_manual_search():
    """Manual Search (Job leads): once every 8 hours. Records the request and
    opens a Claude chat that runs the search on Glad's plan (the form posts to
    a new tab). Too soon = back to Job leads, which says when it's next free."""
    if jobs.request_manual_search():
        return redirect(jobs.SEARCH_URL)
    return redirect(url_for("admin.jobs_leads", search="wait"))


def _render_view(row, notice=None, error=None, confirm_applied=False):
    resume_link = link_or_none(row.get("resume"))
    preview, download = drive_links(resume_link)
    return render_template("jobs_view.html", row=row, answers=jobs.answers_of(row), resume_link=resume_link,
                           contacts=jobs.contacts_of(row),
                           fit_sections=jobs.fit_sections(row.get("fit_notes")),
                           resume_preview=preview, resume_download=download or resume_link,
                           status_keys=jobs.STATUS_KEYS, notice=notice, error=error, confirm_applied=confirm_applied,
                           job_page_list=_list_name(row), tailor_state=tailor.state(row),
                           tailor_on_site=tailor.runs_on_site(),
                           tailor_missing=tailor.missing_setup())


@admin_bp.route("/jobs/<int:job_id>", methods=["GET", "POST"])
def jobs_view(job_id):
    """The role's page. POST saves the cover letter, the answers (each
    question, Claude's suggestion and what Glad actually sent) and any edits
    to the hiring-contact drafts."""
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
    # Glad can tweak an outreach draft before copying it; the rest of each
    # hiring contact is Claude's and stays as it is.
    contacts = jobs.contacts_of(row)
    if contacts:
        for number, contact in enumerate(contacts, start=1):
            key = f"contact_draft_{number}"
            if key in request.form:
                contact["draft"] = request.form[key]
        data["hiring_contacts"] = contacts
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


@admin_bp.route("/jobs/new", methods=["GET", "POST"])
def jobs_new():
    status = request.args.get("status")
    error, row = None, {"status": status if status in jobs.STATUSES else jobs.LEAD_STATUS}
    if request.method == "POST":
        row = _form_data()
        try:
            result = jobs.add_application(row, local_today(), allow_duplicate=request.form.get("allow_duplicate") == "1")
        except jobs.JobError as err:
            error = str(err)
        else:
            if result.get("duplicate"):
                return render_template("jobs_form.html", row=row, error=None, duplicate=result["existing"],
                                       statuses=jobs.STATUSES, job_id=None, job_page_list=_list_name(row))
            return redirect(url_for("admin.jobs_view", job_id=result["id"]))
    return render_template("jobs_form.html", row=row, error=error, duplicate=None, statuses=jobs.STATUSES, job_id=None, job_page_list=_list_name(row))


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
    return render_template("jobs_form.html", row=row, error=error, duplicate=None, statuses=jobs.STATUSES, job_id=job_id, job_page_list=_list_name(row))


@admin_bp.route("/jobs/<int:job_id>/status", methods=["POST"])
def jobs_status(job_id):
    """The status dropdown on each row of the list."""
    try:
        if jobs.update_application(job_id, {"status": request.form.get("status", "")}, local_today()) is None:
            abort(404)
    except jobs.JobError:
        abort(400)
    if request.form.get("back") == "leads":
        return redirect(url_for("admin.jobs_leads"))
    return redirect(_list_url(request.form.get("filter") or None, request.form.get("sort"), request.form.get("dir")))


@admin_bp.route("/jobs/<int:job_id>/delete", methods=["POST"])
def jobs_delete(job_id):
    row = jobs.get_application(job_id)
    jobs.delete_application(job_id)
    return redirect(_list_url(jobs.LEAD_STATUS if row and row["status"] == jobs.LEAD_STATUS else None))


@admin_bp.route("/jobs/queue")
def jobs_queue_moved():
    """The old apply queue is Job leads now."""
    return redirect(url_for("admin.jobs_leads"))


@admin_bp.route("/jobs/queue/<int:draft_id>")
def jobs_draft_moved(draft_id):
    job_id = jobs.application_for_draft(draft_id)
    return redirect(url_for("admin.jobs_view", job_id=job_id) if job_id else url_for("admin.jobs_leads"))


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
