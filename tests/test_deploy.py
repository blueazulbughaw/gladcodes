"""Deployments: services/deploy.py and the /gc-admin/deploy pages."""
import json
import unittest
from datetime import datetime
from unittest.mock import patch

import mfa_stub
from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services import deploy


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


# Built at runtime so no key-shaped string sits in this public repo.
FAKE_GH = "ghp_" + "a1B2" * 6
FAKE_ANT = "sk-ant-" + "api03-" + "Zz9" * 8
FAKE_PEM = "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nabc"
FAKE_RANDOM = "Qm9" * 12

APP = {"id": 3, "name": "glad.codes", "local_folder": r"C:\code\gladcodes", "site_url": "https://glad.codes",
       "github_url": "https://github.com/blueazulbughaw/gladcodes", "host": "Namecheap",
       "ssh_command": "ssh -p 21098 me@example.com", "server_folder": "~/app",
       "env_names": "DB_PASSWORD\nJWT_SECRET", "secret_places": "Bitwarden: glad.codes .env",
       "notes": "**Python 3.9** only", "sort_order": 1,
       "steps": [{"title": "SSH in", "command": "{ssh}"}, {"title": "Deploy", "command": "cd {server_folder}\ngit pull"}],
       "created_at": datetime(2027, 1, 1), "updated_at": datetime(2027, 1, 1)}


class SecretTests(unittest.TestCase):
    def test_finds_real_secrets(self):
        for text in (FAKE_GH, FAKE_ANT, FAKE_PEM, FAKE_RANDOM, "AKIA" + "ABCDEFGHIJKLMNOP",
                     "DB_PASSWORD=hunter22", "export API_TOKEN='abcd1234'", "$env:MY_SECRET=abcd1234",
                     "mysql://user:pass@localhost/db", "notes\nJWT_SECRET = s3cretvalue"):
            self.assertIsNotNone(deploy.find_secret(text), text)

    def test_leaves_normal_text_alone(self):
        for text in ("DB_PASSWORD", "DB_PASSWORD\nJWT_SECRET", "Bitwarden: secure note glad.codes .env",
                     "ssh -i ~/.ssh/id_ed25519_gladcodes -o IdentitiesOnly=yes -p 21098 gladcodes@glad.codes",
                     "https://github.com/blueazulbughaw/gladcodes/pull/20", "git checkout -b my-change",
                     "cec46af1b2c3d4e5f60718293a4b5c6d7e8f9012", r"C:\Users\glad\code\gladcodes",
                     "DB_PASSWORD=<in Bitwarden>", "cd ~/gladcodes_app\ntouch tmp/restart.txt", ""):
            self.assertIsNone(deploy.find_secret(text), text)

    def test_clean_app_refuses_a_secret_without_repeating_it(self):
        form = {"name": "x", "notes": "token " + FAKE_GH}
        with self.assertRaises(deploy.DeployError) as ctx:
            deploy.clean_app(form, [])
        self.assertIn("Notes", str(ctx.exception))
        self.assertNotIn(FAKE_GH, str(ctx.exception))
        with self.assertRaises(deploy.DeployError):
            deploy.clean_app({"name": "x"}, [{"title": "Set it", "command": "DB_PASSWORD=hunter22"}])


class ServiceTests(unittest.TestCase):
    def test_clean_app(self):
        data = deploy.clean_app({"name": " glad.codes ", "site_url": "https://glad.codes"},
                                [{"title": "", "command": ""}, {"title": "", "command": "git pull"}, "junk"])
        self.assertEqual(data["name"], "glad.codes")
        self.assertEqual(data["steps"], [{"title": "Step", "command": "git pull"}])
        for form in ({"name": ""}, {"name": "x", "site_url": "javascript:alert(1)"}, {"name": "x" * 121}):
            with self.assertRaises(deploy.DeployError):
                deploy.clean_app(form, [])
        with self.assertRaises(deploy.DeployError):
            deploy.clean_app({"name": "x"}, [{"title": "s"}] * (deploy.MAX_STEPS + 1))

    def test_default_steps_are_clean(self):
        self.assertEqual(deploy.clean_steps(deploy.DEFAULT_STEPS), deploy.DEFAULT_STEPS)
        for step in deploy.DEFAULT_STEPS:
            self.assertIsNone(deploy.find_secret(step["command"]))

    def test_fill_keeps_missing_placeholders(self):
        self.assertEqual(deploy.fill("{ssh}\n{site}", {"ssh_command": "ssh me@x", "site_url": ""}), "ssh me@x\n{site}")

    def test_export_markdown(self):
        text = deploy.export_markdown(APP)
        self.assertIn("# Deploying glad.codes", text)
        self.assertIn("- `DB_PASSWORD`", text)
        self.assertIn("   ssh -p 21098 me@example.com", text)
        self.assertIn("2. Deploy", text)
        self.assertIn("## Notes", text)

    def test_create_stores_steps_as_json(self):
        data = deploy.clean_app({"name": "x"}, [{"title": "a", "command": "b"}])
        with patch("services.deploy.query_one", return_value={"n": 4}), \
             patch("services.deploy.execute", return_value=9) as execute:
            self.assertEqual(deploy.create_app(data), 9)
        params = execute.call_args[0][1]
        self.assertIn(json.dumps([{"title": "a", "command": "b"}]), params)
        self.assertIn(5, params)


class PageTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        self.client.set_cookie(CSRF_COOKIE_NAME, "tok")

    def test_needs_login(self):
        for path in ("/gc-admin/deploy", "/gc-admin/deploy/new", "/gc-admin/deploy/3", "/gc-admin/deploy/3/guide.md"):
            self.assertEqual(self.app.test_client().get(path).status_code, 302, path)

    def test_list_and_menu(self):
        with patch("services.deploy.list_apps", return_value=[APP]):
            body = self.client.get("/gc-admin/deploy").get_data(as_text=True)
        self.assertIn(">Deployments</span>", body)
        self.assertIn("glad.codes", body)
        self.assertIn("2 steps", body)
        self.assertIn('class="admin-back" href="/gc-admin/me"', body)
        # My Apps holds Deployments and App ideas, right above Settings.
        my_apps = body.index("<span>My Apps</span>")
        self.assertLess(my_apps, body.index(">Deployments</span>"))
        self.assertLess(body.index(">Deployments</span>"), body.index(">App ideas</span>"))
        self.assertLess(body.index(">App ideas</span>"), body.index("<span>Settings</span>"))
        self.assertLess(body.index("<span>Growth</span>"), my_apps)

    def test_new_form_has_default_steps(self):
        body = self.client.get("/gc-admin/deploy/new").get_data(as_text=True)
        self.assertIn("SSH into the server", body)
        self.assertIn('name="step_title_8"', body)

    def test_view_fills_commands(self):
        with patch("services.deploy.get_app", return_value=APP):
            body = self.client.get("/gc-admin/deploy/3").get_data(as_text=True)
        self.assertIn("ssh -p 21098 me@example.com</pre>", body)
        self.assertIn("cd ~/app\ngit pull</pre>", body)
        self.assertIn("<strong>Python 3.9</strong>", body)
        self.assertIn("<code>DB_PASSWORD</code>", body)

    def test_missing_app_is_404(self):
        with patch("services.deploy.get_app", return_value=None):
            self.assertEqual(self.client.get("/gc-admin/deploy/99").status_code, 404)

    def test_create(self):
        with patch("services.deploy.create_app", return_value=7) as create:
            resp = self.client.post("/gc-admin/deploy/new", data={
                "csrf_token": "tok", "name": "Secret Santa", "step_title_2": "Pull", "step_command_2": "git pull",
                "step_title_1": "Branch", "step_command_1": "git checkout -b x"})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/gc-admin/deploy/7"))
        steps = create.call_args[0][0]["steps"]
        self.assertEqual([s["title"] for s in steps], ["Branch", "Pull"])

    def test_refuses_a_secret_and_never_echoes_it(self):
        with patch("services.deploy.create_app") as create:
            resp = self.client.post("/gc-admin/deploy/new", data={
                "csrf_token": "tok", "name": "x", "notes": "my key " + FAKE_GH,
                "step_title_1": "Set it", "step_command_1": "DB_PASSWORD=hunter22"})
        body = resp.get_data(as_text=True)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("nothing was saved", body)
        self.assertNotIn(FAKE_GH, body)
        self.assertNotIn("hunter22", body)
        self.assertIn('value="Set it"', body)
        create.assert_not_called()

    def test_edit_and_delete(self):
        with patch("services.deploy.get_app", return_value=APP), \
             patch("services.deploy.update_app") as update, \
             patch("services.deploy.delete_app") as delete:
            form = self.client.get("/gc-admin/deploy/3/edit").get_data(as_text=True)
            saved = self.client.post("/gc-admin/deploy/3/edit", data={"csrf_token": "tok", "name": "glad.codes"})
            gone = self.client.post("/gc-admin/deploy/3/delete", data={"csrf_token": "tok"})
        self.assertIn('class="admin-back" href="/gc-admin/deploy/3"', form)
        self.assertEqual(saved.status_code, 302)
        update.assert_called_once()
        self.assertEqual(gone.status_code, 302)
        delete.assert_called_once_with(3)

    def test_posts_need_csrf(self):
        with patch("services.deploy.create_app") as create:
            resp = self.client.post("/gc-admin/deploy/new", data={"name": "x"})
        self.assertEqual(resp.status_code, 400)
        create.assert_not_called()

    def test_export(self):
        with patch("services.deploy.get_app", return_value=APP):
            resp = self.client.get("/gc-admin/deploy/3/guide.md")
        self.assertEqual(resp.mimetype, "text/markdown")
        self.assertIn('filename="deploy-glad-codes.md"', resp.headers["Content-Disposition"])
        self.assertIn("# Deploying glad.codes", resp.get_data(as_text=True))
