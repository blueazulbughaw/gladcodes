"""Load "How to film it" shoot plans into the Planner from JSON files, over SSH
on the server (the route that works while Claude's connector hasn't picked up
save_shoot_plans yet). Uses the app's own services/shoot_plans.save_plans, so
the same checks apply; all plans in a file are checked before any is saved.

    cd ~/gladcodes_app
    ~/virtualenv/gladcodes_app/3.9/bin/python scripts/load_shoot_plans.py 2027-01.json [2027-02.json ...]

Each file is a list of plans (one object per post, with date and brand). The
database settings come from the same environment the app uses (.env or the
variables set for the shell). Prints counts only, never plan text.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from services import shoot_plans  # noqa: E402


def main(paths):
    if not paths:
        print(__doc__)
        return 2
    app = create_app()
    total = 0
    with app.app_context():
        for path in paths:
            with open(path, encoding="utf-8") as f:
                items = json.load(f)
            if isinstance(items, dict):
                items = items.get("plans", [items])
            for start in range(0, len(items), shoot_plans.MAX_PLANS):
                try:
                    got = shoot_plans.save_plans(items[start:start + shoot_plans.MAX_PLANS])
                except shoot_plans.PlanError as e:
                    print(f"{os.path.basename(path)}: not saved: {e}")
                    return 1
                total += got["saved"]
            print(f"{os.path.basename(path)}: {len(items)} plans saved")
    print(f"Done: {total} plans")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
