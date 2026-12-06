"""Faithfulness Journal: praise reports, the heart's desires found in Glad's
prayers, and the answers to them (/gc-admin/praise, /gc-admin/faithfulness).

The site never calls an AI. All the "thinking" (which desire a prayer
mentions, how fervently, whether a praise report answers a prayer) is done
by Claude Duet on claude.ai through the connector (services/mcp_server.py);
this module only stores what Duet sends and does plain arithmetic.

Read-once rule: every piece of text (one morning prayer, one evening prayer,
one gratitude answer, one praise report) is handed to Duet once. tag_item
records the SHA-1 of the text as it was read in desire_scans; only text
whose hash isn't there (never read, or edited since) is handed out again.

Closed doors: a life desire God answered "no" (or differently) is marked
closed by Glad alone (close_door), with her words kept verbatim. It is an
answer too, drawn as a silver star, and can point at the desire it led to
(redirected_to_id). "Not yet" is not a closed door.

Tables: praise_reports, heart_desires, desire_mentions, desire_answers,
desire_scans. Reads daily_checkins' prayer notes and grateful box; the only
daily_checkins column it ever writes is grateful (save_grateful, for Duet).
Private like all of /gc-admin; never log the text.
"""
import hashlib
import json
import math
from datetime import date

from database.db import execute, query, query_one, transaction, utc_now

KINDS = ("life", "daily")
STATUSES = ("praying", "answered", "paused", "closed")
# devotion = the devotion Duet saved that day (the infographic ones), handed
# to Duet once as a short digest (devotion_text: passage + titles, never the
# whole thing, never Glad's own thoughts). Duet tags the desires it speaks
# to; like grateful and praise, it never counts as a prayer.
SOURCES = ("morning", "devotion", "evening", "grateful", "praise")
ANSWER_SOURCES = ("praise", "grateful")
PRAYER_SOURCES = ("morning", "evening")  # what "times prayed" and the want level count
# daily_checkins column holding each source's text (fixed names, never input).
CHECKIN_COLUMNS = {"morning": "morning_prayer_note", "evening": "night_prayer_note", "grateful": "grateful"}

MAX_TITLE = 120
MAX_NOTE = 300
MAX_MENTIONS = 15
MAX_REPORT_BYTES = 60_000  # TEXT column (praise reports, closed-door words, gratitude)
IF_EXISTS = ("ask", "replace", "add")
HALF_LIFE_DAYS = 45
CONNECTION_MIN = 3   # prayed together this often = connected
CONNECTIONS_PER_DESIRE = 2
KEEP = object()      # update_desire: "leave want_override as it is"


class FaithError(ValueError):
    """Bad input; the message is safe to show Claude or the page."""


def text_hash(text) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()


def _iso(value):
    return value.isoformat() if isinstance(value, date) else value


# ---------- checks ----------

def clean_title(title) -> str:
    if not isinstance(title, str) or not title.strip():
        raise FaithError("title is required")
    title = " ".join(title.split())
    if len(title) > MAX_TITLE:
        raise FaithError(f"title is too long (max {MAX_TITLE} characters); keep it short, e.g. 'Green card'")
    return title


def _kind(kind, default="life"):
    kind = default if kind in (None, "") else kind
    if kind not in KINDS:
        raise FaithError("kind must be life or daily")
    return kind


def _int(value, where, low=None, high=None):
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            value = int(value)
        else:
            raise FaithError(f"{where} must be a whole number")
    if (low is not None and value < low) or (high is not None and value > high):
        raise FaithError(f"{where} must be between {low} and {high}")
    return value


def source_ref(source, praise_report_id=None) -> int:
    """(source, praise_report_id) -> the source_ref stored with it."""
    if source not in SOURCES:
        raise FaithError("source must be morning, devotion, evening, grateful or praise")
    if source != "praise":
        return 0
    if praise_report_id in (None, ""):
        raise FaithError("praise_report_id is required when source is praise")
    return _int(praise_report_id, "praise_report_id", 1)


def clean_mentions(mentions) -> list:
    """[{desire_id} or {new_title, kind}, intensity 1-3] -> checked dicts."""
    if mentions is None:
        mentions = []
    if not isinstance(mentions, list):
        raise FaithError("mentions must be a list")
    if len(mentions) > MAX_MENTIONS:
        raise FaithError(f"at most {MAX_MENTIONS} mentions per piece of text")
    out = []
    for i, m in enumerate(mentions):
        if not isinstance(m, dict):
            raise FaithError(f"mentions[{i}] must be an object")
        intensity = m.get("intensity", 2)
        intensity = _int(intensity, f"mentions[{i}].intensity", 1, 3)
        if m.get("desire_id") not in (None, ""):
            out.append({"desire_id": _int(m["desire_id"], f"mentions[{i}].desire_id", 1), "intensity": intensity})
        elif m.get("new_title") not in (None, ""):
            out.append({"title": clean_title(m["new_title"]), "kind": _kind(m.get("kind")), "intensity": intensity})
        else:
            raise FaithError(f"mentions[{i}] needs desire_id or new_title")
    return out


# ---------- desires ----------

def _find_or_create(cursor, title, kind):
    """(id, created). An existing desire with the same title (any case) is reused."""
    cursor.execute("SELECT id FROM heart_desires WHERE LOWER(title) = LOWER(%s)", (title,))
    row = cursor.fetchone()
    if row:
        return row["id"], False
    now = utc_now()
    # The unique key catches a same-moment duplicate: then reuse that row.
    cursor.execute(
        "INSERT INTO heart_desires (title, kind, created_at, updated_at) VALUES (%s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)",
        (title, kind, now, now),
    )
    return cursor.lastrowid, True


def find_or_create_desire(title, kind="life") -> int:
    title, kind = clean_title(title), _kind(kind)
    with transaction() as cursor:
        desire_id, _ = _find_or_create(cursor, title, kind)
    return desire_id


def get_desire(desire_id):
    return query_one("SELECT * FROM heart_desires WHERE id = %s", (desire_id,))


def update_desire(desire_id, today, title=None, kind=None, want_override=KEEP, status=None):
    """Change a desire. want_override=None means back to automatic. A life
    desire set to answered gets answered_at (if empty); any other status
    clears it. A daily ask never retires, so it can't be "answered".
    Returns the updated row, or None if there's no such desire."""
    row = get_desire(desire_id)
    if row is None:
        return None
    sets, params = [], []
    if title is not None:
        title = clean_title(title)
        other = query_one("SELECT id FROM heart_desires WHERE LOWER(title) = LOWER(%s) AND id <> %s",
                          (title, desire_id))
        if other:
            raise FaithError(f"Another desire is already called that (id {other['id']}): merge them instead")
        sets.append("title = %s")
        params.append(title)
    new_kind = row["kind"] if kind is None else _kind(kind)
    if status == "closed":
        raise FaithError("Use close_door to mark a closed door (only after Glad says yes)")
    if row["status"] == "closed" and new_kind == "daily" and status in (None, "closed"):
        raise FaithError("A closed door can't become a daily ask; reopen it first")
    if kind is not None:
        sets.append("kind = %s")
        params.append(new_kind)
    if want_override is not KEEP:
        if want_override is not None:
            want_override = _int(want_override, "want level", 1, 5)
        sets.append("want_override = %s")
        params.append(want_override)
    new_status = row["status"] if status is None else status
    if new_status not in STATUSES:
        raise FaithError("status must be praying, answered, paused or closed")
    if new_kind == "daily" and new_status == "answered":
        if status == "answered":
            raise FaithError("A daily ask stays open; link an answer to it instead")
        new_status = "praying"  # turned from an answered life desire into a daily ask
    if new_status != row["status"]:
        sets.append("status = %s")
        params.append(new_status)
    if new_status == "answered":
        if not row["answered_at"]:
            sets.append("answered_at = %s")
            params.append(today)
    elif row["answered_at"]:
        sets.append("answered_at = NULL")
    if row["status"] == "closed" and new_status != "closed":
        # Reopened: the closed door's date, words and redirect go.
        sets.append("closed_at = NULL, closed_words = NULL, redirected_to_id = NULL")
    if sets:
        execute(f"UPDATE heart_desires SET {', '.join(sets)}, updated_at = %s WHERE id = %s",
                (*params, utc_now(), desire_id))
    return get_desire(desire_id)


def merge_desires(keep_id, merge_id) -> dict:
    """Two names for the same thing: move merge_id's mentions and answers to
    keep_id (ones that would repeat a row keep_id already has are dropped),
    then delete merge_id. The one way a desire is ever deleted by a tool."""
    if keep_id == merge_id:
        raise FaithError("can't merge a desire into itself")
    keep, gone = get_desire(keep_id), get_desire(merge_id)
    if keep is None or gone is None:
        raise FaithError(f"No desire with id {merge_id if keep else keep_id}")
    with transaction() as cursor:
        for table in ("desire_mentions", "desire_answers"):  # fixed names
            cursor.execute(f"UPDATE IGNORE {table} SET desire_id = %s WHERE desire_id = %s", (keep_id, merge_id))
            cursor.execute(f"DELETE FROM {table} WHERE desire_id = %s", (merge_id,))
        # Keep the merged one's closed-door story if this one has none, and
        # point any door that led to the merged desire at this one instead.
        cursor.execute(
            "UPDATE heart_desires SET closed_at = COALESCE(closed_at, %s), closed_words = COALESCE(closed_words, %s), "
            "redirected_to_id = COALESCE(redirected_to_id, %s) WHERE id = %s",
            (gone.get("closed_at"), gone.get("closed_words"), gone.get("redirected_to_id"), keep_id))
        cursor.execute("UPDATE heart_desires SET redirected_to_id = %s WHERE redirected_to_id = %s", (keep_id, merge_id))
        cursor.execute("UPDATE heart_desires SET redirected_to_id = NULL WHERE id = %s AND redirected_to_id = %s",
                       (keep_id, keep_id))
        cursor.execute("DELETE FROM heart_desires WHERE id = %s", (merge_id,))
        if keep["kind"] == "life" and keep["status"] != "closed":
            # Answers that came with the merged one answer this one too.
            cursor.execute("SELECT MIN(answer_date) AS first FROM desire_answers WHERE desire_id = %s", (keep_id,))
            first = (cursor.fetchone() or {}).get("first")
            if first:
                cursor.execute(
                    "UPDATE heart_desires SET status = 'answered', answered_at = COALESCE(answered_at, %s), "
                    "updated_at = %s WHERE id = %s", (first, utc_now(), keep_id))
    return {"kept": keep_id, "merged": merge_id, "title": keep["title"]}


# ---------- text, mentions and scans ----------

DEVOTION_DIGEST_CHARS = 1500


def _graphics(raw):
    try:
        data = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [g for g in (data if isinstance(data, list) else [data]) if isinstance(g, dict)]


def devotion_text(row):
    """The devotion Duet saved that day, as a short digest for tagging: the
    passage plus the infographic's titles (title, subtitle, key verse, each
    card's title and passage, tile titles), or the written devotion's
    headings and opening when there's no infographic. Never the whole
    devotion (tokens), never Glad's own thoughts (so it's read once, when
    Duet saves it). None when Duet saved no devotion that day."""
    row = row or {}
    markdown = (row.get("devotion_markdown") or "").strip()
    graphics = _graphics(row.get("devotion_infographic"))
    if not markdown and not graphics:
        return None
    lines = []
    passage = (row.get("bible_passage") or "").strip()
    if passage:
        lines.append(f"Passage: {passage}")
    for g in graphics:
        for key in ("title", "subtitle"):
            if isinstance(g.get(key), str) and g[key].strip():
                lines.append(g[key].strip())
        verse = g.get("key_verse") or {}
        if isinstance(verse, dict) and (verse.get("text") or "").strip():
            lines.append(f"Key verse: {verse['text'].strip()} ({(verse.get('ref') or '').strip()})")
        for card in g.get("cards") or []:
            if isinstance(card, dict) and (card.get("title") or "").strip():
                ref = (card.get("passage") or "").strip()
                lines.append(f"- {card['title'].strip()}" + (f" ({ref})" if ref else ""))
        for tile in g.get("tiles") or []:
            if isinstance(tile, dict) and (tile.get("title") or "").strip():
                lines.append(f"- {tile['title'].strip()}")
    if not graphics:
        heads = [line.lstrip("# ").strip() for line in markdown.splitlines() if line.startswith("#")]
        prose = " ".join(line.strip() for line in markdown.splitlines() if line.strip() and not line.startswith("#"))
        lines += heads + ([prose[:400]] if prose else [])
    return "\n".join(lines)[:DEVOTION_DIGEST_CHARS] or None


def _fetch_text(run, day, source, ref):
    """The text as stored now, or None. run(sql, params) -> row or None."""
    if source == "devotion":
        return devotion_text(run("SELECT bible_passage, devotion_markdown, devotion_infographic FROM daily_checkins "
                                 "WHERE checkin_date = %s", (day,)))
    if source == "praise":
        row = run("SELECT body, report_date FROM praise_reports WHERE id = %s", (ref,))
        if not row or row["report_date"] != day:
            return None
        return row["body"]
    column = CHECKIN_COLUMNS[source]
    row = run(f"SELECT {column} AS text FROM daily_checkins WHERE checkin_date = %s", (day,))
    return row["text"] if row else None


def text_for(day, source, ref=0):
    """The current text of one piece: morning/evening prayer, the day's
    devotion, the grateful answer, or a praise report's body (None when
    there's nothing)."""
    source_ref(source, ref if source == "praise" else None)
    return _fetch_text(query_one, day, source, ref)


def tag_item(day, source, ref, mentions) -> dict:
    """Replace every mention for one piece of text with `mentions` and mark
    the text as read (its hash now). An empty list = "read, nothing in it".
    Replacing means tagging the same text twice never double counts. New
    titles reuse an existing desire with the same name. All or nothing."""
    ref = source_ref(source, ref if source == "praise" else None)
    cleaned = clean_mentions(mentions)
    with transaction() as cursor:
        def run(sql, params):
            cursor.execute(sql, params)
            return cursor.fetchone()

        text = _fetch_text(run, day, source, ref)
        if not (text or "").strip():
            raise FaithError(f"There's no {source} text on {day.isoformat()} to tag")
        resolved, created, closed = {}, [], []
        for m in cleaned:
            if "desire_id" in m:
                found = run("SELECT id, title, status FROM heart_desires WHERE id = %s", (m["desire_id"],))
                if not found:
                    raise FaithError(f"No desire with id {m['desire_id']}")
                desire_id = m["desire_id"]
                if found.get("status") == "closed":
                    closed.append({"id": desire_id, "title": found.get("title")})
            else:
                desire_id, new = _find_or_create(cursor, m["title"], m["kind"])
                if new:
                    created.append(desire_id)
            resolved[desire_id] = max(resolved.get(desire_id, 0), m["intensity"])
        now = utc_now()
        cursor.execute("DELETE FROM desire_mentions WHERE mention_date = %s AND source = %s AND source_ref = %s",
                       (day, source, ref))
        for desire_id, intensity in resolved.items():
            cursor.execute(
                "INSERT INTO desire_mentions (desire_id, mention_date, source, source_ref, intensity, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s)", (desire_id, day, source, ref, intensity, now))
        cursor.execute(
            "INSERT INTO desire_scans (scan_date, source, source_ref, text_hash, scanned_at) VALUES (%s, %s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE text_hash = VALUES(text_hash), scanned_at = VALUES(scanned_at)",
            (day, source, ref, text_hash(text), now))
    return {"date": day.isoformat(), "source": source, "praise_report_id": ref or None,
            "mentions": [{"desire_id": d, "intensity": i} for d, i in resolved.items()],
            "new_desire_ids": created, "closed_doors_mentioned": closed}


def _all_texts():
    """Every non-empty piece of text: [(day, source, ref, text)], oldest first."""
    items = []
    rows = query(
        "SELECT checkin_date, morning_prayer_note, night_prayer_note, grateful, bible_passage, devotion_markdown, "
        "devotion_infographic FROM daily_checkins WHERE morning_prayer_note <> '' OR night_prayer_note <> '' "
        "OR grateful <> '' OR devotion_markdown <> '' OR devotion_infographic <> '' ORDER BY checkin_date")
    for row in rows:
        for source, column in CHECKIN_COLUMNS.items():
            if (row.get(column) or "").strip():
                items.append((row["checkin_date"], source, 0, row[column]))
        devotion = devotion_text(row)
        if devotion:
            items.append((row["checkin_date"], "devotion", 0, devotion))
    for row in query("SELECT id, report_date, body FROM praise_reports ORDER BY report_date, id"):
        if (row["body"] or "").strip():
            items.append((row["report_date"], "praise", row["id"], row["body"]))
    order = {s: i for i, s in enumerate(SOURCES)}
    items.sort(key=lambda item: (item[0], order[item[1]], item[2]))
    return items


def _scans():
    return {(r["scan_date"], r["source"], r["source_ref"]): r["text_hash"]
            for r in query("SELECT scan_date, source, source_ref, text_hash FROM desire_scans")}


def pending_items(texts, scans, limit, max_bytes=15000):
    """Pure: the texts whose hash isn't in scans (never read, or edited
    since), oldest first, cut at `limit` items or about `max_bytes` of text
    (always at least one, so a long prayer can't block the queue).
    Returns (items, waiting_in_total)."""
    waiting = [t for t in texts if scans.get((t[0], t[1], t[2])) != text_hash(t[3])]
    picked, size = [], 0
    for day, source, ref, text in waiting:
        n = len(text.encode("utf-8"))
        if len(picked) >= limit or (picked and size + n > max_bytes):
            break
        picked.append({"date": day.isoformat(), "source": source,
                       "praise_report_id": ref or None, "text": text})
        size += n
    return picked, len(waiting)


def unscanned_items(limit=10, max_bytes=15000):
    """(items, waiting) for get_unscanned. Hashes are computed here, in
    Python: cheap, and no tokens."""
    return pending_items(_all_texts(), _scans(), limit, max_bytes)


def waiting_count() -> int:
    return pending_items(_all_texts(), _scans(), 0)[1]


# ---------- praise reports ----------

def _report_body(body) -> str:
    if not isinstance(body, str) or not body.strip():
        raise FaithError("the praise report is empty")
    if len(body.encode("utf-8")) > MAX_REPORT_BYTES:
        raise FaithError("the praise report is too long")
    return body


def add_praise_report(day, body, created_by="web") -> int:
    """A new report, saved word for word (never cleaned up)."""
    body = _report_body(body)
    now = utc_now()
    return execute(
        "INSERT INTO praise_reports (report_date, body, created_by, created_at, updated_at) VALUES (%s, %s, %s, %s, %s)",
        (day, body, "duet" if created_by == "duet" else "web", now, now))


def get_praise_report(report_id):
    return query_one("SELECT * FROM praise_reports WHERE id = %s", (report_id,))


def save_day_praise(day, body, created_by="duet"):
    """One praise report a day, like a prayer: more praise that day goes below
    the day's report as a new paragraph (never replacing it), or starts it.
    Returns (report_id, added_below)."""
    body = _report_body(body)
    latest = query_one("SELECT id, body FROM praise_reports WHERE report_date = %s ORDER BY id DESC LIMIT 1", (day,))
    if latest is None:
        return add_praise_report(day, body, created_by=created_by), False
    combined = (latest["body"] or "").rstrip() + "\n\n" + body
    _report_body(combined)  # still under the size limit
    execute("UPDATE praise_reports SET body = %s, updated_at = %s WHERE id = %s", (combined, utc_now(), latest["id"]))
    return latest["id"], True


def update_praise_report(report_id, body) -> bool:
    """New text = a new hash, so Duet reads it once more on the next catch-up."""
    body = _report_body(body)
    if get_praise_report(report_id) is None:
        return False
    execute("UPDATE praise_reports SET body = %s, updated_at = %s WHERE id = %s", (body, utc_now(), report_id))
    return True


def _reopen_if_unanswered(cursor, desire_ids):
    """Life desires left with no answer go back to praying."""
    for desire_id in desire_ids:
        cursor.execute(
            "UPDATE heart_desires SET status = 'praying', answered_at = NULL, updated_at = %s "
            "WHERE id = %s AND kind = 'life' AND status = 'answered' "
            "AND NOT EXISTS (SELECT 1 FROM desire_answers WHERE desire_id = %s)",
            (utc_now(), desire_id, desire_id))


def delete_praise_report(report_id) -> bool:
    """Website only (no connector tool can do this). Its mentions, answers
    and scan go with it."""
    report = get_praise_report(report_id)
    if report is None:
        return False
    with transaction() as cursor:
        cursor.execute("SELECT desire_id FROM desire_answers WHERE source = 'praise' AND source_ref = %s", (report_id,))
        answered = [r["desire_id"] for r in cursor.fetchall()]
        for table in ("desire_answers", "desire_mentions"):  # fixed names
            cursor.execute(f"DELETE FROM {table} WHERE source = 'praise' AND source_ref = %s", (report_id,))
        cursor.execute("DELETE FROM desire_scans WHERE source = 'praise' AND source_ref = %s", (report_id,))
        cursor.execute("DELETE FROM praise_reports WHERE id = %s", (report_id,))
        _reopen_if_unanswered(cursor, answered)
    return True


def reports_for_day(day) -> list:
    """That day's praise reports, newest first, each with the desires it answers."""
    reports = query("SELECT * FROM praise_reports WHERE report_date = %s ORDER BY id DESC", (day,))
    if not reports:
        return []
    answers = query(
        "SELECT a.id, a.desire_id, a.source_ref, a.is_particular, d.title, d.kind FROM desire_answers a "
        "JOIN heart_desires d ON d.id = a.desire_id WHERE a.source = 'praise' AND a.answer_date = %s ORDER BY a.id",
        (day,))
    for report in reports:
        report["answers"] = [a for a in answers if a["source_ref"] == report["id"]]
    return reports


def praise_count(day) -> int:
    row = query_one("SELECT COUNT(*) AS n FROM praise_reports WHERE report_date = %s", (day,))
    return int(row["n"]) if row else 0


# ---------- closed doors ----------

def _words(words, what="words"):
    if not isinstance(words, str) or not words.strip():
        raise FaithError(f"{what} are required: Glad's own words for what happened")
    if len(words.encode("utf-8")) > MAX_REPORT_BYTES:
        raise FaithError(f"{what} are too long")
    return words  # stored exactly as given


def _check_redirect(desire_id, target_id):
    if target_id is None:
        return None
    target_id = _int(target_id, "redirected_to_id", 1)
    if target_id == desire_id:
        raise FaithError("a closed door can't lead to itself")
    if get_desire(target_id) is None:
        raise FaithError(f"No desire with id {target_id}")
    return target_id


def _optional_words(words):
    """Glad's words for a closed door: optional, kept verbatim; blank = None."""
    if words is None or (isinstance(words, str) and not words.strip()):
        return None
    return _words(words)


def set_closed_words(desire_id, words) -> dict:
    """Edit (or clear) what Glad wrote about a closed door."""
    desire = get_desire(desire_id)
    if desire is None:
        raise FaithError(f"No desire with id {desire_id}")
    if desire["status"] != "closed":
        raise FaithError("Only a closed door has words to edit")
    words = _optional_words(words)
    execute("UPDATE heart_desires SET closed_words = %s, updated_at = %s WHERE id = %s", (words, utc_now(), desire_id))
    return {"desire_id": desire_id, "closed_words": words}


def close_door(desire_id, day, words, redirected_to_id=None) -> dict:
    """Glad says God answered no (or differently): a life desire becomes a
    closed door, with her words verbatim if she gave any (they're optional).
    Daily asks can't (pause them)."""
    desire = get_desire(desire_id)
    if desire is None:
        raise FaithError(f"No desire with id {desire_id}")
    if desire["kind"] != "life":
        raise FaithError("Only life desires can be closed doors; pause a daily ask instead")
    words = _optional_words(words)
    target = _check_redirect(desire_id, redirected_to_id)
    execute(
        "UPDATE heart_desires SET status = 'closed', closed_at = %s, closed_words = %s, redirected_to_id = %s, "
        "answered_at = NULL, updated_at = %s WHERE id = %s", (day, words, target, utc_now(), desire_id))
    return {"desire_id": desire_id, "title": desire["title"], "status": "closed", "closed_at": day.isoformat(),
            "redirected_to_id": target}


def set_redirect(desire_id, redirected_to_id) -> dict:
    """"That closed door led to this." None clears it."""
    desire = get_desire(desire_id)
    if desire is None:
        raise FaithError(f"No desire with id {desire_id}")
    if desire["status"] != "closed":
        raise FaithError("Only a closed door can lead somewhere; mark it with close_door first")
    target = _check_redirect(desire_id, redirected_to_id)
    execute("UPDATE heart_desires SET redirected_to_id = %s, updated_at = %s WHERE id = %s",
            (target, utc_now(), desire_id))
    return {"desire_id": desire_id, "redirected_to_id": target}


# ---------- gratitude (Duet's one write to daily_checkins) ----------

def save_grateful(day, text, if_exists="ask") -> dict:
    """Glad's "What are you grateful for today?" box, word for word. Only
    the grateful column of the day's row changes. A box that already has
    text: "ask" changes nothing and returns needs_choice; "add" puts the
    new text on a new line below; "replace" overwrites."""
    if not isinstance(text, str) or not text.strip():
        raise FaithError("the grateful list is empty")
    if if_exists not in IF_EXISTS:
        raise FaithError("if_exists must be ask, replace or add")
    with transaction() as cursor:
        cursor.execute(
            "INSERT INTO daily_checkins (checkin_date, updated_at) VALUES (%s, %s) "
            "ON DUPLICATE KEY UPDATE checkin_date = checkin_date", (day, utc_now()))
        cursor.execute("SELECT grateful FROM daily_checkins WHERE checkin_date = %s FOR UPDATE", (day,))
        existing = (cursor.fetchone() or {}).get("grateful") or ""
        if existing.strip() and if_exists == "ask":
            return {"saved": False, "needs_choice": True, "existing": existing}
        adding = bool(existing.strip()) and if_exists == "add"
        new_text = existing + "\n" + text if adding else text
        if len(new_text.encode("utf-8")) > MAX_REPORT_BYTES:
            raise FaithError("the grateful list is too long")
        cursor.execute("UPDATE daily_checkins SET grateful = %s, updated_at = %s WHERE checkin_date = %s",
                       (new_text, utc_now(), day))
    return {"saved": True, "added": adding}


# ---------- answers ----------

def link_answer(desire_id, day, source, ref=0, particular=None, note=None, created_by="web") -> dict:
    """Mark a desire as answered by a praise report or that day's gratitude.
    particular=None: life desires are particular answers, daily asks ordinary.
    A life desire becomes answered (answered_at = the earliest answer); a
    daily ask stays praying and just counts one more answer."""
    if source not in ANSWER_SOURCES:
        raise FaithError("source must be praise or grateful")
    desire = get_desire(desire_id)
    if desire is None:
        raise FaithError(f"No desire with id {desire_id}")
    if source == "praise":
        ref = source_ref("praise", ref)
        report = get_praise_report(ref)
        if report is None:
            raise FaithError(f"No praise report with id {ref}")
        day = report["report_date"]
    else:
        ref = 0
        if not (text_for(day, "grateful") or "").strip():
            raise FaithError(f"There's no gratitude note on {day.isoformat()}")
    if note is not None:
        if not isinstance(note, str):
            raise FaithError("note must be text")
        note = note.strip()[:MAX_NOTE] or None
    is_particular = (desire["kind"] == "life") if particular is None else bool(particular)
    with transaction() as cursor:
        cursor.execute(
            "INSERT INTO desire_answers (desire_id, answer_date, source, source_ref, is_particular, note, created_by, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE is_particular = VALUES(is_particular), note = COALESCE(VALUES(note), note)",
            (desire_id, day, source, ref, int(is_particular), note,
             "duet" if created_by == "duet" else "web", utc_now()))
        if desire["kind"] == "life":
            cursor.execute(
                "UPDATE heart_desires SET status = 'answered', answered_at = LEAST(COALESCE(answered_at, %s), %s), "
                "updated_at = %s WHERE id = %s", (day, day, utc_now(), desire_id))
    return {"desire_id": desire_id, "title": desire["title"], "kind": desire["kind"], "date": day.isoformat(),
            "source": source, "particular": is_particular,
            "status": "answered" if desire["kind"] == "life" else desire["status"]}


def unlink_answer(answer_id) -> bool:
    """Website only. A life desire left with no answers goes back to praying."""
    row = query_one("SELECT desire_id FROM desire_answers WHERE id = %s", (answer_id,))
    if row is None:
        return False
    with transaction() as cursor:
        cursor.execute("DELETE FROM desire_answers WHERE id = %s", (answer_id,))
        _reopen_if_unanswered(cursor, [row["desire_id"]])
    return True


# ---------- scores (pure) ----------

def score_desires(desires, mentions, today, answers=()) -> dict:
    """{desire id: stats}. Only prayers (morning/evening) count toward the
    want level and times prayed:
      recent   = sum(intensity * 0.5 ** (age_days / 45))  (45 days old = half)
      lifetime = sum(intensity)
      raw      = 0.6 * recent / max_recent + 0.4 * log1p(lifetime) / max_log_lifetime
      want     = want_override or 1 + round(raw * 4)"""
    stats = {d["id"]: {"recent": 0.0, "lifetime": 0, "times_prayed": 0, "first_prayed": None,
                       "last_prayed": None, "times_answered": 0, "particular_answers": 0} for d in desires}
    for m in mentions:
        s = stats.get(m["desire_id"])
        if s is None or m["source"] not in PRAYER_SOURCES:
            continue
        day = m["mention_date"]
        age = max(0, (today - day).days)
        s["recent"] += m["intensity"] * 0.5 ** (age / HALF_LIFE_DAYS)
        s["lifetime"] += m["intensity"]
        s["times_prayed"] += 1
        s["first_prayed"] = day if s["first_prayed"] is None else min(s["first_prayed"], day)
        s["last_prayed"] = day if s["last_prayed"] is None else max(s["last_prayed"], day)
    for a in answers:
        s = stats.get(a["desire_id"])
        if s is not None:
            s["times_answered"] += 1
            s["particular_answers"] += 1 if a["is_particular"] else 0
    # Closed doors aren't in orbit any more, so they don't set the scale.
    scale = [stats[d["id"]] for d in desires if d.get("status") != "closed"]
    max_recent = max((s["recent"] for s in scale), default=0)
    max_log = max((math.log1p(s["lifetime"]) for s in scale), default=0)
    for d in desires:
        s = stats[d["id"]]
        raw = (0.6 * (s["recent"] / max_recent if max_recent else 0)
               + 0.4 * (math.log1p(s["lifetime"]) / max_log if max_log else 0))
        s["raw"] = round(raw, 4)
        s["auto_want"] = 1 + int(raw * 4 + 0.5)
        s["want"] = d.get("want_override") or s["auto_want"]
    return stats


def connections(mentions) -> list:
    """Desires mentioned in the same piece of text CONNECTION_MIN or more
    times, keeping each desire's CONNECTIONS_PER_DESIRE strongest:
    [{"a", "b", "count"}] with a < b. Pure, no AI."""
    by_text = {}
    for m in mentions:
        by_text.setdefault((m["mention_date"], m["source"], m["source_ref"]), set()).add(m["desire_id"])
    pairs = {}
    for ids in by_text.values():
        ids = sorted(ids)
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                pairs[(a, b)] = pairs.get((a, b), 0) + 1
    strong = sorted(((n, a, b) for (a, b), n in pairs.items() if n >= CONNECTION_MIN), reverse=True)
    per, keep = {}, []
    for n, a, b in strong:
        if per.get(a, 0) < CONNECTIONS_PER_DESIRE and per.get(b, 0) < CONNECTIONS_PER_DESIRE:
            keep.append({"a": a, "b": b, "count": n})
            per[a] = per.get(a, 0) + 1
            per[b] = per.get(b, 0) + 1
    return keep


# ---------- page and connector data ----------

def _load():
    desires = query("SELECT * FROM heart_desires ORDER BY id")
    mentions = query("SELECT desire_id, mention_date, source, source_ref, intensity FROM desire_mentions")
    answers = query("SELECT id, desire_id, answer_date, source, source_ref, is_particular, note FROM desire_answers "
                    "ORDER BY answer_date, id")
    return desires, mentions, answers


def _desire_out(d, s):
    return {"id": d["id"], "title": d["title"], "kind": d["kind"], "status": d["status"],
            "want": s["want"], "auto_want": s["auto_want"], "want_override": d.get("want_override"),
            "raw": s["raw"], "times_prayed": s["times_prayed"], "first_prayed": _iso(s["first_prayed"]),
            "last_prayed": _iso(s["last_prayed"]), "times_answered": s["times_answered"],
            "particular_answers": s["particular_answers"], "answered_at": _iso(d.get("answered_at")),
            "closed_at": _iso(d.get("closed_at")), "redirected_to_id": d.get("redirected_to_id")}


def compact_list(today, include_answered=False, only_praying=False) -> list:
    """What Duet sees: id, title, kind, status and a few numbers. Never
    timelines or prayer text."""
    desires, mentions, answers = _load()
    stats = score_desires(desires, mentions, today, answers)
    came_after = {}
    for d in desires:
        if d["status"] == "closed" and d.get("redirected_to_id"):
            came_after.setdefault(d["redirected_to_id"], d["title"])
    out = []
    for d in desires:
        if only_praying and d["status"] != "praying":
            continue
        if not include_answered and d["status"] in ("answered", "closed"):
            continue
        s = stats[d["id"]]
        row = {"id": d["id"], "title": d["title"], "kind": d["kind"], "status": d["status"],
               "want": s["want"], "times_prayed": s["times_prayed"], "last_prayed": _iso(s["last_prayed"]),
               "times_answered": s["times_answered"]}
        if d["id"] in came_after:
            row["came_after_closed_door"] = came_after[d["id"]]
        out.append(row)
    out.sort(key=lambda r: (r["status"] != "praying", -r["want"], r["title"].lower()))
    return out


def _excerpt(text, limit=140):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def journal_data(today) -> dict:
    """Everything the heart page draws, as one JSON-ready dict."""
    desires, mentions, answers = _load()
    stats = score_desires(desires, mentions, today, answers)
    out = [_desire_out(d, stats[d["id"]]) for d in desires]
    # Still praying first (strongest first), then answered, then closed doors.
    rank = {"answered": 1, "closed": 2}
    out.sort(key=lambda d: (rank.get(d["status"], 0), -d["raw"], d["title"].lower()))
    ids = {d["id"] for d in desires}
    closed = [d for d in desires if d["status"] == "closed"]
    reports = {r["id"]: r for r in query(
        "SELECT id, report_date, body FROM praise_reports ORDER BY report_date DESC, id DESC LIMIT 200")}
    gold = [{"id": a["id"], "desire_id": a["desire_id"], "date": _iso(a["answer_date"]), "source": a["source"],
             "text": _excerpt(reports[a["source_ref"]]["body"]) if a["source"] == "praise" and a["source_ref"] in reports
             else ""}
            for a in answers if a["is_particular"]]
    return {
        "today": today.isoformat(),
        "desires": out,
        "answered": [d for d in out if d["kind"] == "life" and d["status"] == "answered"],
        "closed": [{"id": d["id"], "title": d["title"], "closed_at": _iso(d.get("closed_at")),
                    "closed_words": _excerpt(d.get("closed_words")), "redirected_to_id": d.get("redirected_to_id")}
                   for d in closed],
        "redirects": [{"from": d["id"], "to": d["redirected_to_id"]} for d in closed
                      if d.get("redirected_to_id") in ids],
        "connections": connections(mentions),
        "particular_answers": gold,
        "praise": [{"id": r["id"], "date": _iso(r["report_date"]), "text": _excerpt(r["body"])}
                   for r in list(reports.values())[:30]],
        "waiting": waiting_count(),
    }


def desire_timeline(desire_id, today):
    """One desire's whole story, oldest to newest: every time it was prayed
    for (source + intensity) and every answer with the text that answered it.
    None if there's no such desire."""
    desire = get_desire(desire_id)
    if desire is None:
        return None
    mentions = query("SELECT desire_id, mention_date, source, source_ref, intensity FROM desire_mentions "
                     "WHERE desire_id = %s ORDER BY mention_date, id", (desire_id,))
    answers = query("SELECT id, desire_id, answer_date, source, source_ref, is_particular, note, created_by "
                    "FROM desire_answers WHERE desire_id = %s ORDER BY answer_date, id", (desire_id,))
    # Want level is relative to every other desire, so score them all.
    all_desires, all_mentions, all_answers = _load()
    stats = score_desires(all_desires, all_mentions, today, all_answers).get(desire_id) \
        or score_desires([desire], mentions, today, answers)[desire_id]
    events = [{"type": "prayer", "date": _iso(m["mention_date"]), "source": m["source"],
               "praise_report_id": m["source_ref"] or None, "intensity": m["intensity"]} for m in mentions]
    for event, m in zip(events, mentions):
        if m["source"] == "devotion":
            row = query_one("SELECT bible_passage FROM daily_checkins WHERE checkin_date = %s", (m["mention_date"],))
            event["passage"] = (row or {}).get("bible_passage") or ""
    for a in answers:
        if a["source"] == "praise":
            report = get_praise_report(a["source_ref"])
            text = report["body"] if report else ""
        else:
            text = text_for(a["answer_date"], "grateful") or ""
        events.append({"type": "answer", "id": a["id"], "date": _iso(a["answer_date"]), "source": a["source"],
                       "praise_report_id": a["source_ref"] or None, "particular": bool(a["is_particular"]),
                       "note": a["note"], "text": text})
    if desire["status"] == "closed" and desire.get("closed_at"):
        events.append({"type": "closed", "date": _iso(desire["closed_at"]), "source": "closed",
                       "words": desire.get("closed_words") or ""})
    order = {"prayer": 0, "answer": 1, "closed": 2}
    events.sort(key=lambda e: (e["date"], order[e["type"]]))
    out = _desire_out(desire, stats)
    out["closed_words"] = desire.get("closed_words")
    target = get_desire(desire["redirected_to_id"]) if desire.get("redirected_to_id") else None
    out["led_to"] = {"id": target["id"], "title": target["title"]} if target else None
    out["came_after"] = [{"id": r["id"], "title": r["title"]} for r in query(
        "SELECT id, title FROM heart_desires WHERE redirected_to_id = %s AND status = 'closed' ORDER BY closed_at",
        (desire_id,))]
    return {"desire": out, "events": events}
