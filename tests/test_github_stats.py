import hashlib
import hmac
import json
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from app import create_app
from services.github import compute_streak, get_contribution_stats
from services.stats import get_live_stats

TODAY = date(2026, 12, 4)


def days(*counts):
    """contributionDays ending today: days(1, 0, 2) = 2 days ago 1, yesterday 0, today 2."""
    n = len(counts)
    return [
        {"date": date.fromordinal(TODAY.toordinal() - (n - 1 - i)).isoformat(), "contributionCount": c}
        for i, c in enumerate(counts)
    ]


class ComputeStreakTests(unittest.TestCase):
    def test_three_days_ending_today(self):
        self.assertEqual(compute_streak(days(0, 1, 4, 2), TODAY), 3)

    def test_nothing_yet_today_counts_from_yesterday(self):
        self.assertEqual(compute_streak(days(0, 3, 1, 0), TODAY), 2)

    def test_a_gap_resets_it(self):
        self.assertEqual(compute_streak(days(5, 5, 0, 1, 1), TODAY), 2)

    def test_all_zeros(self):
        self.assertEqual(compute_streak(days(0, 0, 0, 0), TODAY), 0)
        self.assertEqual(compute_streak([], TODAY), 0)


class ContributionStatsTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True

    def run_with(self, token, response=None):
        self.app.config["GITHUB_TOKEN"] = token
        with self.app.app_context(), \
             patch("services.github.get_cached", return_value=None), \
             patch("services.github.set_cached") as set_cached, \
             patch("services.github.requests.post", return_value=response) as post:
            return get_contribution_stats("someone"), post, set_cached

    def response(self, body):
        resp = MagicMock()
        resp.json.return_value = body
        return resp

    def test_no_token_never_calls_github(self):
        result, post, _ = self.run_with("")
        self.assertIsNone(result)
        post.assert_not_called()

    def test_adds_private_contributions_and_caches(self):
        # Commits count the last 12 months (no from/to), not the calendar year.
        body = {"data": {"user": {
            "recent": {"totalCommitContributions": 200, "restrictedContributionsCount": 48,
                       "contributionCalendar": {"weeks": [{"contributionDays": days(0, 1, 1)}]}},
        }}}
        with patch("services.github.datetime") as fake_dt:
            from datetime import datetime, timezone
            fake_dt.now.return_value = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
            fake_dt.side_effect = lambda *a, **k: datetime(*a, **k)
            result, post, set_cached = self.run_with("t", self.response(body))
        self.assertEqual(result, {"commits_this_year": 248, "streak_days": 2})
        self.assertEqual(post.call_args.kwargs["timeout"], 5)
        set_cached.assert_called_once_with("stats:someone", result)
        self.assertEqual(post.call_args.kwargs["json"]["variables"], {"login": "someone"})

    def test_graphql_errors_are_a_failure(self):
        result, _, set_cached = self.run_with("t", self.response({"errors": [{"message": "nope"}]}))
        self.assertIsNone(result)
        set_cached.assert_not_called()


STORED = [
    {"label": "Projects building", "value": 3, "suffix": "", "sort_order": 1},
    {"label": "Journal posts published", "value": 4, "suffix": "", "sort_order": 2},
    {"label": "GitHub commits this year", "value": 248, "suffix": "+", "sort_order": 3},
    {"label": "Coding streak", "value": 57, "suffix": " days", "sort_order": 4},
    {"label": "Coffees", "value": 999, "suffix": "", "sort_order": 5},
]


def fake_count(sql, *args):
    if "FROM projects" in sql:
        return {"n": 5}
    if "FROM journal_posts" in sql:
        return {"n": 11}
    return None


class LiveStatsTests(unittest.TestCase):
    def live(self, github):
        with patch("services.stats.query", return_value=[dict(r) for r in STORED]), \
             patch("services.stats.query_one", side_effect=fake_count), \
             patch("services.stats.configured_username", return_value="someone"), \
             patch("services.stats.get_contribution_stats", return_value=github) as gh:
            return [row["value"] for row in get_live_stats()], gh

    def test_labels_map_to_real_numbers(self):
        values, gh = self.live({"commits_this_year": 310, "streak_days": 12})
        self.assertEqual(values, [5, 11, 310, 12, 999])  # unknown label: as stored
        gh.assert_called_once()                          # one GitHub lookup for both rows

    def test_github_down_keeps_the_stored_numbers(self):
        values, _ = self.live(None)
        self.assertEqual(values, [5, 11, 248, 57, 999])


class WebhookTests(unittest.TestCase):
    BODY = json.dumps({"ref": "refs/heads/main"}).encode()

    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.app.config["GITHUB_WEBHOOK_SECRET"] = "s3cret"
        self.client = self.app.test_client()

    def post(self, signature, event="push"):
        headers = {"X-GitHub-Event": event, "Content-Type": "application/json"}
        if signature:
            headers["X-Hub-Signature-256"] = signature
        with patch("blueprints.api.hooks.execute") as execute:
            resp = self.client.post("/hooks/github", data=self.BODY, headers=headers)
        return resp, execute

    def sign(self, secret):
        return "sha256=" + hmac.new(secret.encode(), self.BODY, hashlib.sha256).hexdigest()

    def test_valid_push_clears_the_github_cache(self):
        resp, execute = self.post(self.sign("s3cret"))
        self.assertEqual(resp.status_code, 204)
        sql, params = execute.call_args.args
        self.assertTrue(sql.startswith("DELETE FROM github_cache WHERE cache_key LIKE %s"))
        self.assertEqual(params, ("profile:%", "activity:%", "stats:%"))

    def test_ping_is_answered_without_touching_the_cache(self):
        resp, execute = self.post(self.sign("s3cret"), event="ping")
        self.assertEqual(resp.status_code, 204)
        execute.assert_not_called()

    def test_wrong_or_missing_signature_is_a_plain_404(self):
        for signature in (self.sign("wrong"), None):
            resp, execute = self.post(signature)
            self.assertEqual(resp.status_code, 404)
            self.assertEqual(resp.get_data(), b"")
            execute.assert_not_called()

    def test_no_secret_configured_is_a_404(self):
        self.app.config["GITHUB_WEBHOOK_SECRET"] = ""
        resp, execute = self.post(self.sign(""))
        self.assertEqual(resp.status_code, 404)
        execute.assert_not_called()

    def test_get_looks_like_nothing_is_there(self):
        self.assertEqual(self.client.get("/hooks/github").status_code, 404)

    def test_not_in_the_sitemap(self):
        with patch("blueprints.public.routes.query", return_value=[]):
            body = self.client.get("/sitemap.xml").get_data(as_text=True)
        self.assertNotIn("hooks", body)
