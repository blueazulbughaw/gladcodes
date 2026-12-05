"""Shared chart-series lookup used by both the public dashboard/home teaser
and the admin dashboard snapshot.
"""
from database.db import query


def get_chart_series(metric_key):
    """labels/data pair for one chart_metrics series, in sort_order.

    Key is "data", not "values" — dict has a builtin .values() method, and
    Jinja's attribute-access fallback (foo.values) would silently return
    that bound method instead of the dict item.
    """
    rows = query(
        "SELECT period_label, value FROM chart_metrics WHERE metric_key = %s ORDER BY sort_order",
        (metric_key,),
    )
    return {
        "labels": [row["period_label"] for row in rows],
        "data": [float(row["value"]) for row in rows],
    }


# The sample numbers database/schema.sql seeds chart_metrics with. /dashboard
# promises every number is real, so a chart still holding only these is
# hidden until real numbers are entered in admin (then it shows by itself).
SAMPLE_SERIES = {
    "coding_hours_weekly": {"W1": 8, "W2": 11, "W3": 9, "W4": 14, "W5": 12, "W6": 16, "W7": 15, "W8": 18},
    "features_shipped_monthly": {"Jan": 2, "Feb": 3, "Mar": 5, "Apr": 4, "May": 6},
    "learning_metrics": {"Rust": 22, "System design": 30, "Public speaking": 14},
    "beta_users": {"current": 42, "target": 100},
}


def has_real_data(metric_key, series):
    """False when a series is empty, or every point in it is a seeded sample
    (deleting a sample row doesn't make the rest real)."""
    if not series["labels"]:
        return False
    sample = SAMPLE_SERIES.get(metric_key, {})
    return any(sample.get(label) != value for label, value in zip(series["labels"], series["data"]))
