"""Apply queue (/gc-admin/jobs/queue): application drafts Claude prepared
for Glad to review. She edits the cover letter and answers, attaches the
tailored resume, then taps Approve (adds the role to the tracker), opens
the company's page to apply herself, and taps "I submitted" (tracker ->
Applied). Nothing is ever sent from here. Data access is in
services/job_drafts.py."""
from urllib.parse import quote

from flask import Response, abort, jsonify, redirect, render_template, request, url_for

from services import job_drafts

from . import admin_bp
from .checkin import local_today

EDIT_FIELDS = ("company", "role", "location", "fit", "job_url", "source", "resume", "fit_notes", "cover_letter")


def _queue_url(status=None):
    return url_for("admin.jobs_queue", status=status) if status else url_for("admin.jobs_queue")


def _draft_or_404(draft_id):
    row = job_drafts.get_draft(draft_id)
    if not row:
        abort(404)
    return row


def _resume_link(row):
    """Claude's tailored resume as a downloadable link (a Drive URL), or None
    when it's only a file name. Only http(s), never javascript: etc."""
    value = (row.get("resume") or "").strip()
    return value if value.lower().startswith(("https://", "http://")) else None


def _render_draft(row, error=None, notice=None, confirm_approve=False, confirm_submitted=False):
    return render_template("jobs_draft.html", row=row, answers=job_drafts.answers_of(row),
                           resume_link=_resume_link(row),
                           questions=job_drafts.questions_of(row), unanswered=len(job_drafts.unanswered(row)),
                           error=error, notice=notice, confirm_approve=confirm_approve,
                           confirm_submitted=confirm_submitted, status_keys=job_drafts.STATUS_KEYS)


def claude_tailor_url(draft_id, company, role):
    """A new Claude chat, pre-filled, asking it to tailor this draft."""
    prompt = (f"Please tailor my application for {company} – {role} (apply queue draft #{draft_id}) with the "
              f"Glad.Codes connector: read it with list_drafts (id {draft_id}), save the tailored resume to my "
              f"resume folder, and update the draft with the cover letter, suggested answers and resume link.")
    return "https://claude.ai/new?q=" + quote(prompt, safe="")


@admin_bp.route("/jobs/queue")
def jobs_queue():
    status = request.args.get("status")
    if status not in job_drafts.QUEUE_STATUSES:
        status = "To review"
    counts = job_drafts.status_counts()
    return render_template("jobs_queue.html", rows=job_drafts.list_drafts(status=status), counts=counts,
                           status=status, statuses=job_drafts.QUEUE_STATUSES, status_keys=job_drafts.STATUS_KEYS,
                           unanswered=job_drafts.unanswered)


@admin_bp.route("/jobs/queue/<int:draft_id>/tailor", methods=["POST"])
def jobs_draft_tailor(draft_id):
    """Mark the draft for Claude and open a pre-filled Claude chat (the
    form opens it in a new tab). The site never calls an AI itself."""
    row = _draft_or_404(draft_id)
    job_drafts.request_tailor(draft_id)
    return redirect(claude_tailor_url(draft_id, row["company"], row["role"]))


@admin_bp.route("/jobs/queue/<int:draft_id>", methods=["GET", "POST"])
def jobs_draft(draft_id):
    row = _draft_or_404(draft_id)
    if request.method == "GET":
        return _render_draft(row)
    questions = request.form.getlist("question")
    answers = request.form.getlist("answer")
    sent = request.form.getlist("sent")
    sent += [""] * (len(questions) - len(sent))
    data = {name: request.form.get(name, "") for name in EDIT_FIELDS}
    data["answers"] = [{"question": q, "answer": a, "sent": s} for q, a, s in zip(questions, answers, sent)
                       if q.strip()]
    try:
        job_drafts.update_draft(draft_id, data)
    except job_drafts.DraftError as err:
        return _render_draft({**row, **{k: v for k, v in data.items() if k != "answers"}}, error=str(err))
    return _render_draft(job_drafts.get_draft(draft_id), notice="Saved.")


@admin_bp.route("/jobs/queue/<int:draft_id>/questions", methods=["POST"])
def jobs_draft_questions(draft_id):
    """Glad's answers to Claude's "Questions for you" (autosaved on change;
    the Save answers button is the no-JS fallback). Each answer comes with
    its question's text, so answers are matched by question, not position."""
    _draft_or_404(draft_id)
    texts = request.form.getlist("q_text")
    replies = request.form.getlist("q_answer")
    try:
        row = job_drafts.save_question_answers(draft_id, dict(zip(texts, replies)))
    except job_drafts.DraftError as err:
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": False, "error": str(err)}), 400
        return _render_draft(_draft_or_404(draft_id), error=str(err))
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"ok": True, "unanswered": len(job_drafts.unanswered(row))})
    return _render_draft(row, notice="Answers saved. Claude reads them on the next run.")


@admin_bp.route("/jobs/queue/<int:draft_id>/resume", methods=["GET", "POST"])
def jobs_draft_resume(draft_id):
    """GET downloads the attached resume, POST attaches one (read in
    memory, size and file signature checked, stored in the DB)."""
    if request.method == "GET":
        found = job_drafts.get_resume_file(draft_id)
        if not found:
            abort(404)
        name = found["resume_file_name"]
        response = Response(bytes(found["resume_file"]), mimetype=job_drafts.mimetype_for(name))
        response.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(name)}"
        response.headers["Cache-Control"] = "private, no-store"
        return response
    row = _draft_or_404(draft_id)
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return _render_draft(row, error="Choose a .docx or .pdf file first.")
    raw = upload.stream.read(job_drafts.MAX_FILE_BYTES + 1)
    try:
        job_drafts.attach_resume(draft_id, upload.filename, raw)
    except job_drafts.DraftError as err:
        return _render_draft(row, error=str(err))
    return _render_draft(job_drafts.get_draft(draft_id), notice="Resume attached.")


@admin_bp.route("/jobs/queue/<int:draft_id>/decide", methods=["POST"])
def jobs_draft_decide(draft_id):
    row = _draft_or_404(draft_id)
    action = request.form.get("action")
    if action == "approve" and job_drafts.unanswered(row):
        return _render_draft(row, confirm_approve=True)
    if action in ("approve", "approve_anyway"):
        job_drafts.approve(draft_id, local_today())
        return redirect(url_for("admin.jobs_draft", draft_id=draft_id))
    # "I submitted" asks once more first (a mistaken tap marked one applied),
    # and a submitted draft can be undone.
    if action == "submitted":
        return _render_draft(row, confirm_submitted=True)
    if action == "submitted_confirmed":
        job_drafts.mark_submitted(draft_id, local_today())
        return redirect(_queue_url("Approved"))
    if action == "undo_submitted":
        job_drafts.undo_submitted(draft_id, local_today())
        return redirect(url_for("admin.jobs_draft", draft_id=draft_id))
    if action == "skip":
        job_drafts.skip(draft_id)
        return redirect(_queue_url())
    if action == "delete":
        job_drafts.delete_draft(draft_id)
        return redirect(_queue_url())
    abort(400)
