"""The "numbers behind the building" counters (home page + /dashboard),
calculated from real data instead of hand-typed values.

stat_counters still holds each row's label, suffix and order (so they can be
renamed in admin). A row whose label mentions project, journal, commit or
streak gets its value calculated here; the stored value is only a fallback
for when GitHub can't be reached. Any other row is shown exactly as stored.
"""
from database.db import query, query_one
from services.github import configured_username, get_contribution_stats


def _count(sql):
    row = query_one(sql)
    return int(row["n"]) if row and row.get("n") is not None else None


def get_live_stats():
    rows = query("SELECT * FROM stat_counters ORDER BY sort_order")
    github = None
    github_checked = False
    stats = []
    for row in rows:
        row = dict(row)
        label = (row.get("label") or "").lower()
        value = None
        if "project" in label:
            value = _count("SELECT COUNT(*) AS n FROM projects WHERE status IN ('in_progress', 'experimental')")
        elif "journal" in label:
            value = _count("SELECT COUNT(*) AS n FROM journal_posts WHERE status = 'published'")
        elif "commit" in label or "streak" in label:
            if not github_checked:  # one GitHub lookup for both rows
                github = get_contribution_stats(configured_username())
                github_checked = True
            if github:
                value = github["commits_this_year"] if "commit" in label else github["streak_days"]
        if value is not None:
            row["value"] = value
        stats.append(row)
    return stats
