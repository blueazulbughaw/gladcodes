"""The yearly Planner: services/planner.py, services/planner_goals.py and the
/gc-admin/planner pages."""
import io
import json
import unittest
from datetime import date, datetime
from unittest.mock import patch

import mfa_stub
from app import create_app
from blueprints.admin.auth import COOKIE_NAME, issue_token
from blueprints.admin.csrf import CSRF_COOKIE_NAME
from services import planner, planner_goals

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
                planner.save_file(raw, 2027)
        with patch("services.planner.execute") as execute:
            planner.save_file(PAGE.encode(), 2027)
        self.assertEqual(execute.call_args[0][1][:3], (2027, "planner", PAGE))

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
        for target, value in (("blueprints.admin.planner.local_today", date(2027, 1, 4)),
                              ("services.planner_goals.goals", []),
                              ("services.planner.get_content", None),
                              ("services.planner.year_info", {"week2_start": date(2027, 1, 11),
                                                              "job_start": date(2027, 3, 1)})):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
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
        self.assertIn("planner (.html)", body)
        self.assertNotIn("planner-host.js", body)
        self.assertIn(" Planner</span>", body)  # menu link
        self.assertIn("Your 2027 planner isn", body)
        self.assertIn('class="admin-back" href="/gc-admin/me"', body)

    def test_page_with_file_draws_the_planner_in_the_site(self):
        row = {"body": PAGE, "updated_at": datetime(2026, 12, 31)}
        with patch("services.planner.get_file", return_value=row):
            body = self.client.get("/gc-admin/planner").get_data(as_text=True)
            raw = self.client.get("/gc-admin/planner/file")
        self.assertIn("js/planner.js", body)
        self.assertIn("css/planner.css", body)
        self.assertIn("js/planner-import.js", body)  # words not moved out of the file yet
        self.assertNotIn("planner-host.js", body)
        self.assertNotIn("planner-theme.css", body)
        self.assertIn('data-state-url="/gc-admin/planner/state?year=2027"', body)
        self.assertIn('data-week2="2027-01-11"', body)
        self.assertIn('data-job-start="2027-03-01"', body)
        self.assertIn("classic=1", body)  # the way back
        self.assertNotIn(":root{--b:red}", body)  # the file is never inlined
        self.assertEqual(raw.mimetype, "text/plain")
        self.assertEqual(raw.get_data(as_text=True), PAGE)
        self.assertEqual(raw.headers["Cache-Control"], "no-store")

    def test_moved_words_need_no_import(self):
        row = {"body": PAGE, "updated_at": datetime(2026, 12, 31)}
        with patch("services.planner.get_file", return_value=row), \
             patch("services.planner.get_content", return_value={"weeks": {"1": ["x", "y"]}, "areas": {"N": "Posts"}}):
            body = self.client.get("/gc-admin/planner").get_data(as_text=True)
        self.assertIn("js/planner.js", body)
        self.assertNotIn("planner-import.js", body)

    def test_classic_keeps_the_old_file(self):
        row = {"body": PAGE, "updated_at": datetime(2026, 12, 31)}
        with patch("services.planner.get_file", return_value=row):
            body = self.client.get("/gc-admin/planner?classic=1").get_data(as_text=True)
        self.assertIn("planner-host.js", body)
        self.assertNotIn("js/planner.js", body)
        self.assertIn("Back to the planner", body)

    def test_content_endpoints(self):
        words = {"weeks": {"1": ["Theme", "Top"]}, "areas": {"N": "Posts", "C": "Review", "F": "Faith"}}
        with patch("services.planner.get_content", return_value=words), \
             patch("services.planner.get_file", return_value=None):
            got = self.client.get("/gc-admin/planner/content")
        self.assertEqual(list(got.get_json()["content"]["areas"]), ["N", "C", "F"])  # the planner's own order
        self.assertEqual(got.headers["Cache-Control"], "no-store")
        with patch("services.planner.execute") as execute:
            ok = self.client.post("/gc-admin/planner/content", data={
                "csrf_token": "tok", "data": (io.BytesIO(json.dumps(words).encode()), "c.json")},
                content_type="multipart/form-data")
            bad = self.client.post("/gc-admin/planner/content", data={
                "csrf_token": "tok", "data": (io.BytesIO(b"{}"), "c.json")}, content_type="multipart/form-data")
            no_csrf = self.client.post("/gc-admin/planner/content", data={
                "data": (io.BytesIO(json.dumps(words).encode()), "c.json")}, content_type="multipart/form-data")
        self.assertEqual(ok.get_json(), {"ok": True})
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(execute.call_args[0][1][:2], (2027, "content"))
        self.assertEqual((bad.status_code, no_csrf.status_code), (400, 400))

    def test_upload(self):
        with patch("services.planner.save_file") as save, patch("services.planner.clear_tasks") as clear, \
             patch("services.planner.clear_content") as clear_words:
            resp = self.client.post("/gc-admin/planner/file", data={
                "csrf_token": "tok", "file": (io.BytesIO(PAGE.encode()), "planner.html")},
                content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 302)
        save.assert_called_once()
        clear.assert_called_once_with(2027)  # the next open sends the new file's tasks
        clear_words.assert_called_once_with(2027)  # ...and moves its words again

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
             patch("services.planner.applied_by_day", return_value={"2027-01-04": 3}), \
             patch("services.day_summaries.for_year", return_value=[{"date": "2027-01-04", "did": "x"}]) as sums:
            state = self.client.get("/gc-admin/planner/state?year=2027").get_json()
        self.assertEqual(state, {"docs": {"ticks": {"c0101": 1}}, "applied": {"2027-01-04": 3},
                                 "summaries": [{"date": "2027-01-04", "did": "x"}]})
        sums.assert_called_once_with(2027)
        with patch("services.planner.execute") as execute:
            ok = self.client.post("/gc-admin/planner/state/ticks",
                                  data={"csrf_token": "tok", "data": json.dumps({"c0101": 1, "y1_3": 1})})
            bad = self.client.post("/gc-admin/planner/state/ticks", data={"csrf_token": "tok", "data": "[]"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(json.loads(execute.call_args[0][1][2]), {"y1_3": 1})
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
            count = planner.import_tasks(payload, 2027)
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
        self.assertEqual({r[0] for r in cursor.rows}, {2027})
        got = {(r[1], r[2]) for r in cursor.rows}
        self.assertEqual(got, {("c0104", ""), ("t1_5", "W"), ("t1_5", "S"), ("n0104", "S")})
        stored = [json.loads(r[5]) for r in cursor.rows if r[1] == "c0104"][0]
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

    INFO = {"week2_start": date(2027, 1, 11), "job_start": date(2027, 3, 1)}

    def day(self, day, rows, docs, extra=None):
        def fake_query(sql, params=()):
            self.assertEqual(params[0], day.year)
            ids = set(params[2:])
            return sorted([r for r in rows if r["day"] == params[1] or r["task_id"] in ids],
                          key=lambda r: (r["day"], r["pos"]))
        with patch("services.planner.query", side_effect=fake_query):
            return planner.day_tasks(day, docs, extra or {"add": [], "over": {}}, self.INFO)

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
        light = {"w%d" % planner.week_of(d, self.INFO["week2_start"]): {"light": 1}, "set": {"job": "search"}}
        self.assertEqual([t["id"] for t in self.day(d, rows, light)], ["k1"])

    def test_week_of_matches_the_planner(self):
        start = planner.default_week2(2027)
        self.assertEqual(start, date(2027, 1, 11))
        for day, week in ((date(2027, 1, 1), 1), (date(2027, 1, 10), 1), (date(2027, 1, 11), 2),
                          (date(2027, 1, 18), 3), (date(2027, 12, 31), 52)):
            self.assertEqual(planner.week_of(day, start), week, day)

    def test_repeating_tasks_and_new_words(self):
        d = date(2027, 1, 5)
        rows = [_row("d0105", d, 0), _row("m1", d, 1)]
        extra = {"over": {"d0105": {"t": "Other words", "f": "Said"}},
                 "add": [{"id": "fit0105", "d": "2027-01-05", "t": {"t": "Stretch", "m": 20, "a": "H"}},
                         {"id": "say0105", "d": "2027-01-05", "t": {"t": "Read", "m": 1, "a": "D", "key": True}},
                         {"id": "fit0106", "d": "2027-01-06", "t": {"t": "Another day", "m": 20, "a": "H"}}]}
        by_id = {t["id"]: t for t in self.day(d, rows, {"ticks": {"fit0105": 1}}, extra)}
        self.assertEqual(set(by_id), {"d0105", "m1", "fit0105", "say0105"})
        self.assertEqual(by_id["d0105"]["t"], "Other words")
        self.assertTrue(by_id["fit0105"]["done"])
        moved = {"edits": {"e": {"fit0106": {"d": "2027-01-05"}, "fit0105": {"h": 1}}}}
        self.assertEqual({t["id"] for t in self.day(d, rows, moved, extra)}, {"d0105", "m1", "fit0106", "say0105"})
        light = {"w1": {"light": 1}}
        self.assertEqual([t["id"] for t in self.day(d, rows, light, extra)], ["say0105"])

    def test_set_tick(self):
        with patch("services.planner.load_docs", return_value={"ticks": {"a1": 1}}), \
             patch("services.planner.save_doc") as save:
            planner.set_tick("b2", True, 2027)
            self.assertEqual(save.call_args[0], ("ticks", {"a1": 1, "b2": 1}, 2027))
        with patch("services.planner.load_docs", return_value={"ticks": {"a1": 1}}), \
             patch("services.planner.save_doc") as save:
            planner.set_tick("a1", False, 2027)
            self.assertEqual(save.call_args[0], ("ticks", {}, 2027))
        with self.assertRaises(planner.PlannerError):
            planner.set_tick("../x", True, 2027)

    def test_changes_go_in_the_edits_document(self):
        saved = {}

        def save(key, data, year):
            self.assertEqual(year, 2027)
            saved[key] = json.loads(json.dumps(data))
        docs = {"edits": {"e": {}, "a": {"umine": {"d": "2027-01-04", "t": "Mine", "m": 15}}}}
        with patch("services.planner.load_docs", side_effect=lambda year: json.loads(json.dumps(docs))), \
             patch("services.planner.save_doc", side_effect=save), \
             patch("services.planner.query_one", side_effect=lambda sql, p: {"task_id": p[1]} if p[1] == "t1_5" else None), \
             patch("services.planner_goals.extras", return_value={"add": [], "over": {}}):
            planner.change_task("t1_5", 2027, day_text="2027-01-06", text="New words", minutes=30)
            self.assertEqual(saved["edits"]["e"]["t1_5"], {"t": "New words", "m": 30, "d": "2027-01-06"})
            planner.change_task("t1_5", 2027, remove=True)
            self.assertEqual(saved["edits"]["e"]["t1_5"], {"h": 1})
            planner.change_task("t1_5", 2027, restore=True)
            self.assertNotIn("t1_5", saved["edits"]["e"])
            planner.change_task("umine", 2027, remove=True)
            self.assertNotIn("umine", saved["edits"]["a"])
            new_id = planner.add_task("2027-02-01", "A new one", 25, "Finished", "C")
            self.assertEqual(saved["edits"]["a"][new_id], {"d": "2027-02-01", "t": "A new one", "m": 25, "f": "Finished", "a": "C"})
            for bad in (lambda: planner.change_task("nope", 2027, text="x"), lambda: planner.change_task("t1_5", 2027),
                        lambda: planner.add_task("2026-05-01", "x"), lambda: planner.add_task("2027-05-01", " "),
                        lambda: planner.add_task("2027-05-01", "x", minutes=0), lambda: planner.add_task("2027-05-01", "x", area="faith")):
                with self.assertRaises(planner.PlannerError):
                    bad()


class ContentTests(unittest.TestCase):
    def test_clean_content(self):
        good = {"weeks": {"1": ["a", "b"]}, "areas": {"N": "Posts"}, "pages": {"tools": "<p>x</p>"}, "goals": []}
        self.assertEqual(json.loads(planner.clean_content(json.dumps(good).encode())), good)
        for bad in (b"not json", b"[]", json.dumps({"areas": {"N": "x"}}),
                    json.dumps(dict(good, goals={})), json.dumps(dict(good, pages={"bad name!": "x"})),
                    json.dumps(dict(good, title=5))):
            with self.assertRaises(planner.PlannerError):
                planner.clean_content(bad)

    def test_get_content(self):
        with patch("services.planner.query_one", return_value={"body": '{"weeks": {"1": []}}'}):
            self.assertEqual(planner.get_content(2027), {"weeks": {"1": []}})
        with patch("services.planner.query_one", return_value={"body": "oops"}):
            self.assertIsNone(planner.get_content(2027))
        with patch("services.planner.query_one", return_value=None):
            self.assertIsNone(planner.get_content(2027))


class TaskPageTests(unittest.TestCase):
    setUp = PageTests.setUp

    def test_tasks_endpoints(self):
        with patch("services.planner.load_tasks", return_value=[{"id": "a1", "v": "", "d": "2027-01-01", "t": {"t": "x"}}]), \
             patch("services.planner_goals.extras", return_value={"add": [], "over": {}}), \
             patch("services.shoot_plans.plans_for", return_value={"2027-01-01|gladcodes": {"date": "2027-01-01"}}):
            got = self.client.get("/gc-admin/planner/tasks").get_json()
        self.assertEqual(got["tasks"][0]["id"], "a1")
        self.assertEqual(got["shoot"], {"2027-01-01|gladcodes": {"date": "2027-01-01"}})
        self.assertEqual((got["year"], got["goals"], got["extra"]), (2027, [], {"add": [], "over": {}}))
        payload = json.dumps({"working": {}, "search": {}}).encode()
        with patch("services.planner.import_tasks", return_value=7) as imp:
            ok = self.client.post("/gc-admin/planner/tasks", data={
                "csrf_token": "tok", "data": (io.BytesIO(payload), "tasks.json")}, content_type="multipart/form-data")
            missing = self.client.post("/gc-admin/planner/tasks", data={"csrf_token": "tok"})
            no_csrf = self.client.post("/gc-admin/planner/tasks", data={
                "data": (io.BytesIO(payload), "tasks.json")}, content_type="multipart/form-data")
        self.assertEqual(ok.get_json(), {"ok": True, "count": 7})
        imp.assert_called_once_with({"working": {}, "search": {}}, 2027)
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
        tick.assert_called_with("a1", True, 2027)

    def test_page_passes_the_tasks_url(self):
        row = {"body": PAGE, "updated_at": datetime(2026, 12, 31)}
        with patch("services.planner.get_file", return_value=row):
            body = self.client.get("/gc-admin/planner").get_data(as_text=True)
        self.assertIn('data-tasks-url="/gc-admin/planner/tasks?year=2027"', body)


class ConnectorTests(unittest.TestCase):
    TODAY = date(2027, 1, 4)

    def call(self, name, args):
        from services import mcp_server
        return mcp_server.call_tool(name, args, self.TODAY)

    def test_get_tasks_for_a_range(self):
        task = {"id": "t1_5", "t": "Made-up", "f": "Done", "m": 30, "a": "W", "key": True, "done": False}
        with patch("services.planner.tasks_ready", return_value=True), \
             patch("services.planner.merged_docs", return_value={}), \
             patch("services.planner_goals.extras", return_value={"add": [], "over": {}}), \
             patch("services.planner.year_info", return_value={}), \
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
        change.assert_called_once_with("t1_5", 2027, None, None, None, True, False)
        with self.assertRaises(planner.PlannerError):
            self.call("save_planner_task", {"remove": True})


class PostTests(unittest.TestCase):
    """save_gladcodes_post, with made-up posts only."""
    POST = {"a": "N", "t": "GladCodes: Old words", "m": 20, "where": "@Made on Insta", "tags": "#old",
            "cap": {"topic": "Old", "hook": "Old hook", "show": "Old show", "cap": "Old caption"}}

    def save(self, rows, **kw):
        from contextlib import contextmanager
        cursor = FakeCursor()
        cursor.executemany = lambda sql, rows: cursor.rows.extend(rows) or cursor.sql.append(sql)

        @contextmanager
        def tx():
            yield cursor
        with patch("services.planner.query", return_value=rows), patch("services.planner.transaction", tx):
            got = planner.save_post("e0104", 2027, **kw)
        return got, cursor

    def test_rewrites_every_side_of_a_post(self):
        rows = [{"variant": "W", "data": json.dumps(self.POST)}, {"variant": "S", "data": json.dumps(self.POST)}]
        got, cursor = self.save(rows, text="New words", hook="New hook", show="A screen recording",
                                caption="Hi there", tags="#gladcodes", pin="Say hi")
        self.assertEqual(got, {"text": "GladCodes: New words"})
        self.assertEqual([r[3] for r in cursor.rows], ["W", "S"])
        data = json.loads(cursor.rows[0][0])
        self.assertEqual(data["t"], "GladCodes: New words")
        self.assertEqual(data["cap"], {"topic": "New words", "hook": "New hook", "show": "A screen recording",
                                       "cap": "Hi there", "pin": "Say hi"})
        self.assertEqual(data["tags"], "#gladcodes")
        self.assertIn('"New hook"', data["how"][1])
        self.assertIn("@Made on Insta", data["how"][3])
        self.assertEqual(data["m"], 20)
        self.assertIn("UPDATE planner_tasks", cursor.sql[0])

    def test_no_caption_keeps_tags(self):
        got, cursor = self.save([{"variant": "", "data": json.dumps(self.POST)}],
                                text="GladCodes: Topic", hook="Hook", show="Show")
        data = json.loads(cursor.rows[0][0])
        self.assertEqual(data["cap"]["cap"], "")
        self.assertNotIn("pin", data["cap"])
        self.assertEqual(data["tags"], "#old")

    def test_only_gladcodes_posts(self):
        other = dict(self.POST, t="Genri Labs: tip")
        for rows in ([], [{"variant": "", "data": json.dumps(other)}],
                     [{"variant": "", "data": json.dumps(dict(self.POST, a="M"))}]):
            with self.assertRaises(planner.PlannerError):
                self.save(rows, text="x", hook="y", show="z")
        with self.assertRaises(planner.PlannerError):
            planner.save_post("../x", 2027, "x", "y", "z")

    def test_connector_tool(self):
        from services import mcp_server
        with patch("services.planner.save_post", return_value={"text": "GladCodes: x"}) as save:
            got = mcp_server.call_tool("save_gladcodes_post", {"id": "i0101", "text": "x", "hook": "h", "show": "s"},
                                       date(2027, 1, 2))
        self.assertEqual(got, {"saved": True, "id": "i0101", "text": "GladCodes: x"})
        save.assert_called_once_with("i0101", 2027, "x", "h", "s", None, None, None)
        self.assertIn("save_gladcodes_post", [t["name"] for t in mcp_server.TOOLS])


# ---------- goals, repeating tasks and declarations (made-up content only) ----------

def _setup(**changes):
    goal = {"key": "garden", "area": "H", "area_name": "Garden", "short": "Plants", "color": "#FFD9CE",
            "progress": {"prefix": "pl", "total": 10, "unit": "plants"}, "title": "A green balcony", "what": "Water them.",
            "success": "Ten plants.", "time": "An hour", "control": "Water", "not_control": "Weather", "rule": "Keep going."}
    routine = {"key": "plants", "kind": "add", "prefix": "pl", "weekdays": [2, 4], "start": "01-05", "area": "H", "minutes": 20,
               "sets": {"2": [{"text": "Tue A", "steps": ["One"]}, {"text": "Tue B"}], "4": [{"text": "Thu"}]},
               "finish": [{"from": "01-01", "text": "Short"}, {"from": "02-01", "text": "Long"}]}
    return {"year": 2027, "goals": [goal], "routines": [routine],
            "declarations": [{"text": "A made-up line.", "ref": "Somewhere 1:1"}], **changes}


class GoalsTests(unittest.TestCase):
    def clean(self, data):
        return planner_goals._clean_setup(json.dumps(data).encode())

    def test_setup_file_is_checked_before_saving(self):
        year, goals, routines, spoken = self.clean(_setup())
        self.assertEqual((year, goals[0][0], routines[0][0]), (2027, "garden", "plants"))
        self.assertEqual(spoken, [("A made-up line.", "Somewhere 1:1")])
        bad_goal = dict(_setup()["goals"][0], color="red;}")
        bad_routine = dict(_setup()["routines"][0], weekdays=[8])
        for data in (_setup(year=2026), _setup(goals=[bad_goal]), _setup(routines=[bad_routine]), _setup(goals="x"), [],
                     {"year": 2027}):
            with self.assertRaises(planner.PlannerError, msg=repr(data)[:80]):
                self.clean(data)

    def test_sets_take_turns_week_by_week(self):
        routine = dict(self.clean(_setup())[2][0][1])
        got = {t["id"]: t["t"] for t in planner_goals._added(2027, routine)}
        self.assertEqual([got[i]["t"] for i in ("pl0105", "pl0112", "pl0119", "pl0107")], ["Tue A", "Tue B", "Tue A", "Thu"])
        self.assertEqual((got["pl0105"]["f"], got["pl0202"]["f"]), ("Short", "Long"))
        self.assertNotIn("pl0106", got)

    def test_new_words_only_on_tasks_that_exist(self):
        rows = [{"task_id": f"d{d:%m%d}", "day": d} for d in (date(2027, 1, 5), date(2027, 1, 6), date(2027, 1, 12))]
        routine = {"prefix": "d", "weekdays": [2], "start": "01-01", "text": "Say it", "finish": "Said",
                   "first_of_month": {"text": "Record it", "finish": "Recorded"}}
        with patch("services.planner_goals.query", return_value=rows):
            got = planner_goals._replaced(2027, routine)
        self.assertEqual({k: v["t"] for k, v in got.items()}, {"d0105": "Record it", "d0112": "Say it"})


class DeclarationTests(unittest.TestCase):
    def test_three_a_day_start_on_monday(self):
        from services import declarations
        rows = [{"id": n} for n in range(1, 22)]
        ids = lambda day: [r["id"] for r in declarations.for_day(day, rows)]  # noqa: E731
        self.assertEqual(ids(date(2027, 1, 4)), [1, 2, 3])
        self.assertEqual(ids(date(2027, 1, 10)), [19, 20, 21])
        self.assertEqual(ids(date(2027, 1, 11)), [1, 2, 3])
        self.assertEqual(declarations.for_day(date(2027, 1, 4), rows[:2]), rows[:2])

    def test_move_rewrites_the_order(self):
        from contextlib import contextmanager

        from services import declarations
        cursor = FakeCursor()

        @contextmanager
        def tx():
            yield cursor
        with patch("services.declarations.transaction", tx), \
             patch("services.declarations.all_rows", return_value=[{"id": 5}, {"id": 7}, {"id": 9}]):
            declarations.move(9, -1)
            self.assertEqual(cursor.rows, [(1, 5), (2, 9), (3, 7)])
            declarations.move(5, -1)
            self.assertEqual(len(cursor.rows), 3)  # already first: nothing written
