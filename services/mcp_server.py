"""The MCP side of the Claude connector: JSON-RPC 2.0 over Streamable HTTP
(plain JSON responses, no SSE stream, no sessions), hand-written because
the official MCP SDK needs Python 3.10+ and the server runs 3.9.

Devotion tools (services/devotion.py): save_prayer, save_devotion, get_day,
get_bible_progress. Trivia tools (services/trivia.py, only the daily_trivia
table): save_trivia, get_trivia. Job search tools (services/jobs.py): list_applications,
add_application, update_application (each role also holds Claude's prep: posting, fit notes, cover letter,
resume link, answers to open questions; never submit an application anywhere: Glad applies herself). Faithfulness Journal tools
(services/faithfulness.py): list_desires, tag_desires, get_unscanned,
save_praise_report, save_grateful, link_answer, update_desire, close_door.
Prayer Cards tools (services/prayer_cards.py): get_prayer_cards,
save_card_verses, save_prayer_card, mark_cards_prayed (no tool deletes a card).
Planner tools (services/planner.py): get_planner_tasks, save_planner_task,
save_gladcodes_post (rewrites a planned GladCodes post in planner_tasks itself),
save_shoot_plans (services/shoot_plans.py: "How to film it" on GladCodes and Genri Labs posts)
(changes go in the planner's own "edits" document, like its edit box, so a
removed planned task can always be put back with restore).

None of them can delete a day, a praise report or a desire (merging two
desires with update_desire's merge_into_id is the one exception; replacing
the mentions of a re-read text happens inside tag_desires). They never
reach Medicine, Body, Food, Learnings or Financial. Of Emotions, only the
gratitude box is reachable: save_grateful writes it (word for word, asking
before replacing) and get_unscanned reads only text Duet hasn't read yet;
mood, energy and the rest of the row are never touched. A closed door is
marked only after Glad says yes (close_door). The site itself never calls
an AI: Duet does the reading, the site stores what it sends and does the
arithmetic.
"""
import json
from datetime import date

from flask import current_app

from config import Config
from services import day_summaries, devotion, faithfulness, jobs, planner, planner_goals, prayer_cards, reminders, resume_sources, shoot_plans, trivia

SERVER_NAME = "glad-codes-devotions"
SERVER_VERSION = "1.9.0"
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")

PRAISE_VS_THANKS = (
    "Praise report = what God did (events, answers, breakthroughs), one paragraph-style report per day: more "
    "praise that day goes below it. Grateful list (save_grateful) = the day's blessings she's grateful for, usually "
    "short and ongoing. If she names which, follow that; if she says both, split it without rewording (the events "
    "to save_praise_report, the list to save_grateful); if unclear, ask 'Should I save that as a praise report or "
    "in today's grateful list?'"
)

INSTRUCTIONS = (
    "Saves Glad's prayers and morning devotions into her private glad.codes check-in, "
    "and reads them back. Save prayers exactly as spoken, word for word (keep filler "
    "words, repeated words and Tagalog; never clean up or translate). If a save returns "
    "needs_choice, ask Glad whether to replace what is there or add below it, then call "
    "the same tool again with if_exists set to her answer. "
    "It also keeps her daily trivia: save_trivia saves a day's 3 cards, get_trivia reads them back. "
    "It also holds Glad's job search tracker: list_applications to see roles, add_application "
    "for a new role (if it says duplicate, update the existing one instead), update_application "
    "to change a status or next step. Use only facts Glad or the job posting gave; never invent them. "
    "Each role holds Claude's prep for Glad. job_description is REQUIRED on every add_application: the posting's "
    "full text, word for word (from the employer's own page), so Glad never has to paste it. Also save posted_on, "
    "source (the job board), fit_notes (fit and red flags), and answers ONLY to open questions like "
    "'Why this company?' (never routine form fields: work authorization, sponsorship, salary, start date, "
    "demographics). Save each tailored resume as a .docx in her resume folder on Google Drive "
    "(list_applications gives its link as resume_folder) and put the file's Drive link in resume. When Glad taps "
    "Tailor, list_applications shows tailor_requested: fill that role in (read it in full with id). Cover letters "
    "are on demand to save credits: write cover_letter ONLY when cover_requested is true or the posting asks for "
    "one. For each new 7+ role, also fill hiring_contacts: the likely hiring manager on LinkedIn (name, title, "
    "profile link), an email only if it is published somewhere (say where; never guess one), and a short "
    "outreach draft. Nothing is "
    "ever sent: Glad applies on the company's page herself and taps Applied. If list_applications shows "
    "manual_search_requested, Glad pressed Manual Search: run the job search now (roles from the last 24 hours, "
    "7/10 or better, skip openings already tracked), add them, then call finish_manual_search. "
    "Resume sources (what every tailored resume is built from) live on the site: get_resume_sources reads them "
    "(career history, bullet bank, About me rules, master resume text). Read them before tailoring. Whenever you "
    "change Glad's career history file, bullet bank or resume rules in the project, push the whole new version "
    "with set_resume_source in the same turn, so every Claude works from the same facts. Whenever you make Glad a "
    "new master resume, publish it with publish_master_resume (one file for both the Resume sources page and the "
    "public resume download; phone masked as XXX-XXX- plus the last 4 digits). "
    "It also keeps Glad's Faithfulness Journal (its page is called His Promises: 'update His Promises' means update her Faithfulness Journal). After saving a prayer, call tag_desires for it right away: "
    "list the heart's desires in it, reusing existing titles from the list (short titles, e.g. 'A husband', "
    "'Green card', 'Keep me safe today'), with intensity 1 passing, 2 clear ask, 3 pleading, and kind 'life' "
    "(answered once) or 'daily' (a recurring ask). When Glad shares a praise report or something she's grateful "
    "for that might answer a desire, ask her 'Is this an answer to your prayer for ___?' and call link_answer "
    "only after she says yes; daily asks are ordinary answers unless she says it was very particular. Only call "
    "get_unscanned when Glad asks to catch up or update her Faithfulness Journal; never re-read old days on your own. "
    "Devotions you saved come through get_unscanned too, once each (source devotion: a short digest, the passage "
    "and the infographic's titles): tag the desires it speaks to (intensity 1 touches on it, 2 clearly about it, "
    "3 speaks right into it); they show on that desire's page but never count as prayers. "
    + PRAISE_VS_THANKS + " After saving, confirm in one line, e.g. 'Saved your praise report and grateful list "
    "for today.' After the evening prayer, ask once: 'Any praise report or something you're grateful for today?' "
    "and don't push if she says no. If Glad says God said no to a desire, ask 'Should I mark this as a closed door?' "
    "and call close_door only after she says yes; 'not yet' or 'wait' is not a closed door. If she later says a "
    "closed door led to something better, set redirected_to_id. If she prays again for a closed door, ask whether "
    "to reopen it. "
    "It also keeps Glad's Prayer Cards, the one place she writes her prayers (Paul Miller's A Praying Life: "
    "every-day cards plus a few per weekday, each weekday with its category). Before writing the morning "
    "devotion, call get_prayer_cards for today: build the devotion around weekday_theme, pick one verse for each "
    "card, and save them with save_card_verses (she never looks verses up). When she asks to pray through her "
    "cards, go one card at a time (the prayer and its verse), give her room to pray, and after each amen call "
    "mark_cards_prayed with that id. Keep each turn short and calm, never list them all. Add or change cards "
    "with save_prayer_card: just her prayer in her words, a line or two; retire one only after she says so. "
    "It also holds Glad's yearly Planner (from 2027), her one task list (My dashboard's Today shows the same tasks). "
    "get_planner_tasks reads a day or a range; save_planner_task adds one of her own, or changes a task's words, "
    "minutes or day, or removes it. Change only what she asks, keep her wording, and for many changes at once "
    "(like every Saturday) say what you'll change and wait for her yes. save_gladcodes_post rewrites a planned "
    "GladCodes post (first line, what to film, caption, hashtags) when she changes her posting plan. "
    "save_shoot_plans saves the \"How to film it\" plan shown on a GladCodes or Genri Labs post (set up, clips, the "
    "timed edit table, slides or photos, Gemini prompts, posting steps), by the post's date and brand. "
    "It also keeps Today's summary, one short note a day (shown in the Planner's \"Today's summary\" tab). When Glad "
    "tells you about her day at night (often a voice note), save it with save_day_summary in a few plain lines: did "
    "(what she got done), in_the_way (what got in the way) and tomorrow (what should change tomorrow). It's about "
    "what she did, mostly her career work: leave feelings out, they belong in her emotions summary. Then read "
    "tomorrow with get_planner_tasks, suggest changes to tomorrow's tasks, and call save_planner_task only after she "
    "says yes. On the last day of each month, read that month's notes with get_day_summaries to help her firm up "
    "the next month (the current month is firm, later months are a draft)."
)

_DATE = {"type": "string", "format": "date",
         "description": "The day, YYYY-MM-DD, in Glad's timezone. Defaults to today. No future dates."}
_IF_EXISTS = {
    "type": "string", "enum": list(devotion.IF_EXISTS), "default": "ask",
    "description": "What to do if that box already has text. 'ask' (default) saves nothing and "
                   "returns needs_choice so you can ask Glad; then call again with 'replace' or 'add'.",
}
_VERSE = {"type": "object", "properties": {"text": {"type": "string"}, "ref": {"type": "string"}}}

TOOLS = [
    {
        "name": "save_prayer",
        "title": "Save prayer",
        "description": (
            "Save Glad's spoken prayer into Morning → My prayer or Evening → My prayer for a day. "
            "Send the prayer EXACTLY as she said it, word for word: keep filler words (um), "
            "repeated words and Tagalog. Do not clean up, summarize or translate. Also counts "
            "toward her prayer streak."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": _DATE,
                "part": {"type": "string", "enum": ["morning", "evening"],
                         "description": "Which prayer: the morning one or the evening one."},
                "prayer_text": {"type": "string", "description": "The prayer, word for word."},
                "if_exists": _IF_EXISTS,
            },
            "required": ["part", "prayer_text"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Save prayer", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "save_devotion",
        "title": "Save morning devotion",
        "description": (
            "Save the morning devotion into the Devotion section of a day: the chapters read "
            "(fills Bible passage and counts toward Bible progress), the FULL written devotion "
            "as Markdown (the whole thing, not a summary) and its infographic as structured data. "
            "Only for the morning devotion's chapters, not the short night verses. Never changes "
            "Glad's own 'Thoughts on the devotion'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": _DATE,
                "chapters": {"type": "string",
                             "description": "Chapters read, e.g. \"Jeremiah 29, Psalm 37, Matthew 6-7\". "
                                            "Whole chapters; verse references count as their chapter."},
                "written_devotion": {"type": "string", "description": "The complete written devotion in Markdown."},
                "infographic": {
                    "type": "object",
                    "description": "The devotion's infographic as data; glad.codes draws it in its own style.",
                    "properties": {
                        "title": {"type": "string"},
                        "subtitle": {"type": "string"},
                        "key_verse": _VERSE,
                        "cards": {
                            "type": "array", "maxItems": 12,
                            "description": "One card per passage or idea.",
                            "items": {"type": "object", "properties": {
                                "label": {"type": "string", "description": "Short theme line, e.g. 'Seek him first'."},
                                "title": {"type": "string"},
                                "passage": {"type": "string", "description": "e.g. 'Matthew 6 & 7'."},
                                "summary": {"type": "string"},
                                "quote": {"type": "string"},
                                "quote_ref": {"type": "string"},
                            }},
                        },
                        "tiles_heading": {"type": "string", "description": "e.g. 'How to wait today'."},
                        "tiles": {"type": "array", "maxItems": 8, "items": {"type": "object", "properties": {
                            "title": {"type": "string"}, "text": {"type": "string"}, "ref": {"type": "string"}}}},
                        "closing_verse": _VERSE,
                        "translation": {"type": "string", "description": "e.g. 'KJV'."},
                    },
                    "required": ["title"],
                },
                "if_exists": _IF_EXISTS,
            },
            "required": ["chapters", "written_devotion"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Save morning devotion", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "get_day",
        "title": "Get a day's prayers and devotion",
        "description": "Read one day's morning prayer, evening prayer and Devotion section (Bible passage, "
                       "written devotion, infographic, and Glad's own thoughts). Nothing else from that day.",
        "inputSchema": {"type": "object", "properties": {"date": _DATE}, "additionalProperties": False},
        "annotations": {"title": "Get a day", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "get_bible_progress",
        "title": "Get Bible progress",
        "description": "How many of the Bible's 1,189 chapters Glad's saved morning devotions have covered, "
                       "and which chapters by book.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"title": "Get Bible progress", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "save_trivia",
        "title": "Save daily trivia",
        "description": "Save a day's trivia: exactly 3 cards, each with a title and a body. The body is the full "
                       "post in Markdown (the whole thing, not a summary), up to 3000 characters. Don't repeat "
                       "the title in the body.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": _DATE,
                "cards": {
                    "type": "array", "minItems": trivia.CARDS_PER_SAVE, "maxItems": trivia.CARDS_PER_SAVE,
                    "items": {
                        "type": "object",
                        "properties": {name: {"type": "string", "maxLength": limit}
                                       for name, limit in trivia.CARD_FIELDS.items()},
                        "required": list(trivia.CARD_FIELDS),
                    },
                },
                "if_exists": _IF_EXISTS,
            },
            "required": ["cards"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Save daily trivia", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "get_trivia",
        "title": "Get a day's trivia",
        "description": "Read one day's trivia cards. Useful to avoid repeating recent questions.",
        "inputSchema": {"type": "object", "properties": {"date": _DATE}, "additionalProperties": False},
        "annotations": {"title": "Get a day's trivia", "readOnlyHint": True, "openWorldHint": False},
    },
]


_JOB_PROPS = {
    "company": {"type": "string"},
    "role": {"type": "string", "description": "Job title as posted."},
    "location": {"type": "string", "description": "e.g. 'Los Angeles, CA (hybrid, 3 days)' or 'Remote'."},
    "pay_min": {"type": "integer", "description": "Yearly pay in dollars, low end."},
    "pay_max": {"type": "integer", "description": "Yearly pay in dollars, high end."},
    "fit": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Fit score 1-10."},
    "status": {"type": "string", "enum": list(jobs.STATUSES),
               "description": "Skipped = Glad passed on that exact job opening only: don't add that same opening "
                              "again or move it back unless she asks. Similar roles, the same title elsewhere, "
                              "and other openings at that company are all fine to add."},
    "applied_on": {"type": "string", "format": "date", "description": "YYYY-MM-DD."},
    "posted_on": {"type": "string", "format": "date", "description": "When the job was posted, YYYY-MM-DD."},
    "last_update": {"type": "string", "format": "date",
                    "description": "Date of the latest news, YYYY-MM-DD. Defaults to today."},
    "next_step": {"type": "string", "description": "Latest update or what to do next, one or two sentences."},
    "job_url": {"type": "string", "description": "A real, working link to the posting (https://)."},
    "resume": {"type": "string", "description": "Google Drive link (https://) to the tailored resume .docx, saved "
                                                "in her resume folder (list_applications gives it as resume_folder). "
                                                "The page shows it as a Download button; a file name can't be downloaded."},
    "source": {"type": "string", "description": "Just the job board's name, e.g. 'LinkedIn', 'Indeed', 'Greenhouse', "
                                                "'Company site' (no dates or notes: it's a filter). Always fill this in."},
    "job_description": {"type": "string", "description": "REQUIRED when adding a role: the full posting, word for "
                                                         "word, so Glad never has to paste it and keeps it if it's "
                                                         "taken down. Max 30,000 characters."},
    "fit_notes": {"type": "string", "description": "Short fit check, one item per line as 'Label: details' (shown "
                                                   "as a bold label with the details below it), e.g. 'Fit: 7/10', "
                                                   "'Pay: ...', 'Posted: ...', 'Location: ...', 'Asks for: ...', "
                                                   "'Matches: ...', 'Gaps: ...', 'Red flags: ...'. Max 5,000 characters."},
    "cover_letter": {"type": "string", "description": "The tailored cover letter, ready to paste. Max 20,000 characters."},
    "answers": {
        "type": "array", "maxItems": jobs.MAX_ANSWERS,
        "description": "Suggested answers ONLY to the application's open questions (e.g. 'Why Anthropic?'), from "
                       "her verified history. Never routine fields (work authorization, sponsorship, salary, "
                       "start date, demographics): she knows those. Glad keeps what she actually sent in her own "
                       "box; you can't change it.",
        "items": {"type": "object", "properties": {"question": {"type": "string"}, "answer": {"type": "string"}},
                  "required": ["question", "answer"], "additionalProperties": False},
    },    "hiring_contacts": {
        "type": "array", "maxItems": jobs.MAX_CONTACTS,
        "description": "Who Glad could reach out to about this role, shown in the Hiring manager box with copy "
                       "buttons. Sending replaces the whole list. Best first: the person the posting names, else "
                       "the likely hiring manager found on LinkedIn (the team lead whose title matches), else the "
                       "recruiter. email ONLY if it is published (the posting, the company's site, their own "
                       "public profile) and email_source says where; NEVER guess a name@company pattern. No "
                       "email = leave it out (the page tells Glad to send a LinkedIn message). draft = a short "
                       "outreach message (about 120 words, 'Subject: ...' first line when there's an email) from "
                       "her verified history only. Nothing is ever sent: Glad sends it herself.",
        "items": {"type": "object", "properties": {
            "name": {"type": "string"},
            "title": {"type": "string", "description": "Their job title."},
            "linkedin_url": {"type": "string", "description": "Their LinkedIn profile, https://."},
            "email": {"type": "string", "description": "Published email only, never guessed."},
            "email_source": {"type": "string", "description": "Where the email is published (required with email)."},
            "basis": {"type": "string", "description": "How sure: 'Named in the posting', 'Best guess from title', "
                                                       "'Recruiter'."},
            "draft": {"type": "string", "description": "The outreach draft. Max 5,000 characters."},
        }, "required": ["name"], "additionalProperties": False},
    },
}

TOOLS += [
    {
        "name": "list_applications",
        "title": "List job applications",
        "description": "Read Glad's job search tracker, newest activity first, with counts per status. "
                       "Filter by status and/or part of a company name. Check this before adding a role. Long text "
                       "(posting, letter, answers) only comes with id. tailor_requested true = Glad tapped Tailor.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": list(jobs.STATUSES)},
                "company": {"type": "string", "description": "Part of a company name, e.g. 'Google'."},
                "limit": {"type": "integer", "minimum": 1, "maximum": jobs.MAX_LIST, "default": 200},
                "id": {"type": "integer", "description": "One role, in full (posting, notes, letter, answers)."},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "List job applications", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "add_application",
        "title": "Add a job",
        "description": "Add a new role to Glad's job search tracker (status defaults to 'To apply'). If the same "
                       "company and role is already there, nothing is saved and the existing row comes back: "
                       "update that one instead, or call again with allow_duplicate true only if it really is "
                       "a second opening. Always include job_description (the posting's full text, word for word).",
        "inputSchema": {
            "type": "object",
            "properties": {**_JOB_PROPS, "allow_duplicate": {"type": "boolean", "default": False}},
            "required": ["company", "role"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Add a job", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "update_application",
        "title": "Update a job",
        "description": "Change fields of one role in the tracker by its id (from list_applications), e.g. a new "
                       "status and next_step after a rejection email. Only the fields you send change. "
                       "last_update becomes today unless you send it; moving to Applied fills applied_on "
                       "with today if it was empty. Can't delete a role.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "integer"}, **_JOB_PROPS},
            "required": ["id"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Update a job", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },    {
        "name": "finish_manual_search",
        "title": "Finish a manual job search",
        "description": "Call this when you finish a manual job search Glad started with the Manual Search button "
                       "on Job leads (list_applications shows manual_search_requested while one is waiting). It "
                       "only marks the search done; the button still works once every 8 hours.",
        "inputSchema": {"type": "object", "properties": {
            "added": {"type": "integer", "minimum": 0, "description": "How many new roles you added."}},
            "additionalProperties": False},
        "annotations": {"title": "Finish a manual job search", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
]


TOOLS += [
    {
        "name": "get_resume_sources",
        "title": "Read resume sources",
        "description": "Read what Glad's tailored resumes are built from: career_history (her verified career "
                       "history, the only source of truth for facts), bank (resume bullet bank), about_me (her "
                       "resume rules and preferences) and master_resume_text (her master resume as text), plus "
                       "when and by whom they were last synced. include_text false returns only sizes and dates.",
        "inputSchema": {"type": "object", "properties": {"include_text": {"type": "boolean", "default": True}},
                        "additionalProperties": False},
        "annotations": {"title": "Read resume sources", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "set_resume_source",
        "title": "Update a resume source",
        "description": "Replace one resume source with the project's current version (the whole thing, not a "
                       "diff). Call it in the same turn whenever Glad's career history, bullet bank or resume rules "
                       "change, so the site stays in sync. field career_history / bank / about_me takes text; "
                       "master_docx takes the .docx as docx_base64 plus file_name. Never put private personal "
                       "details (health, family, money) in about_me.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "field": {"type": "string", "enum": list(resume_sources.FIELDS)},
                "text": {"type": "string", "description": "The whole new text (text fields)."},
                "docx_base64": {"type": "string", "description": "The master resume .docx, base64 (master_docx)."},
                "file_name": {"type": "string", "description": "The .docx file name (master_docx)."},
                "synced_by": {"type": "string", "description": "Who pushed it, e.g. 'Claude project, master file "
                                                               "update Dec 15'."},
            },
            "required": ["field"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Update a resume source", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },    {
        "name": "publish_master_resume",
        "title": "Publish the master resume",
        "description": "Whenever you make Glad a new master resume, publish it here so both places on her site use "
                       "the same file: the .docx becomes the Resume sources master and the PDF becomes the public "
                       "resume download. First change her phone number in the .docx to XXX-XXX- plus its last 4 "
                       "digits (only the site copy is masked; keep her real number in the project's files), then "
                       "make the PDF from that masked .docx and send both. A .docx with an unmasked phone is "
                       "refused. This publishes to her public site.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "docx_base64": {"type": "string", "description": "The masked master resume .docx, base64."},
                "pdf_base64": {"type": "string", "description": "A PDF made from that same masked .docx, base64."},
                "file_name": {"type": "string"},
                "synced_by": {"type": "string"},
            },
            "required": ["docx_base64", "pdf_base64"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Publish the master resume", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": True},
    },
]


_SOURCE = {"type": "string", "enum": list(faithfulness.SOURCES),
           "description": "Which text: the morning or evening prayer, the day's devotion, the grateful answer, "
                          "or a praise report."}
_PRAISE_ID = {"type": "integer", "minimum": 1, "description": "The praise report's id. Required when source is praise."}

TOOLS += [
    {
        "name": "list_desires",
        "title": "List heart's desires",
        "description": "Glad's heart's desires in her Faithfulness Journal, compact: id, title, kind (life = "
                       "answered once, daily = a recurring ask), status, want (1-5), times_prayed, last_prayed, "
                       "times_answered. Answered life desires are left out unless include_answered.",
        "inputSchema": {"type": "object", "properties": {"include_answered": {"type": "boolean", "default": False}},
                        "additionalProperties": False},
        "annotations": {"title": "List heart's desires", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "tag_desires",
        "title": "Tag desires in a text",
        "description": "Record which heart's desires one piece of text mentions: a prayer right after you save it, "
                       "a praise report, a devotion (the desires it speaks to), or a text from get_unscanned. Replaces any earlier tags for that same text, "
                       "so calling it twice never double counts. An empty mentions list means 'read, nothing in it'. "
                       "Use desire_id for an existing desire; new_title (+ kind) only for a new one (a title that "
                       "already exists is reused). intensity: 1 passing mention, 2 clear ask, 3 pleading.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": _DATE,
                "source": _SOURCE,
                "praise_report_id": _PRAISE_ID,
                "mentions": {
                    "type": "array", "maxItems": faithfulness.MAX_MENTIONS,
                    "items": {"type": "object", "properties": {
                        "desire_id": {"type": "integer"},
                        "new_title": {"type": "string", "maxLength": faithfulness.MAX_TITLE,
                                      "description": "Short, e.g. 'A husband', 'Keep me safe today'."},
                        "kind": {"type": "string", "enum": list(faithfulness.KINDS)},
                        "intensity": {"type": "integer", "minimum": 1, "maximum": 3},
                    }, "additionalProperties": False},
                },
            },
            "required": ["source", "mentions"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Tag desires", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "get_unscanned",
        "title": "Get entries not read yet",
        "description": "Only when Glad asks to catch up or update her Faithfulness Journal. Returns prayers, "
                       "devotions, grateful answers and praise reports you have never read (or that she edited since), "
                       "oldest first, plus how many remain and the desire list. Call tag_desires for every item "
                       "(an empty list if it mentions none), then tell Glad how many are left.",
        "inputSchema": {"type": "object", "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 10}},
            "additionalProperties": False},
        "annotations": {"title": "Get entries not read yet", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "save_praise_report",
        "title": "Save praise report",
        "description": "Save a praise report (what God did) for a day, EXACTLY as Glad said it, word for word: keep "
                       "filler words, repeated words and Tagalog. There is one praise report per day: if the day has one, this is added below it as a new "
                       "paragraph (never replacing it). "
                       "Returns its id and the desires she's still praying for: if it might answer one, ask her "
                       "'Is this an answer to your prayer for ___?'. Then call tag_desires for it. " + PRAISE_VS_THANKS,
        "inputSchema": {"type": "object", "properties": {
            "date": _DATE, "text": {"type": "string", "description": "The praise report, word for word."}},
            "required": ["text"], "additionalProperties": False},
        "annotations": {"title": "Save praise report", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "save_grateful",
        "title": "Save today's grateful list",
        "description": "Save Glad's answer to 'What are you grateful for today?' for a day, EXACTLY as she said it, "
                       "word for word (keep filler words, repeated words and Tagalog). Changes only that box. If it "
                       "already has text, nothing changes and needs_choice comes back: ask her whether to replace it "
                       "or add below, then call again with if_exists. Then call tag_desires (source grateful). "
                       + PRAISE_VS_THANKS,
        "inputSchema": {"type": "object", "properties": {
            "date": _DATE, "text": {"type": "string", "description": "The grateful list, word for word."},
            "if_exists": _IF_EXISTS}, "required": ["text"], "additionalProperties": False},
        "annotations": {"title": "Save grateful list", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "close_door",
        "title": "Mark a closed door",
        "description": "Mark a life desire as a closed door: God answered no or differently. ONLY call this after "
                       "Glad said yes to 'Should I mark this as a closed door?'. If she says what happened, save her words exactly as she said "
                       "them. If she says 'not yet' or 'wait', do NOT call this: the desire stays as it is. Daily asks "
                       "can't be closed doors. redirected_to_id = the desire this door led to, if she says so.",
        "inputSchema": {"type": "object", "properties": {
            "desire_id": {"type": "integer"},
            "date": _DATE,
            "words": {"type": "string", "description": "Optional: what happened, in Glad's own words, word for word."},
            "redirected_to_id": {"type": "integer"},
        }, "required": ["desire_id"], "additionalProperties": False},
        "annotations": {"title": "Mark a closed door", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "link_answer",
        "title": "Link an answered prayer",
        "description": "Mark a desire as answered by a praise report or by that day's grateful answer. ONLY call "
                       "this after Glad said yes to 'Is this an answer to your prayer for ___?'. A life desire "
                       "becomes answered (a particular answer by default); a daily ask stays open and counts one "
                       "more answer (ordinary unless she says it was very particular: then particular true).",
        "inputSchema": {"type": "object", "properties": {
            "desire_id": {"type": "integer"},
            "date": _DATE,
            "source": {"type": "string", "enum": list(faithfulness.ANSWER_SOURCES)},
            "praise_report_id": _PRAISE_ID,
            "particular": {"type": "boolean", "description": "Leave out for the default."},
            "note": {"type": "string", "maxLength": faithfulness.MAX_NOTE},
        }, "required": ["desire_id", "source"], "additionalProperties": False},
        "annotations": {"title": "Link an answered prayer", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "update_desire",
        "title": "Update a desire",
        "description": "Change one desire when Glad tells you to: a new title, kind ('that's a daily ask'), "
                       "want_level 1-5 ('I want that one so badly') or null for automatic, status (praying, "
                       "paused, answered). merge_into_id folds this desire into another one (two names for the "
                       "same thing): its prayers and answers move there and this one goes away. Only the fields "
                       "you send change.",
        "inputSchema": {"type": "object", "properties": {
            "desire_id": {"type": "integer"},
            "title": {"type": "string", "maxLength": faithfulness.MAX_TITLE},
            "kind": {"type": "string", "enum": list(faithfulness.KINDS)},
            "want_level": {"type": ["integer", "null"], "minimum": 1, "maximum": 5},
            "status": {"type": "string", "enum": ["praying", "paused", "answered"],
                       "description": "Closed doors go through close_door; 'praying' reopens a closed door."},
            "redirected_to_id": {"type": "integer",
                                 "description": "For a closed door: the desire it led to; 0 clears it."},
            "merge_into_id": {"type": "integer"},
        }, "required": ["desire_id"], "additionalProperties": False},
        "annotations": {"title": "Update a desire", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
]


# Prayer Cards (services/prayer_cards.py): Paul Miller's A Praying Life cards,
# kept very simple: a card is just Glad's prayer. The morning devotion reads
# the day's cards and theme and picks a verse for each (save_card_verses).
_CARD_DAY = {"type": "string", "enum": list(prayer_cards.GROUPS),
             "description": "'daily' = every day; mon..sun = that weekday only."}
TOOLS += [
    {
        "name": "get_prayer_cards",
        "title": "Get prayer cards",
        "description": "Glad's prayer cards, the one place she writes her prayers. Each card is just her prayer "
                       "(every_day true = prayed daily). which 'today' (default) = her every-day cards then that "
                       "weekday's, in order, plus weekday_theme (the day's category, e.g. work and co-workers); "
                       "'all'; or one group (daily, mon..sun). Each card carries the verse already picked for that "
                       "date, if any. MORNING DEVOTION: read today's cards and theme first, build the devotion "
                       "around the theme, pick one verse for each card, and save them with save_card_verses "
                       "(Glad never looks up verses). To pray through them with her, go ONE card at a time: read "
                       "the prayer and its verse, give her room to pray, and when she says amen or next, call "
                       "mark_cards_prayed with that id. Never read the whole list at once.",
        "inputSchema": {"type": "object", "properties": {
            "date": _DATE,
            "which": {"type": "string", "enum": ["today", "all"] + list(prayer_cards.GROUPS), "default": "today"},
        }, "additionalProperties": False},
        "annotations": {"title": "Get prayer cards", "readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "save_card_verses",
        "title": "Save each card's verse for the day",
        "description": "Save the verse you picked for each of the day's prayer cards (from get_prayer_cards), so "
                       "each card shows it that day. Call it when you save the morning devotion. Sending a card "
                       "again for the same date replaces its verse. Use the same translation as the devotion.",
        "inputSchema": {"type": "object", "properties": {
            "date": _DATE,
            "verses": {"type": "array", "minItems": 1, "maxItems": 40, "items": {
                "type": "object", "properties": {
                    "card_id": {"type": "integer"},
                    "verse_ref": {"type": "string", "maxLength": prayer_cards.VERSE_REF_MAX},
                    "verse_text": {"type": "string", "maxLength": prayer_cards.VERSE_TEXT_MAX},
                }, "required": ["card_id", "verse_ref"], "additionalProperties": False}},
        }, "required": ["verses"], "additionalProperties": False},
        "annotations": {"title": "Save card verses", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "save_prayer_card",
        "title": "Add or change a prayer card",
        "description": "Add a prayer card (no id) or change one (id from get_prayer_cards; only the fields you "
                       "send change). A card is just Glad's prayer in her own words, kept to a line or two: no "
                       "title, no verse (the devotion picks verses). Ask which day if she didn't say, or 'daily' "
                       "if she prays it every day. retire true sets a card down (answered, or done praying it) "
                       "ONLY after Glad says so; it can be brought back on the page. This tool can't delete a card.",
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "integer"},
            "prayer": {"type": "string", "maxLength": prayer_cards.ASK_MAX, "description": "Her prayer, her words, with her line breaks kept."},
            "day": _CARD_DAY,
            "retire": {"type": "boolean", "description": "Only after Glad says to retire it."},
            "retired_note": {"type": "string", "maxLength": prayer_cards.NOTE_MAX,
                             "description": "What happened, in her words (optional)."},
        }, "additionalProperties": False},
        "annotations": {"title": "Save prayer card", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "mark_cards_prayed",
        "title": "Mark prayer cards prayed",
        "description": "Mark cards as prayed for a day (the Amen tap on the page) after Glad has prayed them "
                       "with you. Marking one twice changes nothing.",
        "inputSchema": {"type": "object", "properties": {
            "date": _DATE,
            "card_ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 40},
        }, "required": ["card_ids"], "additionalProperties": False},
        "annotations": {"title": "Mark cards prayed", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
]
CARD_TOOLS = ("get_prayer_cards", "save_card_verses", "save_prayer_card", "mark_cards_prayed")

_PLAN_DATE = {"type": "string", "format": "date", "description": "A day from 2027 on, YYYY-MM-DD (future days are fine)."}
TOOLS += [
    {
        "name": "get_planner_tasks",
        "title": "Get planner tasks",
        "description": "Glad's Planner tasks for one day (date, default today) or a range up to 31 days "
                       "(date to end_date), in the planner's order, as the Planner page and Today show them. Each "
                       "task: id, text, finish (what done looks like), minutes, area (one letter), key (a must-do), "
                       "mine (one she added), edited, done.",
        "inputSchema": {"type": "object", "properties": {
            "date": _PLAN_DATE, "end_date": _PLAN_DATE,
        }, "additionalProperties": False},
        "annotations": {"title": "Get planner tasks", "readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "save_planner_task",
        "title": "Save a planner task",
        "description": "Add a task of Glad's own (no id: date and text needed; minutes default 15; area = copy the "
                       "letter from a task of the same kind) or change one (id from get_planner_tasks): new text, "
                       "minutes, or date to move it. remove true takes it off the planner; restore true puts a planned "
                       "task back the way the planner had it (undoes a change or a remove). Only what Glad asked for.",
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "string"},
            "year": {"type": "integer", "description": "With id: the planner year the task is in. Defaults to this year."},
            "date": _PLAN_DATE,
            "text": {"type": "string", "maxLength": planner.MAX_TEXT},
            "minutes": {"type": "integer", "minimum": 1, "maximum": 600},
            "finish": {"type": "string", "maxLength": planner.MAX_TEXT, "description": "New tasks only: what done looks like."},
            "area": {"type": "string", "pattern": "^[A-Z]$", "description": "New tasks only."},
            "remove": {"type": "boolean"},
            "restore": {"type": "boolean"},
        }, "additionalProperties": False},
        "annotations": {"title": "Save a planner task", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
]
TOOLS += [
    {
        "name": "save_gladcodes_post",
        "title": "Save a GladCodes post in the Planner",
        "description": "Rewrite one planned GladCodes post (a task whose text starts \"GladCodes: \", id from "
                       "get_planner_tasks) as planned: text, first line on screen (hook), what to film (show), and "
                       "optionally the caption, hashtags and a first comment to pin. Ticks and Glad's own edits stay. "
                       "Only when Glad asked for her GladCodes posting plan to change.",
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "string"},
            "year": {"type": "integer", "description": "The planner year. Defaults to this year."},
            "text": {"type": "string", "maxLength": planner.MAX_TEXT},
            "hook": {"type": "string", "maxLength": planner.MAX_TEXT},
            "show": {"type": "string", "maxLength": planner.MAX_TEXT},
            "caption": {"type": "string", "maxLength": planner.MAX_CAPTION},
            "tags": {"type": "string", "maxLength": planner.MAX_TEXT},
            "pin": {"type": "string", "maxLength": planner.MAX_TEXT},
        }, "required": ["id", "text", "hook", "show"], "additionalProperties": False},
        "annotations": {"title": "Save a GladCodes post", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
]
_ROWS = {"type": "array", "maxItems": shoot_plans.MAX_ITEMS, "items": {"type": "object"}}
_LINES = {"type": "array", "maxItems": shoot_plans.MAX_ITEMS, "items": {"type": "string"}}
TOOLS += [
    {
        "name": "save_shoot_plans",
        "title": "Save \"How to film it\" plans on Planner posts",
        "description": "Add or replace the shoot plan shown as \"How to film it\" on GladCodes and Genri Labs posts in "
                       "the Planner, one object per post, matched by date + brand (or task_id when a day has two posts "
                       "of one brand). Same shape as the video guide's month files: clips [{clip, film, angle}], edit "
                       "[{section, time, clip, words, voice, sound}] (the timed table), photos [{n, shoot, words}], "
                       "slides [{n, picture, words}], gemini [{id, title, prompt}] (full prompt text). In words, "
                       "**bold** is the key word, \" / \" a new line, `backticks` code. All are checked first; one bad "
                       "plan saves none. Only plans Glad asked for.",
        "inputSchema": {"type": "object", "properties": {
            "plans": {"type": "array", "minItems": 1, "maxItems": shoot_plans.MAX_PLANS, "items": {
                "type": "object", "properties": {
                    "date": {"type": "string", "format": "date"},
                    "brand": {"type": "string", "enum": list(shoot_plans.BRANDS)},
                    "task_id": {"type": "string"},
                    "type": {"type": "string"}, "format": {"type": "string"}, "hook": {"type": "string"},
                    "length": {"type": "string"}, "build": {"type": "string"}, "face": {"type": ["string", "null"]},
                    "setup": _LINES, "endings": _LINES, "notes": _LINES, "post": _LINES,
                    "clips": _ROWS, "edit": _ROWS, "photos": _ROWS, "slides": _ROWS,
                    "gemini": {"type": "array", "maxItems": shoot_plans.MAX_ITEMS, "items": {"type": ["object", "string"]}},
                }, "required": ["date", "brand"]}},
        }, "required": ["plans"], "additionalProperties": False},
        "annotations": {"title": "Save shoot plans", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
]
PLANNER_TOOLS = ("get_planner_tasks", "save_planner_task", "save_gladcodes_post", "save_shoot_plans")
_SUMMARY_PART = {"type": "string", "maxLength": day_summaries.MAX_TEXT}
TOOLS += [
    {
        "name": "save_day_summary",
        "title": "Save Today's summary",
        "description": "Save a short summary of Glad's day, from what she told you at night (often a voice note), "
                       "shown in the Planner's \"Today's summary\" tab. A few plain lines each, in her words where "
                       "you can: did = what she got done; in_the_way = what got in the way; tomorrow = what should "
                       "change tomorrow. About what she did, mostly career: leave feelings out (they belong in her "
                       "emotions summary). A day that already has one returns needs_choice: ask her, then call again "
                       "with if_exists replace or add. Saving never changes her tasks: suggest changes and use "
                       "save_planner_task only after she says yes.",
        "inputSchema": {"type": "object", "properties": {
            "date": _DATE,
            "did": _SUMMARY_PART,
            "in_the_way": _SUMMARY_PART,
            "tomorrow": _SUMMARY_PART,
            "if_exists": _IF_EXISTS,
        }, "required": ["did"], "additionalProperties": False},
        "annotations": {"title": "Save Today's summary", "readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "get_day_summaries",
        "title": "Get Today's summaries",
        "description": "Read Glad's daily summaries for one day (date, default today) or a range up to 31 days "
                       "(date to end_date), oldest first: date, did, in_the_way, tomorrow. Days without one are left "
                       "out. Use it to plan tomorrow, and on the last day of a month to read that month before "
                       "firming up the next one.",
        "inputSchema": {"type": "object", "properties": {
            "date": _DATE,
            "end_date": {"type": "string", "format": "date", "description": "Last day of the range, YYYY-MM-DD."},
        }, "additionalProperties": False},
        "annotations": {"title": "Get Today's summaries", "readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
    },
]
SUMMARY_TOOLS = ("save_day_summary", "get_day_summaries")


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _day(args, today: date) -> date:
    value = args.get("date")
    if value in (None, ""):
        return today
    try:
        day = date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        day = None
    if day is None:
        raise devotion.DevotionError("date must be YYYY-MM-DD")
    if day > today:
        raise devotion.DevotionError(f"date can't be in the future (today is {today.isoformat()})")
    return day


def _needs_choice_message(what):
    return (f"This day already has {what}. Nothing was changed. Ask Glad: replace it, or add the new one "
            f"below it? Then call again with if_exists set to \"replace\" or \"add\".")


def call_tool(name, args, today: date) -> dict:
    """Run a tool; returns its structured result. DevotionError = bad input."""
    if not isinstance(args, dict):
        raise devotion.DevotionError("arguments must be an object")
    if name == "save_prayer":
        day = _day(args, today)
        part = args.get("part")
        result = devotion.save_prayer(day, part, args.get("prayer_text"), args.get("if_exists") or "ask")
        if result.get("needs_choice"):
            return {"saved": False, "needs_choice": True, "date": day.isoformat(),
                    "existing_prayer": result["existing"],
                    "message": _needs_choice_message(f"{'a morning' if part == 'morning' else 'an evening'} prayer")}
        next_step = f"Call tag_desires for this prayer (date {day.isoformat()}, source {part})."
        if part == "evening":
            next_step += " Then ask Glad: 'Any praise report or something you're grateful for today?'"
        return {"saved": True, "date": day.isoformat(), "part": part, "added_below_existing": result["added"],
                "next_step": next_step}
    if name == "save_devotion":
        day = _day(args, today)
        result = devotion.save_devotion(day, args.get("chapters"), args.get("written_devotion"),
                                        args.get("infographic"), args.get("if_exists") or "ask")
        if result.get("needs_choice"):
            return {"saved": False, "needs_choice": True, "date": day.isoformat(),
                    "existing_bible_passage": result["existing_passage"],
                    "existing_devotion_title": result["existing_title"],
                    "message": _needs_choice_message("a devotion")}
        reminders.notify_ready("devotion_ready", day)
        return {"saved": True, "date": day.isoformat(), "bible_passage": result["bible_passage"],
                "chapters_recorded": result["chapters"], "added_below_existing": result["added"]}
    if name == "get_day":
        return devotion.get_day(_day(args, today))
    if name == "get_bible_progress":
        progress = devotion.bible_progress()
        return {"chapters_covered": progress["covered"], "total_chapters": progress["total"],
                "percent": progress["percent"], "books_started": progress["books_started"],
                "books_finished": progress["books_finished"], "chapters_by_book": progress["by_book"]}
    if name == "save_trivia":
        day = _day(args, today)
        result = trivia.save_trivia(day, args.get("cards"), args.get("if_exists") or "ask")
        if result.get("needs_choice"):
            return {"saved": False, "needs_choice": True, "date": day.isoformat(),
                    "existing_cards": result["existing"], "message": _needs_choice_message("trivia")}
        reminders.notify_ready("trivia_ready", day)
        return {"saved": True, "date": day.isoformat(), "cards_that_day": result["cards"],
                "added_below_existing": result["added"]}
    if name == "get_trivia":
        day = _day(args, today)
        return {"date": day.isoformat(), "cards": trivia.get_trivia(day)}
    if name == "list_applications":
        folder = {"resume_folder": Config.JOB_RESUME_FOLDER_URL} if Config.JOB_RESUME_FOLDER_URL else {}
        if args.get("id") is not None:
            job_id = args["id"]
            if not isinstance(job_id, int) or isinstance(job_id, bool):
                raise jobs.JobError("id must be a number from list_applications")
            row = jobs.get_application(job_id)
            if row is None:
                raise jobs.JobError(f"No application with id {job_id}")
            return {"returned": 1, "applications": [jobs.serialize(row, full=True)], **folder}
        rows = jobs.list_applications(args.get("status"), args.get("company"), args.get("limit") or 200)
        out = {"counts": jobs.status_counts(), "returned": len(rows),
               "applications": [jobs.serialize(r) for r in rows], **folder}
        search = jobs.manual_search_state()
        if search["pending"]:
            out["manual_search_requested"] = search["requested_at"].isoformat() + "Z"
        return out
    if name == "finish_manual_search":
        jobs.finish_manual_search()
        return {"saved": True, "message": "Manual search marked done. Tell Glad what you found."}
    if name == "add_application":
        data = {k: v for k, v in args.items() if k != "allow_duplicate"}
        result = jobs.add_application(data, today, bool(args.get("allow_duplicate")))
        if result.get("duplicate") and result["existing"].get("status") == jobs.SKIPPED_STATUS:
            return {"saved": False, "duplicate": True, "existing": jobs.serialize(result["existing"]),
                    "message": "Glad skipped an opening with this company and title. Nothing was added yet. "
                               "Compare the two (job link or job ID, location, posted date; read the skipped one "
                               "in full with list_applications id). If it is the exact same opening, even on "
                               "another job board, leave it skipped. If it is a different opening, call "
                               "add_application again with allow_duplicate true."}
        if result.get("duplicate"):
            return {"saved": False, "duplicate": True, "existing": jobs.serialize(result["existing"]),
                    "message": "This company and role is already in the tracker. Nothing was added. "
                               "Use update_application with this id instead."}
        out = {"saved": True, "id": result["id"]}
        if not (args.get("job_description") or "").strip():
            out["next_step"] = ("job_description is missing. Open the posting on the employer's page and save its "
                                "full text with update_application (id %d, job_description) now." % result["id"])
        return out
    if name == "update_application":
        job_id = args.get("id")
        if not isinstance(job_id, int) or isinstance(job_id, bool):
            raise jobs.JobError("id must be a number from list_applications")
        row = jobs.update_from_claude(job_id, {k: v for k, v in args.items() if k != "id"}, today)
        if row is None:
            raise jobs.JobError(f"No application with id {job_id}")
        return {"saved": True, "application": jobs.serialize(row)}
    if name == "get_resume_sources":
        include = args.get("include_text", True)
        return resume_sources.summary(include_text=include is not False)
    if name == "set_resume_source":
        field = args.get("field")
        resume_sources.set_field(field, text=args.get("text"), docx_base64=args.get("docx_base64"),
                                 file_name=args.get("file_name"), synced_by=args.get("synced_by"))
        return {"saved": True, "field": field, **resume_sources.summary(include_text=False)}
    if name == "publish_master_resume":
        resume_sources.publish_master(args.get("docx_base64"), args.get("pdf_base64"), args.get("file_name"),
                                      args.get("synced_by"), current_app.config["UPLOAD_FOLDER"])
        return {"saved": True, "message": "Published: Resume sources has the new master and the public resume "
                                          "download is the PDF.", **resume_sources.summary(include_text=False)}
    if name in FAITH_TOOLS:
        return _faith_tool(name, args, today)
    if name in CARD_TOOLS:
        return _card_tool(name, args, today)
    if name in PLANNER_TOOLS:
        return _planner_tool(name, args, today)
    if name in SUMMARY_TOOLS:
        return _summary_tool(name, args, today)
    raise RpcError(-32602, f"Unknown tool: {name}")


FAITH_TOOLS = ("list_desires", "tag_desires", "get_unscanned", "save_praise_report", "save_grateful",
               "link_answer", "update_desire", "close_door")


def _desire_id(args, key="desire_id"):
    value = args.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise faithfulness.FaithError(f"{key} must be a number from list_desires")
    return value


def _faith_tool(name, args, today):
    """The Faithfulness Journal tools; all data access is services/faithfulness.py."""
    if name == "list_desires":
        return {"desires": faithfulness.compact_list(today, include_answered=bool(args.get("include_answered")))}
    if name == "tag_desires":
        day = _day(args, today)
        source = args.get("source")
        ref = faithfulness.source_ref(source, args.get("praise_report_id"))
        result = faithfulness.tag_item(day, source, ref, args.get("mentions"))
        out = {"saved": True, **result, "desires": faithfulness.compact_list(today)}
        if result.get("closed_doors_mentioned"):
            names = ", ".join(d["title"] for d in result["closed_doors_mentioned"])
            out["ask_glad"] = f"You marked {names} as a closed door. Ask Glad: 'Should I reopen it?' " \
                              "If yes, call update_desire with status praying."
        return out
    if name == "get_unscanned":
        limit = args.get("limit", 10)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 25:
            raise faithfulness.FaithError("limit must be 1 to 25")
        items, waiting = faithfulness.unscanned_items(limit)
        return {"items": items, "remaining": waiting - len(items), "desires": faithfulness.compact_list(today)}
    if name == "save_praise_report":
        day = _day(args, today)
        report_id, added = faithfulness.save_day_praise(day, args.get("text"), created_by="duet")
        return {"saved": True, "praise_report_id": report_id, "date": day.isoformat(), "added_below_existing": added,
                "praying_for": faithfulness.compact_list(today, only_praying=True),
                "next_step": "If it might answer one of these, ask Glad 'Is this an answer to your prayer for ___?'. "
                             f"Then call tag_desires (source praise, praise_report_id {report_id})."}
    if name == "save_grateful":
        day = _day(args, today)
        result = faithfulness.save_grateful(day, args.get("text"), args.get("if_exists") or "ask")
        if result.get("needs_choice"):
            return {"saved": False, "needs_choice": True, "date": day.isoformat(),
                    "existing_grateful_list": result["existing"], "message": _needs_choice_message("a grateful list")}
        return {"saved": True, "date": day.isoformat(), "added_below_existing": result["added"],
                "next_step": f"Then call tag_desires (source grateful, date {day.isoformat()})."}
    if name == "close_door":
        desire_id = _desire_id(args)
        day = _day(args, today)
        target = args.get("redirected_to_id")
        if target is not None and (not isinstance(target, int) or isinstance(target, bool)):
            raise faithfulness.FaithError("redirected_to_id must be a number from list_desires")
        return {"saved": True, **faithfulness.close_door(desire_id, day, args.get("words"), target)}
    if name == "link_answer":
        desire_id = _desire_id(args)
        day = _day(args, today)
        source = args.get("source")
        particular = args.get("particular")
        if particular is not None and not isinstance(particular, bool):
            raise faithfulness.FaithError("particular must be true or false")
        ref = faithfulness.source_ref(source, args.get("praise_report_id")) if source in faithfulness.SOURCES else 0
        result = faithfulness.link_answer(desire_id, day, source, ref, particular, args.get("note"), created_by="duet")
        return {"saved": True, **result}
    # update_desire
    desire_id = _desire_id(args)
    if args.get("merge_into_id") is not None:
        result = faithfulness.merge_desires(_desire_id(args, "merge_into_id"), desire_id)
        return {"saved": True, "merged_into": result["kept"], "title": result["title"]}
    if args.get("status") == "closed":
        raise faithfulness.FaithError("To mark a closed door, use close_door (only after Glad says yes)")
    want = args["want_level"] if "want_level" in args else faithfulness.KEEP
    row = faithfulness.update_desire(desire_id, today, title=args.get("title"), kind=args.get("kind"),
                                     want_override=want, status=args.get("status"))
    if row is None:
        raise faithfulness.FaithError(f"No desire with id {desire_id}")
    if "redirected_to_id" in args:
        target = args["redirected_to_id"]
        if target is not None and (not isinstance(target, int) or isinstance(target, bool)):
            raise faithfulness.FaithError("redirected_to_id must be a number, or 0 to clear it")
        faithfulness.set_redirect(desire_id, target or None)
    match = [d for d in faithfulness.compact_list(today, include_answered=True) if d["id"] == desire_id]
    return {"saved": True, "desire": match[0] if match else {"id": desire_id, "title": row["title"]}}


def _card_id(value, key="id"):
    if not isinstance(value, int) or isinstance(value, bool):
        raise prayer_cards.CardError(f"{key} must be a number from get_prayer_cards")
    return value


def _card_tool(name, args, today):
    """Prayer Cards tools; all data access is services/prayer_cards.py. No
    tool deletes a card (retire only, after Glad says so)."""
    if name == "get_prayer_cards":
        return prayer_cards.for_duet(_day(args, today), args.get("which") or "today")
    if name == "mark_cards_prayed":
        day = _day(args, today)
        ids = args.get("card_ids")
        if not isinstance(ids, list) or not ids or len(ids) > 40:
            raise prayer_cards.CardError("card_ids must be a list of 1 to 40 ids from get_prayer_cards")
        marked, unknown = [], []
        for value in ids:
            card_id = _card_id(value, "card_ids")
            (marked if prayer_cards.mark_prayed(card_id, day) else unknown).append(card_id)
        out = {"saved": bool(marked), "date": day.isoformat(), "marked": marked}
        if unknown:
            out["not_found_or_retired"] = unknown
        return out
    if name == "save_card_verses":
        day = _day(args, today)
        result = prayer_cards.save_verses(day, args.get("verses"))
        out = {"saved": bool(result["saved"]), "date": day.isoformat(), "cards_with_verse": result["saved"]}
        if result["unknown"]:
            out["not_found_or_retired"] = result["unknown"]
        return out
    # save_prayer_card: just the prayer and the day (no title, no verse)
    fields = {k: v for k, v in args.items() if k == "day"}
    if "prayer" in args:
        fields["ask"] = args["prayer"]
        fields["title"] = ""
    card_id = args.get("id")
    if card_id is None:
        if args.get("retire"):
            raise prayer_cards.CardError("retire needs the id of an existing card")
        new_id = prayer_cards.create_card(fields, today)
        return {"saved": True, "created": True, "card": prayer_cards.serialize(prayer_cards.get_card(new_id, today))}
    card_id = _card_id(card_id)
    if prayer_cards.get_card(card_id) is None:
        raise prayer_cards.CardError(f"No prayer card with id {card_id}")
    if fields:
        prayer_cards.update_card(card_id, fields, partial=True)
    if args.get("retire"):
        prayer_cards.retire_card(card_id, args.get("retired_note"))
    card = prayer_cards.get_card(card_id, today)
    return {"saved": True, "retired": bool(card.get("retired_at")), "card": prayer_cards.serialize(card)}


def _plan_day(value, default, name="date"):
    if value is None:
        return default
    day = planner.plan_day(value)
    if day is None:
        raise planner.PlannerError(f"{name} must be a day from {planner.FIRST_YEAR} on, YYYY-MM-DD")
    return day


def _planner_tool(name, args, today):
    """Planner tools; all data access is services/planner.py (shoot plans: services/shoot_plans.py)."""
    if name == "save_shoot_plans":
        return shoot_plans.save_plans(args.get("plans"))
    if name == "get_planner_tasks":
        start = _plan_day(args.get("date"), max(today, date(planner.FIRST_YEAR, 1, 1)))
        end = _plan_day(args.get("end_date"), start, "end_date")
        if end < start or (end - start).days > 30:
            raise planner.PlannerError("end_date must be on or after date, at most 31 days")
        if not planner.tasks_ready(start.year):
            return {"days": [], "message": "The planner's tasks aren't on the site yet. Ask Glad to open the "
                                          f"{start.year} Planner page once, then try again."}
        # Read once per year, not once per day (a range can cross New Year).
        known = {year: (planner.merged_docs(year), planner_goals.extras(year), planner.year_info(year))
                 for year in range(start.year, end.year + 1)}
        days = []
        for day in planner.days_between(start, end):
            tasks = [{"id": t["id"], "text": t.get("t"), "finish": t.get("f"), "minutes": t.get("m"),
                      "area": t.get("a"), "key": bool(t.get("key")), "mine": bool(t.get("mine")),
                      "edited": bool(t.get("ed")), "done": t["done"]} for t in planner.day_tasks(day, *known[day.year])]
            days.append({"date": day.isoformat(), "tasks": tasks})
        return {"days": days}
    if name == "save_gladcodes_post":
        year = args.get("year") or max(planner.FIRST_YEAR, today.year)
        if planner.clean_year(year, 0) != year:
            raise planner.PlannerError(f"year must be a number from {planner.FIRST_YEAR} on")
        result = planner.save_post(args.get("id"), year, args.get("text"), args.get("hook"), args.get("show"),
                                   args.get("caption"), args.get("tags"), args.get("pin"))
        return {"saved": True, "id": args.get("id"), **result}
    # save_planner_task
    task_id = args.get("id")
    if task_id is None:
        if args.get("remove") or args.get("restore"):
            raise planner.PlannerError("remove and restore need the id of a task")
        new_id = planner.add_task(args.get("date"), args.get("text"), args.get("minutes"),
                                  args.get("finish"), args.get("area"))
        return {"saved": True, "created": True, "id": new_id}
    year = args.get("year") or max(planner.FIRST_YEAR, today.year)
    if planner.clean_year(year, 0) != year:
        raise planner.PlannerError(f"year must be a number from {planner.FIRST_YEAR} on")
    result = planner.change_task(task_id, year, args.get("date"), args.get("text"), args.get("minutes"),
                                 bool(args.get("remove")), bool(args.get("restore")))
    return {"saved": True, "id": task_id, **result}


def _summary_tool(name, args, today):
    """Today's summary tools; all data access is services/day_summaries.py."""
    day = _day(args, today)
    if name == "get_day_summaries":
        end = _day({"date": args.get("end_date")}, today) if args.get("end_date") not in (None, "") else day
        day_summaries.check_range(day, end)
        return {"summaries": day_summaries.between(day, end)}
    result = day_summaries.save(day, args.get("did"), args.get("in_the_way"), args.get("tomorrow"),
                                args.get("if_exists") or "ask")
    if result["needs_choice"]:
        return {"saved": False, "needs_choice": True, "date": day.isoformat(), "existing_summary": result["existing"],
                "message": _needs_choice_message("a summary")}
    return {"saved": True, "date": day.isoformat(), "added_below_existing": result["added"],
            "next_step": "Read tomorrow with get_planner_tasks and suggest changes. Change a task with "
                         "save_planner_task only after Glad says yes."}


def _tool_result(data, is_error=False):
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if isinstance(data, dict):
        result["structuredContent"] = data
    return result


def _dispatch(method, params, today_fn):
    if method == "initialize":
        asked = params.get("protocolVersion")
        return {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "glad.codes devotions", "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name = params.get("name")
        try:
            return _tool_result(call_tool(name, params.get("arguments") or {}, today_fn()))
        except (devotion.DevotionError, trivia.TriviaError, jobs.JobError,
                faithfulness.FaithError, resume_sources.SourceError, prayer_cards.CardError,
                planner.PlannerError, shoot_plans.PlanError, day_summaries.SummaryError) as err:
            return _tool_result(str(err), is_error=True)
    raise RpcError(-32601, f"Method not found: {method}")


def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle_one(message, today_fn):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        if isinstance(message, dict) and "method" not in message and ("result" in message or "error" in message):
            return None  # a response to us; we never send requests, so ignore
        return _error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid Request")
    if "id" not in message:
        return None  # notification (e.g. notifications/initialized): no reply
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(message["id"], -32602, "params must be an object")
    try:
        return {"jsonrpc": "2.0", "id": message["id"], "result": _dispatch(message["method"], params, today_fn)}
    except RpcError as err:
        return _error(message["id"], err.code, err.message)


def handle(body, today_fn):
    """A JSON-RPC message or batch → the reply (None when nothing to send)."""
    if isinstance(body, list):
        replies = [r for r in (handle_one(m, today_fn) for m in body) if r is not None]
        return replies or None
    return handle_one(body, today_fn)
