"""Google Drive, for saving tailored resumes into Glad's Applications folder.

OAuth 2.0 web flow with her own Google Cloud client (GOOGLE_CLIENT_ID /
GOOGLE_CLIENT_SECRET in .env). The refresh token Google hands back is created
by the app, not typed by a person, so like the VAPID keys it lives in
checkin_app_state (never site_settings, which is public). Plain REST over
requests: no Google client library, nothing to install on the 3.9 server.

Every function raises DriveError with a plain sentence on failure; tokens and
file contents are never logged."""
import json
import re
from urllib.parse import urlencode

import requests
from flask import current_app

from database.db import execute, query_one

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)"
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,webViewLink"
# Full Drive access: writing into a folder Glad made herself needs it
# (drive.file only reaches files and folders the app created).
SCOPE = "https://www.googleapis.com/auth/drive"
TIMEOUT = 30
_FOLDER_ID = re.compile(r"/folders/([A-Za-z0-9_-]{10,})")


class DriveError(RuntimeError):
    pass


def configured():
    cfg = current_app.config
    return bool(cfg.get("GOOGLE_CLIENT_ID") and cfg.get("GOOGLE_CLIENT_SECRET"))


def status():
    """{"connected": bool, "email": str|None}"""
    try:
        row = query_one("SELECT google_refresh_token, google_email FROM checkin_app_state WHERE id = 1")
    except Exception:  # column not created yet (first start), DB down in tests
        row = None
    return {"connected": bool(row and row.get("google_refresh_token")), "email": (row or {}).get("google_email")}


def folder_id(url):
    """The folder id in a Drive folder link, else None."""
    match = _FOLDER_ID.search(url or "")
    return match.group(1) if match else None


def auth_url(redirect_uri, state):
    cfg = current_app.config
    return AUTH_URL + "?" + urlencode({
        "client_id": cfg["GOOGLE_CLIENT_ID"], "redirect_uri": redirect_uri, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": state,
        "include_granted_scopes": "true",
    })


def _token_request(data):
    cfg = current_app.config
    data = {**data, "client_id": cfg["GOOGLE_CLIENT_ID"], "client_secret": cfg["GOOGLE_CLIENT_SECRET"]}
    try:
        resp = requests.post(TOKEN_URL, data=data, timeout=TIMEOUT)
    except requests.RequestException:
        raise DriveError("Couldn't reach Google. Try again in a minute.")
    if resp.status_code != 200:
        if "invalid_grant" in resp.text:
            raise DriveError("Google sign-in expired. Connect Google Drive again on the Connectors page.")
        raise DriveError("Google turned the sign-in down. Connect Google Drive again on the Connectors page.")
    return resp.json()


def finish_connect(code, redirect_uri):
    """Swap the code from Google's redirect for tokens and keep the refresh token."""
    tokens = _token_request({"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri})
    refresh = tokens.get("refresh_token")
    if not refresh:
        raise DriveError("Google didn't send a long-lived key. Remove glad.codes from your Google account's "
                         "third-party access, then connect again.")
    email = None
    try:
        about = requests.get(USERINFO_URL, headers={"Authorization": "Bearer " + tokens["access_token"]}, timeout=TIMEOUT)
        if about.status_code == 200:
            email = about.json().get("user", {}).get("emailAddress")
    except requests.RequestException:
        pass  # the email is only shown on the page
    execute("UPDATE checkin_app_state SET google_refresh_token = %s, google_email = %s WHERE id = 1", (refresh, email))


def disconnect():
    row = query_one("SELECT google_refresh_token FROM checkin_app_state WHERE id = 1")
    token = (row or {}).get("google_refresh_token")
    execute("UPDATE checkin_app_state SET google_refresh_token = NULL, google_email = NULL WHERE id = 1")
    if token:
        try:
            requests.post(REVOKE_URL, data={"token": token}, timeout=TIMEOUT)
        except requests.RequestException:
            pass  # forgotten here either way


def _access_token():
    row = query_one("SELECT google_refresh_token FROM checkin_app_state WHERE id = 1")
    refresh = (row or {}).get("google_refresh_token")
    if not refresh:
        raise DriveError("Google Drive isn't connected. Connect it on the Connectors page.")
    return _token_request({"refresh_token": refresh, "grant_type": "refresh_token"})["access_token"]


def upload_docx(name, data, parent_id):
    """Save a new .docx in the folder; returns its Drive link."""
    meta = {"name": name, "parents": [parent_id]}
    boundary = "gc-tailor-boundary"
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
            f"--{boundary}\r\nContent-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n"
            ).encode("utf-8") + data + f"\r\n--{boundary}--".encode("utf-8")
    headers = {"Authorization": "Bearer " + _access_token(),
               "Content-Type": f"multipart/related; boundary={boundary}"}
    try:
        resp = requests.post(UPLOAD_URL, data=body, headers=headers, timeout=60)
    except requests.RequestException:
        raise DriveError("Couldn't reach Google Drive. Try again in a minute.")
    if resp.status_code == 404:
        raise DriveError("Google Drive can't find your Applications folder. Check the folder link.")
    if resp.status_code != 200:
        raise DriveError("Google Drive didn't accept the file. Try again, or connect Google Drive again.")
    return resp.json()["webViewLink"]
