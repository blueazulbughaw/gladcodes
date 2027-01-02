"""Gemini trivia agent: the cron script (scripts/gemini_trivia.py), its one
endpoint (/gc-admin/track/trivia), the gemini_cards storage in
services/trivia.py, the "by Duet" / "by Gemini" labels and the Connectors card."""
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date
from unittest.mock import patch

import mfa_stub
from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from scripts import gemini_trivia as agent
from services import trivia

DAY = date(2027, 1, 2)
BODY = "\n".join([
    "- **Did you know?** Wi-Fi has roots in a 1940s movie star's idea.",
    "- **The person:** Hedy Lamarr was an actress and an inventor.",
    "- **The problem:** Radio signals for torpedoes could be jammed.",
    "- **The idea:** Jump between many radio channels in a pattern.",
    "- **Where it went:** The navy shelved it for years.",
    "- **Today:** The same idea helps Wi-Fi and Bluetooth work.",
])
BIBLE_BODY = "\n".join([
    "- **Did you know?** The book of Ruth is only four chapters long.",
    "- **The setting:** It happens when judges ruled Israel (Ruth 1:1).",
    "- **The problem:** A famine sends a family to Moab (Ruth 1:1-2).",
    "- **The choice:** Ruth stays with Naomi (Ruth 1:16).",
    "- **The ending:** Ruth becomes David's great-grandmother (Ruth 4:17).",
    "- **Why it was written:** It shows where King David's family came from (Ruth 4:22).",
])
CARDS = {
    "stem": {"title": "STEM: Hedy Lamarr and Wi-Fi", "body": BODY},
    "money": {"title": "Money: Where compound interest came from", "body": BODY},
    "bible": {"title": "Bible: The book of Ruth", "body": BIBLE_BODY},
}
SETTINGS = {"GEMINI_TRIVIA_ENABLED": "true", "GEMINI_API_KEY": "secret-api-key", "GEMINI_TRIVIA_TOKEN": "t"}
NO_PAUSE = lambda seconds: None  # noqa: E731


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


def gemini_reply(card, tokens=100):
    return 200, {"candidates": [{"content": {"parts": [{"text": json.dumps(card)}]}}],
                 "usageMetadata": {"totalTokenCount": tokens}}


class FakeHttp:
    """Plays glad.codes and Gemini; `gemini` replies are handed out in call order."""

    def __init__(self, gemini, done_today=False, post_status=201, titles=()):
        self.gemini = list(gemini)
        self.done_today = done_today
        self.post_status = post_status
        self.titles = list(titles)
        self.calls = []

    def __call__(self, method, url, headers, payload=None, timeout=30):
        self.calls.append((method, url, headers, payload))
        if "generativelanguage" in url:
            return self.gemini.pop(0)
        if method == "GET":
            return 200, {"ok": True, "date": "2027-01-02", "done_today": self.done_today, "titles": self.titles}
        return self.post_status, {"ok": self.post_status == 201}

    def gemini_calls(self):
        return [c for c in self.calls if "generativelanguage" in c[1]]

    def posts(self):
        return [c for c in self.calls if c[0] == "POST" and "generativelanguage" not in c[1]]


def prompt_text(call):
    return call[3]["contents"][0]["parts"][0]["text"]


# --- the script ---------------------------------------------------------------

class CheckCardTests(unittest.TestCase):
    def test_good_cards_pass(self):
        for topic, card in CARDS.items():
            agent.check_card(card, topic, [])

    def broken(self, topic, **change):
        with self.assertRaises(agent.CardError):
            agent.check_card(dict(CARDS[topic], **change), topic, [])

    def test_title_rules(self):
        self.broken("stem", title="Hedy Lamarr")               # no prefix
        self.broken("stem", title="Money: Hedy Lamarr")        # wrong topic
        self.broken("stem", title="STEM: **Hedy** Lamarr")     # asterisks
        self.broken("stem", title="STEM: ")
        with self.assertRaises(agent.CardError):               # a repeat, any case
            agent.check_card(CARDS["stem"], "stem", ["stem: hedy lamarr and wi-fi"])

    def test_body_rules(self):
        lines = BODY.split("\n")
        self.broken("stem", body="\n".join(lines[:5]))                             # too short
        self.broken("stem", body="\n".join(lines + lines[1:4]))                    # too long
        self.broken("stem", body="\n".join(lines[1:] + lines[:1]))                 # opener not first
        self.broken("stem", body=BODY.replace("\n- **The idea:**", "\n\n- **The idea:**"))   # empty line
        self.broken("stem", body=BODY.replace("- **Where it went:**", "  - **Where it went:**"))  # nested
        self.broken("stem", body=BODY.replace("- **Where it went:** The", "The"))  # a paragraph line

    def test_say_lines_are_deleted(self):
        last = "- **Today:** The same idea helps Wi-Fi and Bluetooth work."
        for line in ("- **You can say:** Wi-Fi started with a movie star.",
                     "- **YOU CAN SAY:** Wi-Fi started with a movie star.",
                     "- **Say this:** Wi-Fi started with a movie star.",
                     "- **As a friend:** Do you know who invented Wi-Fi?",
                     "- **Ask a friend:** Do you know who invented Wi-Fi?",
                     "- **Tell a friend:** Wi-Fi started with a movie star.",
                     "- **Try it:** Ask someone who invented Wi-Fi.",
                     "- **Conversation starter:** Who invented Wi-Fi?",
                     "- **Today:** You could say that Wi-Fi started with a movie star.",
                     "- **Today:** Next time someone uses Bluetooth, mention Hedy.",
                     "- **Today:** Try asking, \"Who invented Wi-Fi?\""):
            with self.subTest(line=line):
                card, removed = agent.strip_say_lines(dict(CARDS["stem"], body=BODY.replace(last, line)))
                self.assertEqual(removed, 1)
                self.assertEqual(card["body"], "\n".join(BODY.split("\n")[:5]))
        # Ordinary words stay: "say" about what people or scholars said.
        for line in ("- **Today:** Many people say Hedy was ahead of her time.",
                     "- **Today:** Scholars say it took years to be used."):
            card, removed = agent.strip_say_lines(dict(CARDS["stem"], body=BODY.replace(last, line)))
            self.assertEqual(removed, 0)
            self.assertIn(line, card["body"])

    def test_opener_keeps_its_line_but_loses_the_lead_in(self):
        first = BODY.split("\n")[0]
        for opener, expected in (
                ("- **Did you know?** You can say: Did you know that James wrote first?",
                 "- **Did you know?** Did you know that James wrote first?"),
                ("- **Did you know?** Try saying this: Wi-Fi started with a movie star.",
                 "- **Did you know?** Wi-Fi started with a movie star."),
                (first, first)):
            with self.subTest(opener=opener):
                card, removed = agent.strip_say_lines(dict(CARDS["stem"], body=BODY.replace(first, opener)))
                self.assertEqual(card["body"].split("\n")[0], expected)
                self.assertEqual(removed, 0)

    def test_bible_rules(self):
        no_verses = "\n".join(line.split(" (")[0] for line in BIBLE_BODY.split("\n"))
        self.broken("bible", body=no_verses)
        self.broken("bible", body=BIBLE_BODY.replace("It shows", "Church tradition says it shows"))
        self.broken("bible", body=BIBLE_BODY.replace("Ruth stays", "A legend says Ruth stays"))
        self.broken("bible", body=BIBLE_BODY.replace("Ruth stays", "Saint Ruth stays"))    # saint titles
        self.broken("bible", title="Bible: St. Paul in Rome")
        self.broken("bible", body=BIBLE_BODY.replace("It shows", "Advent readings show"))
        agent.check_card(dict(CARDS["bible"], body=BIBLE_BODY.replace("Ruth stays", "The saints stay")),
                         "bible", [])  # "saints" as the Bible uses it is fine


class ParseCardTests(unittest.TestCase):
    def test_reads_plain_and_fenced_json(self):
        text = json.dumps(CARDS["stem"])
        self.assertEqual(agent.parse_card(text), CARDS["stem"])
        self.assertEqual(agent.parse_card("```json\n" + text + "\n```"), CARDS["stem"])

    def test_broken_json_is_a_card_error(self):
        for text in ("", "no json here", '{"title": "STEM: x", "body": ', '{"title": 1, "body": "x"}'):
            with self.assertRaises(agent.CardError):
                agent.parse_card(text)


class PromptTests(unittest.TestCase):
    def test_sends_only_rules_date_and_titles(self):
        system, user = agent.build_prompt("money", ["STEM: Old topic"], "Friday, January 1, 2027")
        self.assertIn('"Money: ..."', system)
        self.assertIn("Instead of scrolling social media", system)
        self.assertIn("Do NOT add any line that suggests words for her to say", system)
        self.assertIn('"You can say", "Say this", "Ask a friend"', system)
        self.assertIn('The "Did you know?" line is the only opener', system)
        self.assertIn('write the fact itself, never "You can say"', system)
        self.assertTrue(user.startswith("Today is Friday, January 1, 2027 (Pacific time)."))
        self.assertIn("- STEM: Old topic", user)
        self.assertIn("never repeat", user)
        self.assertIn("never tell her to buy or sell anything", user)

    def test_no_say_lines_rule_goes_to_all_three_calls(self):
        http = FakeHttp([gemini_reply(CARDS[t]) for t in agent.TOPIC_ORDER])
        agent.run(SETTINGS, http, NO_PAUSE)
        for call in http.gemini_calls():
            self.assertIn("suggests words for her to say", call[3]["systemInstruction"]["parts"][0]["text"])

    def test_say_line_is_deleted_and_the_card_saved_without_retry(self):
        bad = dict(CARDS["money"], body=BODY.replace("- **Today:**", "- **You can say:**"))
        http = FakeHttp([gemini_reply(bad)])
        card, _, note = agent.make_card(SETTINGS, "money", [], "x", http, NO_PAUSE)
        self.assertEqual(len(http.gemini_calls()), 1)
        self.assertEqual(card["body"], "\n".join(BODY.split("\n")[:5]))  # 5 lines left: saved
        self.assertEqual(note, "money (deleted 1 say line)")

    def test_retry_only_when_fewer_than_five_lines_are_left(self):
        lines = BODY.split("\n")
        bad = dict(CARDS["money"], body="\n".join(lines[:4] + ["- **Say this:** One.", "- **Ask a friend:** Two."]))
        http = FakeHttp([gemini_reply(bad), gemini_reply(CARDS["money"])])
        card, _, note = agent.make_card(SETTINGS, "money", [], "x", http, NO_PAUSE)
        self.assertEqual((card, note), (CARDS["money"], "money (retry)"))
        self.assertIn("5 to 8 lines", prompt_text(http.gemini_calls()[1]))

    def test_date_rule_for_stem_and_money_only(self):
        for topic in ("stem", "money"):
            self.assertIn("happened on today's date", agent.build_prompt(topic, [], "x")[1])
        bible = agent.build_prompt("bible", [], "x")[1]
        self.assertNotIn("happened on today's date", bible)
        self.assertIn("because of today's date", bible)
        self.assertIn("BIBLE RULE (always wins)", bible)
        self.assertIn("Leave out Jewish festival customs not described in the Bible", bible)

    def test_pacific_day_text(self):
        from datetime import datetime as dt
        self.assertEqual(agent.pacific_day_text(dt(2027, 1, 1, 23, 30)), "Friday, January 1, 2027")
        self.assertRegex(agent.pacific_day_text() or "", r"^[A-Z][a-z]+day, [A-Z][a-z]+ \d{1,2}, \d{4}$")

    def test_stem_history_without_search(self):
        _, grounded = agent.build_prompt("stem", [], "2027-01-02", grounded=True)
        _, plain = agent.build_prompt("stem", [], "2027-01-02", grounded=False)
        self.assertIn("Google Search", grounded)
        self.assertNotIn("Google Search", plain)
        for text in (grounded, plain):
            self.assertIn("No recent news.", text)
            self.assertNotIn("news story", text)


class MakeCardTests(unittest.TestCase):
    def test_stem_searches_first_then_retries_with_history(self):
        http = FakeHttp([(429, {"error": {"message": "quota"}}), gemini_reply(CARDS["stem"])])
        card, _, note = agent.make_card(dict(SETTINGS, GEMINI_SEARCH="true"), "stem", [], "2027-01-02", http, NO_PAUSE)
        self.assertEqual(card, CARDS["stem"])
        first, second = http.gemini_calls()
        self.assertEqual(first[3]["tools"], [{"google_search": {}}])
        self.assertNotIn("responseSchema", first[3]["generationConfig"])  # can't mix with search
        self.assertNotIn("tools", second[3])
        self.assertEqual(second[3]["generationConfig"]["responseMimeType"], "application/json")
        self.assertNotIn("Google Search", prompt_text(second))
        self.assertEqual(note, "stem (no search; search failed: Gemini HTTP 429 quota)")  # the log says which path ran

    def test_search_is_off_by_default(self):
        for settings in (SETTINGS, dict(SETTINGS, GEMINI_SEARCH="false")):
            http = FakeHttp([gemini_reply(CARDS["stem"])])
            _, _, note = agent.make_card(settings, "stem", [], "2027-01-02", http, NO_PAUSE)
            (call,) = http.gemini_calls()  # one call, retry still unused
            self.assertNotIn("tools", call[3])
            self.assertEqual(call[3]["generationConfig"]["responseMimeType"], "application/json")
            self.assertNotIn("Google Search", prompt_text(call))
            self.assertEqual(note, "stem")

    def test_key_goes_in_a_header_never_the_url(self):
        http = FakeHttp([gemini_reply(CARDS["money"])])
        agent.make_card(SETTINGS, "money", [], "2027-01-02", http, NO_PAUSE)
        _, url, headers, _ = http.gemini_calls()[0]
        self.assertEqual(headers["x-goog-api-key"], "secret-api-key")
        self.assertNotIn("secret-api-key", url)
        self.assertTrue(url.endswith("/models/gemini-3.5-flash-lite:generateContent"))

    def test_model_setting_default_and_override(self):
        self.assertEqual(agent.model_name({}), "gemini-3.5-flash-lite")           # missing
        self.assertEqual(agent.model_name({"GEMINI_MODEL": "  "}), "gemini-3.5-flash-lite")  # blank
        self.assertEqual(agent.model_name({"GEMINI_MODEL": "gemini-9-flash"}), "gemini-9-flash")
        http = FakeHttp([gemini_reply(CARDS["money"]), gemini_reply(CARDS["money"])])
        agent.make_card(SETTINGS, "money", [], "2027-01-02", http, NO_PAUSE)
        agent.make_card(dict(SETTINGS, GEMINI_MODEL="gemini-9-flash"), "money", [], "2027-01-02", http, NO_PAUSE)
        default_url, set_url = [c[1] for c in http.gemini_calls()]
        self.assertTrue(default_url.endswith("/models/gemini-3.5-flash-lite:generateContent"))
        self.assertTrue(set_url.endswith("/models/gemini-9-flash:generateContent"))

    def test_model_setting_is_read_from_the_settings_file(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "settings.env")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("GEMINI_TRIVIA_ENABLED=true\nGEMINI_MODEL=gemini-9-flash\n")
        self.assertEqual(agent.model_name(agent.load_settings(path)), "gemini-9-flash")

    def test_search_that_works_is_logged_as_search(self):
        http = FakeHttp([gemini_reply(CARDS["stem"])])
        _, _, note = agent.make_card(dict(SETTINGS, GEMINI_SEARCH="true"), "stem", [], "2027-01-02", http, NO_PAUSE)
        self.assertEqual(note, "stem+search")

    def test_retry_says_what_was_wrong_and_stops_after_two(self):
        bad = dict(CARDS["money"], title="Compound interest")
        http = FakeHttp([gemini_reply(bad), gemini_reply(bad), gemini_reply(CARDS["money"])])
        with self.assertRaises(agent.AgentError) as caught:
            agent.make_card(SETTINGS, "money", [], "2027-01-02", http, NO_PAUSE)
        self.assertEqual(len(http.gemini_calls()), 2)  # one call + one retry, never a third
        self.assertIn("rejected because", prompt_text(http.gemini_calls()[1]))
        self.assertTrue(str(caught.exception).startswith("money:"))


class RunTests(unittest.TestCase):
    def all_good(self, **kwargs):
        return FakeHttp([gemini_reply(CARDS[t]) for t in agent.TOPIC_ORDER], **kwargs)

    def test_saves_all_three_in_order(self):
        http = self.all_good(titles=["STEM: Old"])
        with patch("scripts.gemini_trivia.pacific_day_text", return_value="Friday, January 1, 2027"):
            status, detail, tokens = agent.run(SETTINGS, http, NO_PAUSE)
        for call in http.gemini_calls():  # every call gets today in Pacific time
            self.assertIn("Today is Friday, January 1, 2027 (Pacific time).", prompt_text(call))
        self.assertEqual(status, "ok")
        self.assertEqual(tokens, 300)
        (_, _, headers, payload), = http.posts()
        self.assertEqual(headers["Authorization"], "Bearer t")
        self.assertEqual(payload, {"cards": [CARDS["stem"], CARDS["money"], CARDS["bible"]]})
        self.assertNotIn("Hedy", detail)  # the log never holds card text
        self.assertIn("- STEM: Old", prompt_text(http.gemini_calls()[0]))
        self.assertIn("- STEM: Hedy Lamarr and Wi-Fi", prompt_text(http.gemini_calls()[1]))  # no repeats today

    def test_daily_cap_stops_before_calling_gemini(self):
        http = self.all_good(done_today=True)
        status, _, tokens = agent.run(SETTINGS, http, NO_PAUSE)
        self.assertEqual(status, "skipped")
        self.assertEqual(http.gemini_calls(), [])
        self.assertIsNone(tokens)

    def test_one_failed_topic_saves_nothing(self):
        broken = (200, {"candidates": [{"content": {"parts": [{"text": "{\"title\": oops}"}]}}]})
        http = FakeHttp([gemini_reply(CARDS["stem"]), gemini_reply(CARDS["money"]), broken, broken])
        status, detail, _ = agent.run(SETTINGS, http, NO_PAUSE)
        self.assertEqual(status, "error")
        self.assertIn("nothing saved", detail)
        self.assertIn("broken JSON", detail)
        self.assertEqual(http.posts(), [])

    def test_missing_settings_or_bad_key(self):
        self.assertEqual(agent.run({"GEMINI_API_KEY": "k"}, FakeHttp([]))[0], "error")
        status, detail, _ = agent.run(SETTINGS, lambda *a, **k: (404, {}))
        self.assertEqual(status, "error")
        self.assertIn("404", detail)

    def test_saved_meanwhile_is_skipped(self):
        self.assertEqual(agent.run(SETTINGS, self.all_good(post_status=409), NO_PAUSE)[0], "skipped")


class MainTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.env = os.path.join(self.folder, "settings.env")
        self.log = os.path.join(self.folder, "logs", "gemini_trivia.log")

    def write_env(self, enabled):
        with open(self.env, "w", encoding="utf-8") as handle:
            handle.write(f"# comment\nGEMINI_TRIVIA_ENABLED={enabled}\nGEMINI_API_KEY='k'\n"
                         f"GEMINI_TRIVIA_TOKEN=t\nGEMINI_TRIVIA_LOG={self.log}\n")

    def last_log_line(self):
        with open(self.log, encoding="utf-8") as handle:
            return handle.read().splitlines()[-1]

    def test_disabled_unless_exactly_true(self):
        for value in ("false", "", "yes", "1"):
            self.write_env(value)
            with patch.dict(os.environ, {"GEMINI_TRIVIA_ENV": self.env}), \
                 patch("scripts.gemini_trivia.run") as run:
                self.assertEqual(agent.main(), 0)
            run.assert_not_called()
            self.assertTrue(self.last_log_line().endswith("| disabled"))

    def test_missing_settings_file_is_disabled(self):
        self.assertEqual(agent.load_settings(os.path.join(self.folder, "nope.env")), {})
        self.assertFalse(agent.is_enabled({}))

    def test_enabled_run_is_logged_with_tokens(self):
        self.write_env("True")
        with patch.dict(os.environ, {"GEMINI_TRIVIA_ENV": self.env}), \
             patch("scripts.gemini_trivia.run", return_value=("ok", "saved 3 cards", 1234)), \
             patch("builtins.print"):
            self.assertEqual(agent.main(), 0)
        self.assertTrue(self.last_log_line().endswith("| ok | saved 3 cards | tokens=1234"))

    def test_a_crash_is_still_logged(self):
        self.write_env("true")
        with patch.dict(os.environ, {"GEMINI_TRIVIA_ENV": self.env}), \
             patch("scripts.gemini_trivia.run", side_effect=KeyError("x")), \
             patch("builtins.print"):
            self.assertEqual(agent.main(), 1)
        self.assertIn("| error | crashed: KeyError", self.last_log_line())


# --- the site -----------------------------------------------------------------

class FakeCursor:
    def __init__(self, row):
        self.row = row
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((" ".join(sql.split()), params))

    def fetchone(self):
        return self.row

    def updates(self):
        return [c for c in self.calls if c[0].startswith("UPDATE")]


class StorageTests(unittest.TestCase):
    def run_save(self, existing):
        cursor = FakeCursor({"gemini_cards": json.dumps(existing) if existing else None})

        @contextmanager
        def fake_transaction():
            yield cursor

        with patch("services.trivia.transaction", fake_transaction):
            return trivia.save_gemini_trivia(DAY, list(CARDS.values())), cursor

    def test_saves_only_the_gemini_column(self):
        result, cursor = self.run_save(None)
        self.assertEqual(result, {"saved": True, "cards": 3})
        (sql, params), = cursor.updates()
        self.assertIn("SET gemini_cards = %s, updated_at = %s", sql)
        self.assertNotIn(" cards =", sql.replace("gemini_cards =", ""))  # Duet's column untouched
        self.assertEqual(json.loads(params[0]), list(CARDS.values()))

    def test_once_a_day(self):
        result, cursor = self.run_save(list(CARDS.values()))
        self.assertEqual(result, {"saved": False, "already_saved": True})
        self.assertEqual(cursor.updates(), [])

    def test_past_titles_from_both_sources_without_repeats(self):
        rows = [{"cards": json.dumps([{"title": "Octopus hearts", "body": "x"}]), "gemini_cards": None},
                {"cards": None, "gemini_cards": json.dumps([{"title": "STEM: A"}, {"title": "octopus hearts"}])}]
        with patch("services.trivia.query", return_value=rows):
            self.assertEqual(trivia.past_titles(), ["Octopus hearts", "STEM: A"])


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.auth = {"Authorization": "Bearer agent-key"}

    def call(self, method, **kwargs):
        with patch("blueprints.admin.trivia.trivia_agent.token", return_value="agent-key"), \
             patch("blueprints.admin.trivia.local_today", return_value=DAY):
            return getattr(self.client, method)("/gc-admin/track/trivia", **kwargs)

    def test_wrong_or_missing_key_is_a_plain_404(self):
        for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "agent-key"}):
            self.assertEqual(self.call("get", headers=headers).status_code, 404)
            self.assertEqual(self.call("post", headers=headers, json={"cards": []}).status_code, 404)

    def test_get_gives_titles_and_todays_state(self):
        with patch("blueprints.admin.trivia.trivia.get_gemini_trivia", return_value=[]) as get, \
             patch("blueprints.admin.trivia.trivia.past_titles", return_value=["STEM: A"]):
            data = self.call("get", headers=self.auth).get_json()
        get.assert_called_once_with(DAY)
        self.assertEqual(data, {"ok": True, "date": "2027-01-02", "done_today": False, "titles": ["STEM: A"]})

    def test_post_saves_today_without_csrf(self):
        with patch("blueprints.admin.trivia.trivia.save_gemini_trivia",
                   return_value={"saved": True, "cards": 3}) as save:
            resp = self.call("post", headers=self.auth, json={"cards": list(CARDS.values()), "date": "2020-01-01"})
        self.assertEqual(resp.status_code, 201)
        save.assert_called_once_with(DAY, list(CARDS.values()))  # a date it sends is ignored

    def test_post_second_time_and_bad_cards(self):
        with patch("blueprints.admin.trivia.trivia.save_gemini_trivia",
                   return_value={"saved": False, "already_saved": True}):
            self.assertEqual(self.call("post", headers=self.auth, json={"cards": []}).status_code, 409)
        with patch("services.trivia.transaction") as tx:
            resp = self.call("post", headers=self.auth, json={"cards": [{"title": "x"}]})
        self.assertEqual(resp.status_code, 400)
        tx.assert_not_called()


class PageAndConnectorTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))

    def test_cards_are_labelled_duet_first(self):
        duet = [{"title": "Octopus hearts", "body": "Three of them."}]
        with patch("blueprints.admin.trivia.local_today", return_value=DAY), \
             patch("blueprints.admin.trivia.trivia.get_trivia", return_value=duet), \
             patch("blueprints.admin.trivia.trivia.get_gemini_trivia", return_value=[CARDS["stem"]]):
            body = self.client.get("/gc-admin/trivia").get_data(as_text=True)
        self.assertIn(">by Duet<", body)
        self.assertIn(">by Gemini<", body)
        self.assertLess(body.index("Octopus hearts"), body.index("STEM: Hedy Lamarr"))

    def test_connectors_card_hides_the_key(self):
        with patch("blueprints.admin.connector.oauth.connection_status",
                   return_value={"connected": False, "last_used": None}), \
             patch("blueprints.admin.connector.tracking") as t, \
             patch("blueprints.admin.connector.trivia_agent.token", return_value="agent-secret"), \
             patch("blueprints.admin.connector.trivia.last_gemini_day", return_value=DAY):
            t.ingest_token.return_value = None
            t.tracking_status.return_value = {"last_sleep": None, "last_app": None}
            t.TRACKED_APP = "Instagram"
            body = self.client.get("/gc-admin/connectors").get_data(as_text=True)
        self.assertIn('id="gemini"', body)
        self.assertIn('data-token="agent-secret"', body)
        self.assertNotIn(">agent-secret<", body)
        self.assertIn("/gc-admin/track/trivia", body)

    def test_new_key_needs_csrf(self):
        with patch("blueprints.admin.trivia.trivia_agent.regenerate_token") as regen:
            self.assertEqual(self.client.post("/gc-admin/trivia/regenerate-key").status_code, 400)
            regen.assert_not_called()
            self.client.set_cookie("gc_csrf", "t")
            resp = self.client.post("/gc-admin/trivia/regenerate-key", data={"csrf_token": "t"})
        regen.assert_called_once()
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/connectors#gemini"))


if __name__ == "__main__":
    unittest.main()
