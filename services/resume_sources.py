"""What Tailor resume works from: Glad's master resume (.docx, kept as the
template so the tailored copy keeps her fonts and layout), her bank of
accomplishments, and an "About me" box. All three live in the
job_resume_sources row (id 1) and are shown on /gc-admin/jobs/sources, so
she can always read exactly what the tailoring reads. Private: nothing
public reads this table."""
import io

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

from database.db import execute, query_one, utc_now

MAX_DOCX_BYTES = 5 * 1024 * 1024
MAX_TEXT = 60000
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class SourceError(ValueError):
    pass


def get():
    """The one row (dict), or an empty one before anything is saved."""
    row = query_one("SELECT * FROM job_resume_sources WHERE id = 1")
    return row or {"id": 1, "master_name": None, "master_docx": None, "bank": None, "about_me": None, "updated_at": None}


def save_text(bank, about_me):
    bank, about_me = (bank or "").strip(), (about_me or "").strip()
    if len(bank) > MAX_TEXT or len(about_me) > MAX_TEXT:
        raise SourceError(f"Keep each box under {MAX_TEXT:,} characters.")
    execute("UPDATE job_resume_sources SET bank = %s, about_me = %s, updated_at = %s WHERE id = 1",
            (bank or None, about_me or None, utc_now()))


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
