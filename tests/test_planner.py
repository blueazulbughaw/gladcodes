"""2027 Planner: services/planner.py and the /gc-admin/planner pages."""
import io
import json
import unittest
from datetime import date, datetime
from unittest.mock import patch

import mfa_stub
from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services import planner

PAGE = "<!DOCTYPE html><html><head><style>:root{--b:red}</style></head><body><script>1</script></body></html>"


def setUpModule():
    mfa_stub.start()


def tearDownModule():
    mfa_stub.stop()


class ServiceTests(unittest.TestCase):
    def test_devotion_ticks_are_never_stored(self):
        clean = planner.clean_doc("ticks", {"c0105": 1, "y1_3": 1, "c1231": 1, "conf": 1})
        self.assertEqual(clean, {"y1_3": 1, "conf": 1})

    def test_other_docs_keep_everything(self):
        self.assertEqual(planner.clean_doc("set", '{"job": "plan"}'), {"job": "plan"})

    def test_rejects_bad_input(self):
        for key, data in (("../x", {}), ("", {}), ("a" * 65, {}), ("ticks", []), ("ticks", "nope"),
                          ("ticks", None), ("big", {"x": "y" * planner.MAX_DOC_BYTES})):
            with self.assertRaises(planner.PlannerError):
                planner.clean_doc(key, data)

    def test_file_checks(self):
        for raw in (b"", b"\xff\xfe", b"just text", b"x" * (planner.MAX_FILE_BYTES + 1)):
            with self.assertRaises(planner.PlannerError):
                planner.save_file(raw)
        with patch("services.planner.execute") as execute:
            planner.save_file(PAGE.encode())
        self.assertEqual(execute.call_args[0][1][:2], ("planner", PAGE))

    def test_devotion_days_follow_my_dashboard(self):
        rows = [
            {"checkin_date": date(2027, 1, 2), "devotion_thoughts": "Mine", "bible_passage": "Ps 23", "devotion_markdown": ""},
            {"checkin_date": date(2027, 1, 3), "devotion_thoughts": "", "bible_passage": "Ps 1", "devotion_markdown": "x"},
            {"checkin_date": date(2027, 1, 4), "devotion_thoughts": None, "bible_passage": None, "devotion_markdown": None},
        ]
        with patch("services.planner.query", return_value=rows):
            self.assertEqual(planner.devotion_days(2027), ["2027-01-02"])

    def test_merged_ticks_come_from_devotions(self):
        stored = [{"doc_key": "ticks", "data": json.dumps({"c0101": 1, "y1_3": 1})},
                  {"doc_key": "set", "data": json.dumps({"job": "plan"})},
                  {"doc_key": "bad", "data": "not json"}]
        with patch("services.planner.query", return_value=stored), \
             patch("services.planner.devotion_days", return_value=["2027-01-05"]):
            docs = planner.merged_docs(2027)
        self.assertEqual(docs["ticks"], {"y1_3": 1, "c0105": 1})
        self.assertEqual(docs["set"], {"job": "plan"})
        self.assertNotIn("bad", docs)

    def test_applied_by_day(self):
        with patch("services.planner.query", return_value=[{"applied_on": date(2027, 1, 4), "n": 6}]):
            self.assertEqual(planner.applied_by_day(2027), {"2027-01-04": 6})


class PageTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        with self.app.app_context():
            self.client.set_cookie(COOKIE_NAME, issue_token("glad"))
        self.client.set_cookie(CSRF_COOKIE_NAME, "tok")

    def test_needs_login(self):
        for path in ("/gc-admin/planner", "/gc-admin/planner/file", "/gc-admin/planner/state"):
            self.assertEqual(self.app.test_client().get(path).status_code, 302, path)

    def test_empty_page_asks_for_the_file(self):
        with patch("services.planner.get_file", return_value=None):
            body = self.client.get("/gc-admin/planner").get_data(as_text=True)
        self.assertIn("Upload the planner file", body)
        self.assertNotIn("planner-host.js", body)
        self.assertIn(">2027 Planner</span>", body)  # menu link
        self.assertIn('class="admin-back" href="/gc-admin/me"', body)

    def test_page_with_file_loads_the_host(self):
        row = {"body": PAGE, "updated_at": datetime(2026, 12, 31)}
        with patch("services.planner.get_file", return_value=row):
            body = self.client.get("/gc-admin/planner").get_data(as_text=True)
            raw = self.client.get("/gc-admin/planner/file")
        self.assertIn("planner-host.js", body)
        self.assertIn('data-state-url="/gc-admin/planner/state"', body)
        self.assertNotIn(":root{--b:red}", body)  # the file is fetched, not inlined
        self.assertEqual(raw.mimetype, "text/plain")
        self.assertEqual(raw.get_data(as_text=True), PAGE)
        self.assertEqual(raw.headers["Cache-Control"], "no-store")

    def test_upload(self):
        with patch("services.planner.save_file") as save, patch("services.planner.clear_tasks") as clear:
            resp = self.client.post("/gc-admin/planner/file", data={
                "csrf_token": "tok", "file": (io.BytesIO(PAGE.encode()), "planner.html")},
                content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 302)
        save.assert_called_once()
        clear.assert_called_once()  # the next open sends the new file's tasks

    def test_upload_refuses_other_files(self):
        with patch("services.planner.save_file") as save, \
             patch("services.planner.get_file", return_value=None):
            resp = self.client.post("/gc-admin/planner/file", data={
                "csrf_token": "tok", "file": (io.BytesIO(b"{}"), "notes.json")},
                content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("isn&#39;t an .html file", resp.get_data(as_text=True))
        save.assert_not_called()

    def test_state_and_save(self):
        with patch("services.planner.merged_docs", return_value={"ticks": {"c0101": 1}}), \
             patch("services.planner.applied_by_day", return_value={"2027-01-04": 3}):
            state = self.client.get("/gc-admin/planner/state").get_json()
        self.assertEqual(state, {"docs": {"ticks": {"c0101": 1}}, "applied": {"2027-01-04": 3}})
        with patch("services.planner.execute") as execute:
            ok = self.client.post("/gc-admin/planner/state/ticks",
                                  data={"csrf_token": "tok", "data": json.dumps({"c0101": 1, "y1_3": 1})})
            bad = self.client.post("/gc-admin/planner/state/ticks", data={"csrf_token": "tok", "data": "[]"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(json.loads(execute.call_args[0][1][1]), {"y1_3": 1})
        self.assertEqual(bad.status_code, 400)

    def test_save_needs_csrf(self):
        with patch("services.planner.execute") as execute:
            resp = self.client.post("/gc-admin/planner/state/ticks", data={"data": "{}"})
        self.assertEqual(resp.status_code, 400)
        execute.assert_not_called()


# ---------- tasks in the database (made-up tasks only: the real ones are private) ----------

def _row(task_id, day, pos, variant="", **data):
    data.setdefault("t", "Task " + task_id)
    data.setdefault("m", 15)
    return {"task_id": task_id, "variant": variant, "day": day, "pos": pos, "data": json.dumps(data)}


class FakeCursor:
    def __init__(self):
        self.sql, self.rows = [], []

    def execute(self, sql, params=()):
        self.sql.append(sql)

    def executemany(self, sql, rows):
        self.rows.extend(rows)


class TaskTests(unittest.TestCase):
    def import_rows(self, payload):
        from contextlib import contextmanager
        cursor = FakeCursor()

        @contextmanager
        def tx():
            yield cursor
        with patch("services.planner.transaction", tx):
            count = planner.import_tasks(payload)
        return count, cursor

    def test_import_keeps_both_sides_of_the_job_switch_once(self):
        same = {"id": "c0104", "a": "F", "m": 20, "t": "Same either way", "faith": 1}
        payload = {
            "working": {"2027-01-04": [same, {"id": "t1_5", "t": "Working side", "m": 30}]},
            "search": {"2027-01-04": [same, {"id": "t1_5", "t": "Looking side", "m": 30},
                                      {"id": "n0104", "t": "Only while looking", "m": 120}]},
        }
        count, cursor = self.import_rows(payload)
        self.assertEqual(count, 4)
        self.assertIn("DELETE FROM planner_tasks", cursor.sql[0])
        got = {(r[0], r[1]) for r in cursor.rows}
        self.assertEqual(got, {("c0104", ""), ("t1_5", "W"), ("t1_5", "S"), ("n0104", "S")})
        stored = [json.loads(r[4]) for r in cursor.rows if r[0] == "c0104"][0]
        self.assertNotIn("id", stored)
        self.assertEqual(stored["t"], "Same either way")

    def test_import_refuses_bad_input(self):
        good = {"id": "a1", "t": "x", "m": 5}
        for payload in (None, {}, {"working": {}}, {"working": {"2027-01-01": [good]}, "search": {"2026-12-31": [good]}},
                        {"working": {"2027-01-01": [{"id": "../x", "t": "x"}]}, "search": {}},
                        {"working": {"2027-01-01": [{"id": "a1", "t": ""}]}, "search": {}},
                        {"working": {"2027-01-01": [{"id": "a1", "t": "x", "bad key": 1}]}, "search": {}},
                        {"working": {"2027-01-01": [good, good]}, "search": {}},
                        {"working": {}, "search": {}}):
            with self.assertRaises(planner.PlannerError, msg=repr(payload)):
                self.import_rows(payload)

    def day(self, day, rows, docs):
        def fake_query(sql, params=()):
            ids = set(params[1:])
            return sorted([r for r in rows if r["day"] == params[0] or r["task_id"] in ids],
                          key=lambda r: (r["day"], r["pos"]))
        with patch("services.planner.query", side_effect=fake_query):
            return planner.day_tasks(day, docs)

    def test_day_tasks_follow_the_planner(self):
        d4, d5 = date(2027, 1, 4), date(2027, 1, 5)
        rows = [_row("t1_5", d4, 0), _row("c0104", d4, 1, a="F", faith=1), _row("e0104", d4, 2),
                _row("g1_0", d4, 3), _row("r1", d5, 0), _row("x9", d4, 4, variant="W"), _row("x9", d4, 4, variant="S", t="Looking")]
        docs = {"set": {"job": "search"}, "ticks": {"e0104": 1},
                "edits": {"e": {"t1_5": {"t": "New words", "m": 45}, "g1_0": {"h": 1}, "r1": {"d": "2027-01-04"}},
                          "a": {"umine": {"d": "2027-01-04", "t": "Mine", "m": "20"}}}}
        tasks = self.day(d4, rows, docs)
        self.assertEqual([t["id"] for t in tasks], ["c0104", "e0104", "x9", "r1", "t1_5", "umine"])  # faith first, then the planner's order
        by_id = {t["id"]: t for t in tasks}
        self.assertEqual((by_id["t1_5"]["t"], by_id["t1_5"]["m"], by_id["t1_5"]["ed"]), ("New words", 45, 1))
        self.assertTrue(by_id["e0104"]["done"])
        self.assertEqual(by_id["x9"]["t"], "Looking")
        self.assertEqual((by_id["umine"]["m"], by_id["umine"]["f"], by_id["umine"]["mine"]), (20, "Done", 1))
        self.assertEqual(self.day(d5, rows, docs), [])  # r1 moved away

    def test_job_switch_and_light_weeks(self):
        d = date(2027, 3, 2)
        rows = [_row("x9", d, 0, variant="W", t="Working"), _row("x9", d, 0, variant="S", t="Looking"),
                _row("k1", d, 1, key=True), _row("m1", d, 2)]
        self.assertEqual(self.day(d, rows, {})[0]["t"], "Working")  # "job starts in March"
        self.assertEqual(self.day(d, rows, {"set": {"job": "search"}})[0]["t"], "Looking")
        light = {"w%d" % planner.week_of(d): {"light": 1}, "set": {"job": "search"}}
        self.assertEqual([t["id"] for t in self.day(d, rows, light)], ["k1"])

    def test_week_of_matches_the_planner(self):
        self.assertEqual(planner.week_of(date(2027, 1, 1)), 1)
        self.assertEqual(planner.week_of(date(2027, 1, 10)), 1)
        self.assertEqual(planner.week_of(date(2027, 1, 11)), 2)
        self.assertEqual(planner.week_of(date(2027, 1, 18)), 3)
        self.assertEqual(planner.week_of(date(2027, 12, 31)), 52)

    def test_set_tick(self):
        with patch("services.planner.load_docs", return_value={"ticks": {"a1": 1}}), \
             patch("services.planner.save_doc") as save:
            planner.set_tick("b2", True)
            self.assertEqual(save.call_args[0], ("ticks", {"a1": 1, "b2": 1}))
        with patch("services.planner.load_docs", return_value={"ticks": {"a1": 1}}), \
             patch("services.planner.save_doc") as save:
            planner.set_tick("a1", False)
            self.assertEqual(save.call_args[0], ("ticks", {}))
        with self.assertRaises(planner.PlannerError):
            planner.set_tick("../x", True)

    def test_changes_go_in_the_edits_document(self):
        saved = {}

        def save(key, data):
            saved[key] = json.loads(json.dumps(data))
        docs = {"edits": {"e": {}, "a": {"umine": {"d": "2027-01-04", "t": "Mine", "m": 15}}}}
        with patch("services.planner.load_docs", side_effect=lambda: json.loads(json.dumps(docs))), \
             patch("services.planner.save_doc", side_effect=save), \
             patch("services.planner.query_one", side_effect=lambda sql, p: {"task_id": p[0]} if p[0] == "t1_5" else None):
            planner.change_task("t1_5", day_text="2027-01-06", text="New words", minutes=30)
            self.assertEqual(saved["edits"]["e"]["t1_5"], {"t": "New words", "m": 30, "d": "2027-01-06"})
            planner.change_task("t1_5", remove=True)
            self.assertEqual(saved["edits"]["e"]["t1_5"], {"h": 1})
            planner.change_task("t1_5", restore=True)
            self.assertNotIn("t1_5", saved["edits"]["e"])
            planner.change_task("umine", remove=True)
            self.assertNotIn("umine", saved["edits"]["a"])
            new_id = planner.add_task("2027-02-01", "A new one", 25, "Finished", "C")
            self.assertEqual(saved["edits"]["a"][new_id], {"d": "2027-02-01", "t": "A new one", "m": 25, "f": "Finished", "a": "C"})
            for bad in (lambda: planner.change_task("nope", text="x"), lambda: planner.change_task("t1_5"),
                        lambda: planner.add_task("2026-05-01", "x"), lambda: planner.add_task("2027-05-01", " "),
                        lambda: planner.add_task("2027-05-01", "x", minutes=0), lambda: planner.add_task("2027-05-01", "x", area="faith")):
                with self.assertRaises(planner.PlannerError):
                    bad()


class TaskPageTests(unittest.TestCase):
    setUp = PageTests.setUp

    def test_tasks_endpoints(self):
        with patch("services.planner.load_tasks", return_value=[{"id": "a1", "v": "", "d": "2027-01-01", "t": {"t": "x"}}]):
            got = self.client.get("/gc-admin/planner/tasks").get_json()
        self.assertEqual(got["tasks"][0]["id"], "a1")
        payload = json.dumps({"working": {}, "search": {}}).encode()
        with patch("services.planner.import_tasks", return_value=7) as imp:
            ok = self.client.post("/gc-admin/planner/tasks", data={
                "csrf_token": "tok", "data": (io.BytesIO(payload), "tasks.json")}, content_type="multipart/form-data")
            missing = self.client.post("/gc-admin/planner/tasks", data={"csrf_token": "tok"})
            no_csrf = self.client.post("/gc-admin/planner/tasks", data={
                "data": (io.BytesIO(payload), "tasks.json")}, content_type="multipart/form-data")
        self.assertEqual(ok.get_json(), {"ok": True, "count": 7})
        imp.assert_called_once_with({"working": {}, "search": {}})
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(no_csrf.status_code, 400)

    def test_tick_from_today(self):
        with patch("services.planner.set_tick") as tick:
            by_script = self.client.post("/gc-admin/planner/tick", data={"csrf_token": "tok", "id": "a1", "done": "1"},
                                         headers={"X-Requested-With": "fetch"})
            plain = self.client.post("/gc-admin/planner/tick", data={"csrf_token": "tok", "id": "a1", "done": "1"})
        self.assertEqual(by_script.get_json(), {"ok": True})
        self.assertEqual(plain.status_code, 302)
        self.assertTrue(plain.headers["Location"].endswith("/gc-admin/me"))
        tick.assert_called_with("a1", True)

    def test_page_passes_the_tasks_url(self):
        row = {"body": PAGE, "updated_at": datetime(2026, 12, 31)}
        with patch("services.planner.get_file", return_value=row):
            body = self.client.get("/gc-admin/planner").get_data(as_text=True)
        self.assertIn('data-tasks-url="/gc-admin/planner/tasks"', body)


class ConnectorTests(unittest.TestCase):
    TODAY = date(2027, 1, 4)

    def call(self, name, args):
        from services import mcp_server
        return mcp_server.call_tool(name, args, self.TODAY)

    def test_get_tasks_for_a_range(self):
        task = {"id": "t1_5", "t": "Made-up", "f": "Done", "m": 30, "a": "W", "key": True, "done": False}
        with patch("services.planner.tasks_ready", return_value=True), \
             patch("services.planner.merged_docs", return_value={}), \
             patch("services.planner.day_tasks", return_value=[task]) as day_tasks:
            got = self.call("get_planner_tasks", {"date": "2027-01-04", "end_date": "2027-01-06"})
        self.assertEqual([d["date"] for d in got["days"]], ["2027-01-04", "2027-01-05", "2027-01-06"])
        self.assertEqual(got["days"][0]["tasks"][0], {"id": "t1_5", "text": "Made-up", "finish": "Done", "minutes": 30,
                                                      "area": "W", "key": True, "mine": False, "edited": False, "done": False})
        self.assertEqual(day_tasks.call_count, 3)

    def test_get_tasks_checks(self):
        from services import mcp_server
        with patch("services.planner.tasks_ready", return_value=False):
            self.assertIn("open the 2027 Planner", self.call("get_planner_tasks", {})["message"])
        for args in ({"date": "2026-01-01"}, {"date": "2027-01-10", "end_date": "2027-01-01"},
                     {"date": "2027-01-01", "end_date": "2027-03-01"}):
            with self.assertRaises(planner.PlannerError):
                self.call("get_planner_tasks", args)
        self.assertIn("get_planner_tasks", [t["name"] for t in mcp_server.TOOLS])

    def test_save_task(self):
        with patch("services.planner.add_task", return_value="uabc") as add:
            got = self.call("save_planner_task", {"date": "2027-02-01", "text": "New", "minutes": 20})
        self.assertEqual(got, {"saved": True, "created": True, "id": "uabc"})
        add.assert_called_once_with("2027-02-01", "New", 20, None, None)
        with patch("services.planner.change_task", return_value={"removed": True}) as change:
            got = self.call("save_planner_task", {"id": "t1_5", "remove": True})
        self.assertEqual(got, {"saved": True, "id": "t1_5", "removed": True})
        change.assert_called_once_with("t1_5", None, None, None, True, False)
        with self.assertRaises(planner.PlannerError):
            self.call("save_planner_task", {"remove": True})
