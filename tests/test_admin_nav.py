import unittest

from flask import request

from app import create_app
from blueprints.admin.routes import back_url


class BackButtonTests(unittest.TestCase):
    """Every admin page except the two "homes" gets a Back button pointing
    at its parent page (not browser history)."""

    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True

    def back_for(self, path):
        with self.app.test_request_context(path):
            # test_request_context doesn't run routing; match it ourselves.
            adapter = self.app.url_map.bind("localhost")
            request.url_rule, request.view_args = adapter.match(path, method="GET", return_rule=True)
            return back_url()

    def test_homes_have_no_back_button(self):
        self.assertIsNone(self.back_for("/gc-admin/me"))
        self.assertIsNone(self.back_for("/gc-admin/"))

    def test_edit_and_create_pages_go_to_their_list(self):
        self.assertEqual(self.back_for("/gc-admin/skills/4/edit"), "/gc-admin/skills")
        self.assertEqual(self.back_for("/gc-admin/medications/create"), "/gc-admin/medications")
        self.assertEqual(self.back_for("/gc-admin/journal/3/edit"), "/gc-admin/journal")
        self.assertEqual(self.back_for("/gc-admin/tutorials/new"), "/gc-admin/tutorials")
        self.assertEqual(self.back_for("/gc-admin/pdf-library/new"), "/gc-admin/pdf-library")

    def test_personal_pages_go_back_to_my_dashboard(self):
        for path in ("/gc-admin/prayer", "/gc-admin/devotion", "/gc-admin/emotions", "/gc-admin/body", "/gc-admin/food", "/gc-admin/medicine",
                     "/gc-admin/learnings", "/gc-admin/medications", "/gc-admin/app_ideas",
                     "/gc-admin/connectors", "/gc-admin/trivia", "/gc-admin/security",
                     "/gc-admin/me/settings", "/gc-admin/jobs", "/gc-admin/praise", "/gc-admin/faithfulness"):
            self.assertEqual(self.back_for(path), "/gc-admin/me", path)

    def test_site_pages_go_back_to_site_dashboard(self):
        self.assertEqual(self.back_for("/gc-admin/skills"), "/gc-admin/")
        self.assertEqual(self.back_for("/gc-admin/now-card"), "/gc-admin/")
        self.assertEqual(self.back_for("/gc-admin/journal"), "/gc-admin/")


if __name__ == "__main__":
    unittest.main()


class AdminHomeTests(unittest.TestCase):
    """Opening /gc-admin/ from outside the admin lands on My dashboard, like
    signing in; the sidebar's Site dashboard link still opens the site one."""

    def setUp(self):
        from unittest.mock import patch
        from blueprints.admin.auth import COOKIE_NAME, issue_token
        import mfa_stub
        mfa_stub.start()
        self.addCleanup(mfa_stub.stop)
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        for target, value in (("query_one", {"c": 0, "updated_at": None}),
                              ("get_chart_series", {"labels": [], "data": []}),
                              ("has_checked_in", False),
                              ("render_template", "site dashboard")):
            patcher = patch(f"blueprints.admin.routes.{target}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("blueprints.admin.routes.streaks.year_streaks", return_value={"total": 0})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_typed_or_bookmarked_goes_to_my_dashboard(self):
        resp = self.client.get("/gc-admin/")
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/me"))
        resp = self.client.get("/gc-admin/", headers={"Referer": "https://elsewhere.example/gc-admin/x"})
        self.assertEqual(resp.status_code, 302)

    def test_sidebar_link_still_opens_the_site_dashboard(self):
        resp = self.client.get("/gc-admin/", headers={"Referer": "http://localhost/gc-admin/skills"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_data(as_text=True), "site dashboard")
