"""GitHub push webhook: POST /hooks/github clears the GitHub cache so the next
page load shows a push right away instead of after the cache TTL.

Its own blueprint because api_bp puts /api/v1 in front of every URL. No CSRF
or login: GitHub can't send either, and the HMAC signature is the
protection. Anything that isn't correctly signed (or arrives while
GITHUB_WEBHOOK_SECRET is unset) gets an empty 404, so the endpoint doesn't
reveal that it exists. Not in the sitemap, not linked anywhere.
"""
import hashlib
import hmac

from flask import Blueprint, current_app, request

from database.db import execute

hooks_bp = Blueprint("hooks", __name__, url_prefix="/hooks")

# The github_cache rows a push can make stale (services/github.py).
CACHE_PREFIXES = ("profile:%", "activity:%", "stats:%")


def signature_ok(secret: str, body: bytes, header: str) -> bool:
    if not secret or not header:
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


# GET is accepted only so it gets the same empty 404 (not a 405 that would
# confirm a POST route lives here).
@hooks_bp.route("/github", methods=["GET", "POST"])
def github_webhook():
    secret = current_app.config.get("GITHUB_WEBHOOK_SECRET", "")
    header = request.headers.get("X-Hub-Signature-256", "")
    if request.method != "POST" or not signature_ok(secret, request.get_data(), header):
        return "", 404
    if request.headers.get("X-GitHub-Event") == "ping":
        return "", 204
    execute(
        "DELETE FROM github_cache WHERE cache_key LIKE %s OR cache_key LIKE %s OR cache_key LIKE %s",
        CACHE_PREFIXES,
    )
    return "", 204
