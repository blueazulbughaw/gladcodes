#!/usr/bin/env python3
"""Gemini trivia agent: once a day, ask Gemini for 3 trivia cards (STEM,
Money, Bible) and save them to glad.codes next to Duet's, marked "by Gemini".

Runs from cron on the Namecheap server (installed by .cpanel.yml). Python 3.9,
standard library only, so it needs nothing installed.

One job only. It talks to exactly two places:
  - Gemini (generativelanguage.googleapis.com): sends only the prompt below
    and the list of past card titles. No personal data.
  - glad.codes /gc-admin/track/trivia, with its own bearer key: reads past
    titles and saves today's cards once. It never gets the database password.

Safety rules: one Gemini call per topic with at most 1 retry; it stops if
today's Gemini cards already exist (the server refuses a second save too);
all 3 cards are saved together or not at all; every run writes one line to a
log outside the web folder, with the token count, never the card text.

Settings live in ~/.gladcodes-gemini.env (outside public_html and the repo;
see scripts/gemini_trivia.env.example). GEMINI_TRIVIA_ENABLED must be "true"
or the script logs "disabled" and exits.

Run by hand:  python3 scripts/gemini_trivia.py
"""
import json
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

DEFAULT_ENV_FILE = "~/.gladcodes-gemini.env"
DEFAULT_LOG_FILE = "~/logs/gemini_trivia.log"
DEFAULT_SITE_URL = "https://glad.codes/gc-admin/track/trivia"
# Used only when the settings file has no GEMINI_MODEL line. When Google
# retires a model, change GEMINI_MODEL in ~/.gladcodes-gemini.env (no deploy).
DEFAULT_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
USER_AGENT = "gladcodes-trivia-agent/1.0"

ATTEMPTS_PER_TOPIC = 2          # one call + at most one retry
RETRY_PAUSE_SECONDS = 15        # free tier allows only a few calls a minute
GEMINI_TIMEOUT_SECONDS = 120
SITE_TIMEOUT_SECONDS = 30
MAX_TITLE = 200                 # same limits the site enforces (services/trivia.py)
MAX_BODY = 3000
MIN_LINES, MAX_LINES = 6, 8
MIN_LINES_AFTER_CLEANUP = 5     # a card that lost say-lines is still saved with 5+ lines


class AgentError(Exception):
    """A failure that stops the run; the message is safe to log (no card text)."""


class CardError(AgentError):
    """Gemini's card broke a format rule (worth one retry)."""


# --- settings and log ---------------------------------------------------------

def load_settings(path):
    """KEY=VALUE lines; blank lines and # comments ignored; quotes stripped.
    A missing file gives {} (which means disabled)."""
    settings = {}
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                settings[key.strip()] = value.strip().strip('"').strip("'")
    except FileNotFoundError:
        return {}
    return settings


def is_enabled(settings):
    return settings.get("GEMINI_TRIVIA_ENABLED", "").strip().lower() == "true"


def write_log(path, status, detail="", tokens=None):
    """One line per run: local time | status | detail | tokens."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    parts = [stamp, status, detail]
    if tokens is not None:
        parts.append(f"tokens={tokens}")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(" | ".join(p for p in parts if p) + "\n")


def file_is_private(path):
    """False when others on the server could read the settings file."""
    try:
        return not (os.stat(path).st_mode & (stat.S_IRWXG | stat.S_IRWXO))
    except OSError:
        return True


# --- the prompt ---------------------------------------------------------------

# Glad's trivia rules, the same ones Claude Duet follows, word for word where
# possible. Only these rules, today's date and past titles go to Gemini.
STYLE_RULES = """PURPOSE: Instead of scrolling social media, Glad wants to learn something new each day that she can discuss, and know how to say it. She is not a native English speaker, so use plain, simple English and short sentences. Avoid piling up names.

Go IN DEPTH, story style: the person, the history and where the idea came from, not random facts. Never invent a date or a fact. If you are not sure of something, leave it out.

FORMAT: The card has a title like "PREFIX: ..." (for example "STEM: Hedy Lamarr and Bluetooth"), then ONE flat Markdown list of 6 to 8 lines. The FIRST line is "- **Did you know?** ..." with an easy, interesting conversation opener she can say out loud. Every other line is "- **Headline:** text" (one or two short sentences; put your own short headline in place of the word Headline). Do NOT add any line that suggests words for her to say, in any wording ("Try saying", "You can say", "Say this", "Ask a friend", or anything like it). The "Did you know?" line is the only opener: right after "**Did you know?**" write the fact itself, never "You can say" or any other lead-in. No empty lines, no nested bullets, no prose paragraphs. No asterisks or other Markdown in the title.

Reply with only a JSON object, nothing before or after it: {"title": "...", "body": "..."}. The body is the Markdown list, with its lines separated by single newlines."""

DATE_RULE = ("DATE: If something real happened on today's date that fits, use it. If not, pick freely. "
             "Never invent a date or a fact.")

TOPICS = {
    "stem": {
        "prefix": "STEM",
        "rules": ("TOPIC: STEM: science, technology, engineering or mathematics. Tech is her main interest, "
                  "including the history of AI and big tech companies. No recent news.\n" + DATE_RULE),
        # Only when GEMINI_SEARCH=true (off by default: free keys can't search).
        "search": "You may use Google Search, but only to check your facts.",
    },
    "money": {
        "prefix": "Money",
        "rules": ("TOPIC: Money (money, investing and business): broad, for example investing, taxes, stocks, "
                  "market bubbles, shorting, economics, entrepreneurship. Say where the idea came from AND what it "
                  "is for in real life, with a simple example. Explain ideas; never tell her to buy or sell "
                  "anything.\n" + DATE_RULE),
    },
    "bible": {
        "prefix": "Bible",
        "rules": ("TOPIC: The Bible in depth: a book, story or passage, with its setting, who wrote it, where he "
                  "was, why he wrote it and the problems behind it. Cite chapter and verse.\n"
                  "BIBLE RULE (always wins): The Bible is the only source of truth. Every claim must be backed by "
                  "a cited verse. Facts such as what a Hebrew, Greek or Latin word means, and what theologians or "
                  "scholars conclude, are fine, but only when you also say WHY they reached it, pointing to the "
                  "verses or text their reasoning comes from; label it as their view. Never mention feast days, "
                  "saints' days, Advent or other church seasons, the church calendar, saint titles, what churches "
                  "read or sing, church traditions, legends, or stories from later church writers. Leave out "
                  "Jewish festival customs not described in the Bible. Do not pick a topic because of a church "
                  "holiday or feast day or because of today's date."),
    },
}
TOPIC_ORDER = ("stem", "money", "bible")
PACIFIC = "America/Los_Angeles"


def pacific_day_text(now=None):
    """Today in Pacific time, e.g. "Friday, January 1, 2027", or None if the
    server has no timezone data (the site's date is used instead)."""
    try:
        from zoneinfo import ZoneInfo
        now = now or datetime.now(ZoneInfo(PACIFIC))
    except Exception:
        return None
    return f"{now:%A}, {now:%B} {now.day}, {now.year}"


def build_prompt(topic, titles, today, grounded=False, last_error=None):
    """(system text, user text) for one topic. Only rules, today's date and
    past titles: nothing personal."""
    spec = TOPICS[topic]
    system = STYLE_RULES.replace("PREFIX", spec["prefix"])
    rules = spec["rules"]
    if grounded:
        rules += " " + spec["search"]
    done = "\n".join("- " + t for t in titles) or "- (none yet)"
    user = (f"Today is {today} (Pacific time).\n{rules}\n\n"
            f"Topics already done, never repeat any of them or write about the same subject:\n{done}")
    if last_error:
        user += f"\n\nYour last reply was rejected because: {last_error}. Follow every format rule exactly."
    return system, user


# --- checking Gemini's card ---------------------------------------------------

FIRST_LINE = re.compile(r"^- \*\*Did you know\?\*\* \S")
HEADLINE = re.compile(r"^- \*\*[^*\n]{1,80}:\*\* \S")
# A line that suggests words for Glad to say, in any wording (by request: the
# "Did you know?" line is the only opener). Such lines are deleted before the
# card is saved (strip_say_lines): a headline that starts like "You can say",
# "Say this", "As a friend", "Ask a friend", "Try it", or text with one of
# these phrases.
SAY_HEADLINE = re.compile(
    r"^- \*\*(say|ask|tell|try|share|quote|repeat|use this|you (can|could|might|may)|as a friend|"
    r"conversation)\b[^*\n]*:\*\*", re.IGNORECASE)
SAY_PHRASE = re.compile(
    r"\b(try (saying|asking|telling|this)|you (can|could|might|may) (say|ask|tell|mention|share)|"
    r"say something like|say this|ask (a|your) (friend|friends|colleague|coworker|family|partner)|"
    r"tell (a|your) (friend|friends|colleague|coworker|family)|conversation (starters?|openers?)|"
    r"ask someone|tell someone|talking points?|next time (someone|you)|in your own words|out loud)\b",
    re.IGNORECASE)
# Lead-in words at the start of the "Did you know?" text, e.g.
# "- **Did you know?** You can say: ...": only these words are cut; the line stays.
OPENER_LEAD_IN = re.compile(
    r"^(you (can|could|might|may) (say|ask)( this)?|try (saying|asking)( this)?|say this|"
    r"(ask|tell) (a|your) friends?|as a friend|ask someone|conversation (starter|opener))\s*[:,\-\u2013\u2014]?\s*",
    re.IGNORECASE)
OPENER = "- **Did you know?** "
VERSE = re.compile(r"\b\d{1,3}:\d{1,3}\b")
CHURCH_WORDS = re.compile(
    r"\b(feast days?|saints?'? days?|advent|lenten|liturgical|church (calendar|seasons?|traditions?)|"
    r"according to tradition|tradition (says|holds|tells)|legends?)\b", re.IGNORECASE)
SAINT_TITLE = re.compile(r"\b(Saint|St\.) [A-Z]")  # "Saint Paul", "St. John": no saint titles


def parse_card(text):
    """Gemini's reply text -> {"title", "body"}. Tolerates ```json fences."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise CardError("reply was not JSON")
    try:
        card = json.loads(text[start:end + 1])
    except ValueError:
        raise CardError("reply was broken JSON") from None
    if not isinstance(card, dict) or not isinstance(card.get("title"), str) or not isinstance(card.get("body"), str):
        raise CardError("JSON needs a text title and a text body")
    return {"title": card["title"].strip(), "body": card["body"].strip().replace("\r\n", "\n")}


def strip_say_lines(card):
    """Delete every line after the first that suggests words for Glad to say,
    and cut such lead-in words at the start of the "Did you know?" line
    (which is otherwise kept as it is). -> (cleaned card, lines deleted)."""
    lines = card["body"].split("\n")
    first, rest = lines[0], lines[1:]
    if first.startswith(OPENER):
        text = OPENER_LEAD_IN.sub("", first[len(OPENER):], count=1)
        if text:
            first = OPENER + text[0].upper() + text[1:]
    kept = [line for line in rest if not (SAY_HEADLINE.match(line) or SAY_PHRASE.search(line))]
    return dict(card, body="\n".join([first] + kept)), len(rest) - len(kept)


def check_card(card, topic, titles, min_lines=MIN_LINES):
    """Raise CardError naming the first broken rule. min_lines drops to
    MIN_LINES_AFTER_CLEANUP when say-lines were deleted from the card."""
    prefix = TOPICS[topic]["prefix"] + ": "
    title, body = card["title"], card["body"]
    if not title.startswith(prefix) or len(title) <= len(prefix):
        raise CardError(f'title must start with "{prefix}"')
    if "*" in title or "\n" in title or len(title) > MAX_TITLE:
        raise CardError("title must be one short line with no asterisks")
    if title.lower() in {t.lower() for t in titles}:
        raise CardError("title repeats a topic already done")
    if len(body) > MAX_BODY:
        raise CardError(f"body is longer than {MAX_BODY} characters")
    lines = body.split("\n")
    if not min_lines <= len(lines) <= MAX_LINES:
        raise CardError(f"body must be {min_lines} to {MAX_LINES} lines (it had {len(lines)})")
    if not FIRST_LINE.match(lines[0]):
        raise CardError('line 1 must start with "- **Did you know?** "')
    for number, line in enumerate(lines[1:], start=2):
        if not HEADLINE.match(line):
            raise CardError(f'line {number} must be "- **Headline:** text" with no empty lines or nesting')
    if topic == "bible":
        if len(VERSE.findall(body)) < 2:
            raise CardError("Bible card must cite chapter and verse for its claims")
        if CHURCH_WORDS.search(body) or SAINT_TITLE.search(body) or SAINT_TITLE.search(title):
            raise CardError("Bible card must not mention feast days, church seasons, saint titles, traditions or legends")


# --- HTTP ---------------------------------------------------------------------

def http_json(method, url, headers, payload=None, timeout=30):
    """(status, parsed JSON or {}) for any HTTP status; raises AgentError on
    network failure."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method,
                                     headers=dict(headers, **{"User-Agent": USER_AGENT,
                                                              "Content-Type": "application/json"}))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise AgentError(f"could not reach {url.split('/')[2]}: {type(exc).__name__}") from None
    try:
        return status, json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        return status, {}


def model_name(settings):
    """GEMINI_MODEL from the settings file, or DEFAULT_MODEL when it's missing or blank."""
    return (settings.get("GEMINI_MODEL") or "").strip() or DEFAULT_MODEL


def ask_gemini(settings, system, user, grounded, http=http_json):
    """One generateContent call -> (reply text, total tokens)."""
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": 0.9},
    }
    if grounded:
        # Search grounding can't be combined with a JSON schema, so the JSON
        # is asked for in the prompt and parse_card pulls it out.
        body["tools"] = [{"google_search": {}}]
    else:
        body["generationConfig"].update({
            "responseMimeType": "application/json",
            "responseSchema": {"type": "OBJECT",
                               "properties": {"title": {"type": "STRING"}, "body": {"type": "STRING"}},
                               "required": ["title", "body"]},
        })
    status, reply = http("POST", GEMINI_URL.format(model=model_name(settings)),
                         {"x-goog-api-key": settings["GEMINI_API_KEY"]}, body, GEMINI_TIMEOUT_SECONDS)
    tokens = (reply.get("usageMetadata") or {}).get("totalTokenCount") or 0
    if status != 200:
        message = ((reply.get("error") or {}).get("message") or "")[:160]
        raise AgentError(f"Gemini HTTP {status} {message}".strip())
    candidates = reply.get("candidates") or []
    if not candidates:
        reason = (reply.get("promptFeedback") or {}).get("blockReason") or "no answer"
        raise CardError(f"Gemini gave no card ({reason})")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    return text, tokens


def make_card(settings, topic, titles, today, http=http_json, pause=time.sleep):
    """One topic's card: at most ATTEMPTS_PER_TOPIC Gemini calls.
    -> (card, tokens used, note). Only with GEMINI_SEARCH=true does STEM's
    first call use Google Search (to check facts); its retry never does. The
    note names the path that ran, for the log (e.g. "stem (no search; search
    failed: ...)")."""
    tokens, last_error, search_error = 0, None, None
    for attempt in range(ATTEMPTS_PER_TOPIC):
        grounded = topic == "stem" and attempt == 0 and settings.get("GEMINI_SEARCH", "false").strip().lower() == "true"
        if attempt:
            pause(RETRY_PAUSE_SECONDS)
        system, user = build_prompt(topic, titles, today, grounded, last_error)
        try:
            text, used = ask_gemini(settings, system, user, grounded, http)
            tokens += used
            card, removed = strip_say_lines(parse_card(text))
            check_card(card, topic, titles, MIN_LINES_AFTER_CLEANUP if removed else MIN_LINES)
            if grounded:
                note = "stem+search"
            elif search_error:
                note = f"stem (no search; search failed: {search_error[:80]})"
            else:
                note = f"{topic}{' (retry)' if attempt else ''}"
            if removed:
                note += f" (deleted {removed} say line{'s' if removed > 1 else ''})"
            return card, tokens, note
        except AgentError as exc:
            last_error = str(exc)
            if grounded:
                search_error = last_error
    raise AgentError(f"{topic}: {last_error}")


# --- the run ------------------------------------------------------------------

def run(settings, http=http_json, pause=time.sleep):
    """-> (status, detail, tokens). status: ok, skipped or error."""
    for key in ("GEMINI_API_KEY", "GEMINI_TRIVIA_TOKEN"):
        if not settings.get(key):
            return "error", f"{key} is missing from the settings file", None
    site = settings.get("GEMINI_TRIVIA_URL") or DEFAULT_SITE_URL
    auth = {"Authorization": "Bearer " + settings["GEMINI_TRIVIA_TOKEN"]}

    status, state = http("GET", site, auth, None, SITE_TIMEOUT_SECONDS)
    if status != 200 or not state.get("ok"):
        return "error", f"glad.codes answered {status} (check the key and address)", None
    if state.get("done_today"):
        return "skipped", f"today's Gemini cards already saved ({state.get('date')})", None
    titles = [t for t in state.get("titles") or [] if isinstance(t, str)]
    today = state.get("date")
    prompt_day = pacific_day_text() or today  # Gemini gets today in Pacific time

    cards, notes, tokens = [], [], 0
    for topic in TOPIC_ORDER:
        try:
            card, used, note = make_card(settings, topic, titles + [c["title"] for c in cards], prompt_day, http, pause)
        except AgentError as exc:
            return "error", f"nothing saved: {exc}", tokens or None
        cards.append(card)
        notes.append(note)
        tokens += used

    status, saved = http("POST", site, auth, {"cards": cards}, SITE_TIMEOUT_SECONDS)
    if status == 409:
        return "skipped", "today's Gemini cards were saved meanwhile", tokens
    if status != 201:
        return "error", f"glad.codes refused the cards ({status}: {saved.get('error', '')})", tokens
    return "ok", f"saved 3 cards for {today} ({', '.join(notes)})", tokens


def main():
    env_file = os.path.expanduser(os.environ.get("GEMINI_TRIVIA_ENV") or DEFAULT_ENV_FILE)
    settings = load_settings(env_file)
    log_file = os.path.expanduser(settings.get("GEMINI_TRIVIA_LOG") or DEFAULT_LOG_FILE)
    if not is_enabled(settings):
        write_log(log_file, "disabled")
        return 0
    if not file_is_private(env_file):
        write_log(log_file, "warning", f"{env_file} can be read by others: run chmod 600 on it")
    try:
        status, detail, tokens = run(settings)
    except Exception as exc:  # never leave a run unlogged
        status, detail, tokens = "error", f"crashed: {type(exc).__name__}", None
    write_log(log_file, status, detail, tokens)
    print(f"{status}: {detail}")
    return 1 if status == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
