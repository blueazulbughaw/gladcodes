"""What Tailor resume works from: Glad's master resume (.docx, kept as the
template so the tailored copy keeps her fonts and layout), her bank of
accomplishments, and an "About me" box. All three live in the
job_resume_sources row (id 1) and are shown on /gc-admin/jobs/sources, so
she can always read exactly what the tailoring reads. Private: nothing
public reads this table.

Always in sync (Glad, Dec 15 2026): the Claude project keeps her source of
truth (the career history file, the bullet bank, her resume rules). Any
session that changes one pushes the new text here with the connector's
set_resume_source in the same turn, and Claude Code on her PC reads it back
with get_resume_sources, so every Claude works from the same facts."""
import base64
import binascii
import io

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

from database.db import execute, query_one, utc_now

MAX_DOCX_BYTES = 5 * 1024 * 1024
MAX_TEXT = 60000
MAX_HISTORY = 250000
TEXT_FIELDS = {"bank": MAX_TEXT, "about_me": MAX_TEXT, "career_history": MAX_HISTORY}
FIELDS = tuple(TEXT_FIELDS) + ("master_docx",)
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class SourceError(ValueError):
    pass


def get():
    """The one row (dict), or an empty one before anything is saved."""
    row = query_one("SELECT * FROM job_resume_sources WHERE id = 1")
    return row or {"id": 1, "master_name": None, "master_docx": None, "bank": None, "about_me": None,
                   "career_history": None, "synced_by": None, "updated_at": None}


def save_text(bank, about_me, career_history=None):
    """Glad's edits on the page (synced_by becomes "Glad, on the page")."""
    bank, about_me = (bank or "").strip(), (about_me or "").strip()
    if len(bank) > MAX_TEXT or len(about_me) > MAX_TEXT:
        raise SourceError(f"Keep each box under {MAX_TEXT:,} characters.")
    history = (career_history or "").strip()
    if len(history) > MAX_HISTORY:
        raise SourceError(f"Keep the career history under {MAX_HISTORY:,} characters.")
    execute("UPDATE job_resume_sources SET bank = %s, about_me = %s, career_history = %s, synced_by = %s, "
            "updated_at = %s WHERE id = 1",
            (bank or None, about_me or None, history or None, "Glad, on the page", utc_now()))


def set_field(field, text=None, docx_base64=None, file_name=None, synced_by=None):
    """The connector's set_resume_source: replace one source with the
    project's current version. Text fields are stored exactly as sent."""
    if field not in FIELDS:
        raise SourceError(f"field must be one of: {', '.join(FIELDS)}")
    note = (synced_by or "").strip()[:200] or None
    if field == "master_docx":
        try:
            data = base64.b64decode(docx_base64 or "", validate=True)
        except (binascii.Error, ValueError):
            raise SourceError("docx_base64 isn't valid base64.")
        check_docx(data)
        save_master(file_name, data)
        execute("UPDATE job_resume_sources SET synced_by = %s WHERE id = 1", (note,))
        return
    if not isinstance(text, str) or not text.strip():
        raise SourceError("text is required (the whole new version).")
    if len(text) > TEXT_FIELDS[field]:
        raise SourceError(f"{field} is too long (max {TEXT_FIELDS[field]:,} characters).")
    # field comes from the fixed FIELDS list above, never from free input.
    execute(f"UPDATE job_resume_sources SET {field} = %s, synced_by = %s, updated_at = %s WHERE id = 1",
            (text, note, utc_now()))


def summary(include_text=True):
    """For the connector's get_resume_sources (no file bytes)."""
    row = get()
    out = {"updated_at": row["updated_at"].isoformat() + "Z" if row.get("updated_at") else None,
           "synced_by": row.get("synced_by"), "master_name": row.get("master_name"),
           "master_resume_text": master_text(row.get("master_docx"))}
    for name in TEXT_FIELDS:
        value = row.get(name) or ""
        out[f"{name}_characters"] = len(value)
        if include_text:
            out[name] = value
    if not include_text:
        out.pop("master_resume_text")
    return out


def check_docx(data):
    """Raise SourceError unless data is a real .docx under the size limit."""
    if not data:
        raise SourceError("Choose your master resume (.docx) first.")
    if len(data) > MAX_DOCX_BYTES:
        raise SourceError("That file is over 5 MB.")
    try:
        Document(io.BytesIO(data))
    except Exception:  # python-docx raises several types for a bad file
        raise SourceError("That isn't a Word (.docx) file.")


def save_master(filename, data):
    check_docx(data)
    name = (filename or "Master resume.docx").replace("\\", "/").rsplit("/", 1)[-1][:255]
    execute("UPDATE job_resume_sources SET master_name = %s, master_docx = %s, updated_at = %s WHERE id = 1",
            (name, data, utc_now()))


def paragraphs(doc):
    """Every paragraph in the document body, tables included, in reading
    order. Indexes are stable for the same file, so Claude's edits can name
    them."""
    return [Paragraph(p, doc) for p in doc.element.body.iter(qn("w:p"))]


def numbered_text(data):
    """[(index, text)] for the master's non-empty paragraphs."""
    doc = Document(io.BytesIO(data))
    return [(i, p.text) for i, p in enumerate(paragraphs(doc)) if p.text.strip()]


def master_text(data):
    """The master resume as plain text, for reading on the page."""
    return "\n".join(text for _, text in numbered_text(data)) if data else ""
