"""Shoot plans ("How to film it" on Planner posts), made-up plans only."""
import json
import os
import unittest
from contextlib import contextmanager
from datetime import date
from unittest.mock import patch

from services import mcp_server, shoot_plans

PLAN = {
    "date": "2027-01-04", "day": "Mon", "brand": "gladcodes", "type": "Reel", "format": "Type & Reveal",
    "hook": "A made-up hook", "length": "about 30 seconds",
    "setup": ["A lamp on the left.", ""],
    "clips": [{"clip": "A", "film": "You type `x = 1`", "angle": "Close", "extra": "dropped"}],
    "edit": [{"section": "Hook", "time": "0:00-0:04", "clip": "A", "words": "**Hi** / there", "voice": "", "sound": "Typing"}],
    "endings": [], "face": None, "notes": ["Keep it short."], "post": ["Post it."],
    "gemini": [{"id": "G01", "title": "Desk", "prompt": "A made-up prompt."}, "G02"],
    "unknown": "ignored",
}


class FakeCursor:
    def __init__(self):
        self.sql, self.rows, self.rowcount = [], [], 1

    def executemany(self, sql, rows):
        self.sql.append(sql)
        self.rows.extend(rows)

    def execute(self, sql, params=()):
        self.sql.append(sql)
        self.rows.append(params)


def fake_tx(cursor):
    @contextmanager
    def tx():
        yield cursor
    return tx


class CleanTests(unittest.TestCase):
    def test_keeps_known_fields_only(self):
        got = shoot_plans.clean_plan(PLAN)
        self.assertNotIn("unknown", got)
        self.assertNotIn("endings", got)
        self.assertNotIn("face", got)
        self.assertEqual(got["setup"], ["A lamp on the left."])
        self.assertEqual(got["clips"], [{"clip": "A", "film": "You type `x = 1`", "angle": "Close"}])
        self.assertEqual(got["edit"][0], {"section": "Hook", "time": "0:00-0:04", "clip": "A",
                                          "words": "**Hi** / there", "sound": "Typing"})
        self.assertEqual(got["gemini"], [{"id": "G01", "title": "Desk", "prompt": "A made-up prompt."}, {"id": "G02"}])
        self.assertEqual(shoot_plans.plan_key(got), "2027-01-04|gladcodes")

    def test_numbers_become_text(self):
        got = shoot_plans.clean_plan({"date": "2027-01-09", "brand": "Genri", "photos": [{"n": 1, "shoot": "x"}]})
        self.assertEqual(got["photos"], [{"n": "1", "shoot": "x"}])
        self.assertEqual(got["brand"], "genri")

    def test_task_id_key(self):
        got = shoot_plans.clean_plan({"date": "2027-01-09", "brand": "genri", "task_id": "n0109"})
        self.assertEqual(shoot_plans.plan_key(got), "id:n0109")

    def test_rejects_bad_plans(self):
        for bad in ({"brand": "gladcodes"}, {"date": "2027-13-01", "brand": "gladcodes"},
                    {"date": "2027-01-01", "brand": "other"}, {"date": "2027-01-01", "brand": "genri", "task_id": "../x"},
                    {"date": "2027-01-01", "brand": "genri", "clips": "nope"},
                    {"date": "2027-01-01", "brand": "genri", "clips": ["nope"]},
                    {"date": "2027-01-01", "brand": "genri", "gemini": [{"id": "bad id!"}]},
                    {"date": "2027-01-01", "brand": "genri", "setup": ["x" * (shoot_plans.MAX_TEXT + 1)]},
                    {"date": "2027-01-01", "brand": "genri", "notes": ["x"] * (shoot_plans.MAX_ITEMS + 1)},
                    "nope"):
            with self.assertRaises(shoot_plans.PlanError):
                shoot_plans.clean_plan(bad)

    def test_error_never_repeats_plan_text(self):
        with self.assertRaises(shoot_plans.PlanError) as err:
            shoot_plans.clean_plan({"date": "2027-01-01", "brand": "genri", "hook": "secret words " * 50})
        self.assertNotIn("secret", str(err.exception))


class SaveTests(unittest.TestCase):
    def test_saves_all_or_none(self):
        cursor = FakeCursor()
        with patch("services.shoot_plans.transaction", fake_tx(cursor)):
            got = shoot_plans.save_plans([PLAN, dict(PLAN, date="2027-01-06", brand="genri")])
            with self.assertRaises(shoot_plans.PlanError):
                shoot_plans.save_plans([PLAN, {"date": "bad"}])
            with self.assertRaises(shoot_plans.PlanError):
                shoot_plans.save_plans([])
            with self.assertRaises(shoot_plans.PlanError):
                shoot_plans.save_plans([PLAN] * (shoot_plans.MAX_PLANS + 1))
        self.assertEqual(got, {"saved": 2, "dates": ["2027-01-04", "2027-01-06"]})
        self.assertEqual(len(cursor.sql), 1)
        self.assertIn("ON DUPLICATE KEY UPDATE", cursor.sql[0])
        self.assertEqual([r[:5] for r in cursor.rows], [(2027, "2027-01-04|gladcodes", "2027-01-04", "gladcodes", None),
                                                        (2027, "2027-01-06|genri", "2027-01-06", "genri", None)])

    def test_plans_for(self):
        rows = [{"plan_key": "2027-01-04|gladcodes", "data": json.dumps({"date": "2027-01-04"})},
                {"plan_key": "broken", "data": "{"}]
        with patch("services.shoot_plans.query", return_value=rows):
            self.assertEqual(shoot_plans.plans_for(2027), {"2027-01-04|gladcodes": {"date": "2027-01-04"}})

    def test_remove(self):
        cursor = FakeCursor()
        with patch("services.shoot_plans.transaction", fake_tx(cursor)):
            self.assertTrue(shoot_plans.remove_plan("2027-01-04", "gladcodes"))
        self.assertEqual(cursor.rows[0], (2027, "2027-01-04|gladcodes"))

    def test_connector_tool(self):
        with patch("services.shoot_plans.save_plans", return_value={"saved": 1, "dates": ["2027-01-04"]}) as save:
            got = mcp_server.call_tool("save_shoot_plans", {"plans": [PLAN]}, date(2027, 1, 2))
        self.assertEqual(got["saved"], 1)
        save.assert_called_once_with([PLAN])
        self.assertIn("save_shoot_plans", [t["name"] for t in mcp_server.TOOLS])


if __name__ == "__main__":
    unittest.main()
