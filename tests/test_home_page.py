import unittest
from datetime import datetime
from unittest.mock import patch

from app import create_app

ROWS = {
    "stat_counters": [{"label": "Projects shipped", "value": 12, "suffix": ""}],
    "projects": [{"title": "GladCodes", "description": "This site.", "icon": "rocket", "status": "in_progress", "progress_pct": 80, "url": None}],
    "journal_posts": [{"title": "Why I build in public", "slug": "why", "excerpt": "Notes.", "published_at": datetime(2026, 10, 2)}],
    "timeline_milestones": [{"month_label": "Oct 2026", "title": "Daily check-in app", "description": None, "is_done": 1}],
    "learning_progress": [{"skill": "GSAP", "progress_pct": 55}],
    "toolbox_items": [{"name": "Flask", "icon": "flask-conical", "url": None}],
    "community_links": [{"org_name": "PyCon Philippines", "icon": "users", "url": "https://pycon.ph"}],
}
NOW = {"location": "Manila", "building": "Check-in app", "drinking": "Latte", "reading": "DDIA",
       "goal_this_week": "Ship home", "updated_at": datetime(2026, 10, 16)}


def fake_query(sql, *args):
    for table, rows in ROWS.items():
        if f"FROM {table}" in sql:
            return rows
    return []


class HomePageTests(unittest.TestCase):
    """The AIDA landing page: every chapter renders from DB data, GitHub is
    optional, motion is a progressive enhancement, and nothing links /gc-admin."""

    def setUp(self):
        app = create_app()
        app.config["TESTING"] = True
        self.client = app.test_client()

    def get_home(self, github=None, coding_hours=None, pushes=None):
        with patch("blueprints.public.routes.query", side_effect=fake_query), \
             patch("blueprints.public.routes.get_live_stats", side_effect=lambda: fake_query("FROM stat_counters")), \
             patch("blueprints.public.routes.query_one", return_value=NOW), \
             patch("blueprints.public.routes.get_chart_series", return_value=coding_hours or {"labels": ["W1"], "data": [5]}), \
             patch("blueprints.public.routes.get_weekly_activity", return_value=pushes), \
             patch("blueprints.public.routes.configured_username", return_value=None), \
             patch("blueprints.public.routes.get_profile_summary", return_value=github):
            resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        return resp.get_data(as_text=True)

    def test_all_chapters_render(self):
        body = self.get_home()
        for text in ("I've shipped code from Manila to Japan to Hong Kong.", "Right now", "Check-in app",
                     "The numbers behind the building", "Currently learning", "The timeline so far",
                     "What I'm building", 'class="project-row"', "Notes from the road",
                     'class="post-row"', "Communities I show up for", "community-list", "PyCon Philippines",
                     "hire the person behind it", "newsletter-form", 'class="hero-map"'):
            self.assertIn(text, body)

    def test_everything_shows_without_javascript(self):
        # No scroll reveals, count-ups, GSAP or percentage bars: the real
        # numbers and the learning list are in the HTML itself.
        body = self.get_home()
        for gone in ("reveal", "data-count-to", "progress-fill", "gsap", "home-motion.js", "animations.js", "12%"):
            self.assertNotIn(gone, body)
        self.assertIn('<span class="stat-value">12</span>', body)
        self.assertIn("<li>GSAP</li>", body)
        self.assertIn('<span class="status status--in_progress">In progress</span>', body)

    def test_hero_map_flies_manila_japan_hong_kong_los_angeles(self):
        body = self.get_home()
        self.assertEqual(body.count('class="hero-map-leg"'), 3)
        stops = [t.split("</text>")[0].split(">")[-1] for t in body.split("<text ")[1:]]
        self.assertEqual(stops, ["Manila", "Japan", "Hong Kong", "Los Angeles"])

    def test_big_chart_shows_github_pushes_while_coding_hours_is_sample_data(self):
        self.assertIn("<h3>Coding hours per week</h3>", self.get_home())  # real numbers (W1 = 5)
        sample = {"labels": ["W1", "W2"], "data": [8.0, 11.0]}
        pushes = {"labels": ["Nov 23", "Nov 30"], "data": [7, 17]}
        body = self.get_home(coding_hours=sample, pushes=pushes)
        self.assertIn("<h3>GitHub pushes per week</h3>", body)
        self.assertIn('GladCharts.barChart("teaserChart", ["Nov 23", "Nov 30"], [7, 17]', body)
        body = self.get_home(coding_hours=sample, pushes=None)       # GitHub down too: no tile
        self.assertNotIn('id="teaserChart"', body)
        self.assertIn("Currently learning", body)

    def test_github_card_only_when_github_loads(self):
        self.assertNotIn("Fresh on GitHub", self.get_home())
        github = {"profile": {"html_url": "https://github.com/x"},
                  "repos": [{"name": "gladcodes", "html_url": "#", "description": "Site", "language": "Python", "pushed_at": None}]}
        body = self.get_home(github)
        self.assertIn("Fresh on GitHub", body)
        self.assertIn("bento--with-github", body)

    def test_statement_and_toolbox_are_gone_community_is_plain_links(self):
        body = self.get_home()
        self.assertNotIn("I write down every project", body)
        self.assertNotIn("marquee", body)
        self.assertNotIn("Tools I build with", body)
        self.assertIn('<li><a href="https://pycon.ph" target="_blank" rel="noopener">PyCon Philippines</a></li>', body)
        self.assertNotIn("community-card", body)

    def test_goal_this_week_stays_private(self):
        body = self.get_home()
        self.assertNotIn("Goal this week", body)
        self.assertNotIn("Ship home", body)

    def test_journal_link_only_when_a_post_is_published(self):
        self.assertIn('<a href="/journal">Journal</a>', self.get_home())
        saved = ROWS.pop("journal_posts")
        try:
            body = self.get_home()
        finally:
            ROWS["journal_posts"] = saved
        self.assertNotIn('href="/journal"', body)
        self.assertNotIn("Notes from the road", body)

    def test_never_links_to_admin(self):
        self.assertNotIn("gc-admin", self.get_home())


if __name__ == "__main__":
    unittest.main()
