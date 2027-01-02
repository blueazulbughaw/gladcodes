"""Today's summary (services/day_summaries.py and its connector tools), made-up words only."""
import unittest
from datetime import date
from unittest.mock import patch

from services import day_summaries, mcp_server

TODAY = date(2027, 1, 2)
OLD = {"summary_day": date(2027, 1, 2), "did": "Applied to 3 roles.", "in_the_way": "", "tomorrow": "Start earlier."}


class SaveTests(unittest.TestCase):
    def test_new_day_saves(self):
        with patch("services.day_summaries.query_one", return_value=None), \
             patch("services.day_summaries.execute") as execute:
            got = day_summaries.save(TODAY, "  Wrote the post. ", None, "Film at 9.")
        self.assertEqual(got, {"needs_choice": False, "added": False, "replaced": False})
        params = execute.call_args[0][1]
        self.assertEqual(params[:4], (TODAY, "Wrote the post.", "", "Film at 9."))

    def test_existing_day_asks_first(self):
        with patch("services.day_summaries.query_one", return_value=OLD), \
             patch("services.day_summaries.execute") as execute:
            got = day_summaries.save(TODAY, "More.")
        self.assertTrue(got["needs_choice"])
        self.assertEqual(got["existing"]["did"], "Applied to 3 roles.")
        execute.assert_not_called()

    def test_add_goes_below_and_replace_swaps(self):
        with patch("services.day_summaries.query_one", return_value=OLD), \
             patch("services.day_summaries.execute") as execute:
            added = day_summaries.save(TODAY, "Called a recruiter.", "Slow wifi.", None, if_exists="add")
            self.assertEqual(execute.call_args[0][1][1:4],
                             ("Applied to 3 roles.\n\nCalled a recruiter.", "Slow wifi.", "Start earlier."))
            replaced = day_summaries.save(TODAY, "Only this.", if_exists="replace")
            self.assertEqual(execute.call_args[0][1][1:4], ("Only this.", "", ""))
        self.assertTrue(added["added"])
        self.assertTrue(replaced["replaced"])

    def test_bad_input(self):
        for kwargs in ({"did": ""}, {"did": 5}, {"did": "x" * (day_summaries.MAX_TEXT + 1)},
                       {"did": "ok", "if_exists": "maybe"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(day_summaries.SummaryError):
                day_summaries.save(TODAY, **kwargs)

    def test_year_is_newest_first(self):
        with patch("services.day_summaries.query", return_value=[OLD]) as q:
            got = day_summaries.for_year(2027)
        self.assertIn("DESC", q.call_args[0][0])
        self.assertEqual(q.call_args[0][1], (date(2027, 1, 1), date(2027, 12, 31)))
        self.assertEqual(got, [{"date": "2027-01-02", "did": "Applied to 3 roles.", "in_the_way": "",
                                "tomorrow": "Start earlier."}])


class ConnectorTests(unittest.TestCase):
    def test_tools_are_listed(self):
        names = {t["name"] for t in mcp_server.TOOLS}
        self.assertTrue({"save_day_summary", "get_day_summaries"} <= names)
        self.assertIn("save_day_summary", mcp_server.INSTRUCTIONS)
        self.assertIn("emotions summary", mcp_server.INSTRUCTIONS)

    def test_save_defaults_to_today(self):
        with patch("services.day_summaries.save", return_value={"needs_choice": False, "added": False,
                                                                 "replaced": False}) as save:
            out = mcp_server.call_tool("save_day_summary", {"did": "Shipped it."}, TODAY)
        save.assert_called_once_with(TODAY, "Shipped it.", None, None, "ask")
        self.assertTrue(out["saved"])
        self.assertIn("save_planner_task", out["next_step"])

    def test_save_needs_choice(self):
        with patch("services.day_summaries.save", return_value={"needs_choice": True, "existing": {"did": "x"}}):
            out = mcp_server.call_tool("save_day_summary", {"did": "y"}, TODAY)
        self.assertFalse(out["saved"])
        self.assertTrue(out["needs_choice"])

    def test_no_future_days(self):
        reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "save_day_summary", "arguments": {"date": "2027-01-03", "did": "x"}}}, lambda: TODAY)
        self.assertTrue(reply["result"]["isError"])

    def test_read_a_month(self):
        with patch("services.day_summaries.between", return_value=[]) as between:
            out = mcp_server.call_tool("get_day_summaries", {"date": "2026-12-03", "end_date": "2027-01-02"}, TODAY)
        between.assert_called_once_with(date(2026, 12, 3), date(2027, 1, 2))
        self.assertEqual(out, {"summaries": []})

    def test_range_limits(self):
        for args in ({"date": "2026-12-01", "end_date": "2027-01-02"}, {"date": "2027-01-02", "end_date": "2027-01-01"}):
            reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "get_day_summaries", "arguments": args}}, lambda: TODAY)
            self.assertTrue(reply["result"]["isError"], args)


if __name__ == "__main__":
    unittest.main()
