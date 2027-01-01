"""Deployments (Settings → Deployments, /gc-admin/deploy, by request Jan 2027).

One row in deploy_apps per app Glad ships: where its code lives, where it
runs, and the ordered steps to deploy it. It doubles as the checklist for new
apps and as source material for tutorials (export_markdown).

**No secret values, ever.** This repo is public and the DB is not a vault:
an app only records *where* each secret lives ("Bitwarden: glad.codes .env",
"cPanel → Setup Python App"). find_secret refuses anything that looks like a
real key, token or password, and its message never repeats the value. Never
log what's saved here.
"""
import json
import re

from database.db import execute, query, query_one, utc_now

TEXT_FIELDS = {
    # field: max length
    "name": 120,
    "local_folder": 500,
    "site_url": 500,
    "github_url": 500,
    "host": 200,
    "ssh_command": 500,
    "server_folder": 500,
    "env_names": 5000,
    "secret_places": 5000,
    "notes": 50000,
}
URL_FIELDS = ("site_url", "github_url")
MAX_STEPS = 40
MAX_STEP_TITLE = 200
MAX_STEP_COMMAND = 4000

FIELD_LABELS = {
    "name": "App name",
    "local_folder": "Folder on my PC",
    "site_url": "Website URL",
    "github_url": "GitHub URL",
    "host": "Hosted on",
    "ssh_command": "SSH command",
    "server_folder": "Folder on the server",
    "env_names": "Settings it needs",
    "secret_places": "Where the secrets live",
    "notes": "Notes",
    "steps": "Deploy steps",
}

# Placeholders a step's command can use; filled from the app's own details.
PLACEHOLDERS = {
    "{ssh}": "ssh_command",
    "{folder}": "local_folder",
    "{server_folder}": "server_folder",
    "{site}": "site_url",
    "{github}": "github_url",
}

# A new app starts from these (the same flow glad.codes uses).
DEFAULT_STEPS = [
    {"title": "Make the change on a new branch", "command": "cd {folder}\ngit checkout main\ngit pull\ngit checkout -b my-change"},
    {"title": "Run it on your PC and check it works", "command": ""},
    {"title": "Commit and push the branch", "command": "git add -A\ngit commit -m \"Describe the change\"\ngit push -u origin my-change"},
    {"title": "Open a pull request on GitHub and merge it", "command": "{github}"},
    {"title": "Pull the merged code on your PC", "command": "git checkout main\ngit pull"},
    {"title": "SSH into the server", "command": "{ssh}"},
    {"title": "Deploy on the server", "command": "cd {server_folder}\ngit pull --ff-only\ntouch tmp/restart.txt"},
    {"title": "Open the live site and check the change", "command": "{site}"},
]

# What a real secret looks like. Each pattern is (name shown to Glad, regex).
SECRET_PATTERNS = [
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("an Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}")),
    ("an API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
    ("a GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("an AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a password inside a link", re.compile(r"://[^/\s:@]+:[^/\s@]+@")),
    # NAME_PASSWORD=value, SECRET_KEY = value, export API_TOKEN=value ...
    ("a secret setting with its value",
     re.compile(r"(?im)^\s*(?:export\s+|\$env:)?[A-Z][A-Z0-9_]*(?:PASSWORD|PASSWD|PWD|SECRET|TOKEN|API_KEY|PRIVATE_KEY)[A-Z0-9_]*"
                r"\s*=\s*['\"]?[^\s'\"<>]{4,}")),
]
# A long random-looking string (letters + digits, upper and lower case) is
# probably a token. Paths and URLs are left alone, and so are hex strings
# like commit hashes.
LONG_TOKEN_RE = re.compile(r"(?<![\w/.\-])[A-Za-z0-9_+\-=]{32,}(?![\w/.])")


class DeployError(ValueError):
    """Bad input; the message is safe to show (it never repeats a secret)."""


def _looks_random(token: str) -> bool:
    if re.fullmatch(r"[0-9a-fA-F]+", token):
        return False
    return bool(re.search(r"[a-z]", token) and re.search(r"[A-Z]", token) and re.search(r"[0-9]", token))


def find_secret(text: str):
    """The kind of secret `text` seems to hold ("a private key"), or None."""
    if not text:
        return None
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return name
    for token in LONG_TOKEN_RE.findall(text):
        if _looks_random(token):
            return "a long random string (a key or token)"
    return None


def clean_steps(steps):
    """Keep steps that have a title or a command, in order."""
    out = []
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        title = str(step.get("title") or "").strip()[:MAX_STEP_TITLE]
        command = str(step.get("command") or "").replace("\r\n", "\n").strip()[:MAX_STEP_COMMAND]
        if title or command:
            out.append({"title": title or "Step", "command": command})
    if len(out) > MAX_STEPS:
        raise DeployError(f"That's more than {MAX_STEPS} steps.")
    return out


def clean_app(form: dict, steps) -> dict:
    """Validate one app's form. Raises DeployError with a message to show."""
    data = {}
    for field, limit in TEXT_FIELDS.items():
        value = str(form.get(field) or "").replace("\r\n", "\n").strip()
        if len(value) > limit:
            raise DeployError(f"{FIELD_LABELS[field]} is too long.")
        data[field] = value
    if not data["name"]:
        raise DeployError("Give the app a name.")
    for field in URL_FIELDS:
        if data[field] and not re.match(r"^https?://", data[field], re.I):
            raise DeployError(f"{FIELD_LABELS[field]} should start with https://")
    data["steps"] = clean_steps(steps)

    for field, value in data.items():
        texts = [value] if isinstance(value, str) else [s["title"] + "\n" + s["command"] for s in value]
        for text in texts:
            kind = find_secret(text)
            if kind:
                raise DeployError(
                    f"{FIELD_LABELS[field]} looks like it has {kind} in it, so nothing was saved. "
                    "Keep the real value in your password manager and write down only where it lives, "
                    "like \"Bitwarden: glad.codes .env\".")
    return data


def _row(row):
    if not row:
        return None
    row = dict(row)
    try:
        row["steps"] = clean_steps(json.loads(row.get("steps") or "[]"))
    except (ValueError, DeployError):
        row["steps"] = []
    return row


def list_apps():
    rows = query("SELECT * FROM deploy_apps ORDER BY sort_order, name")
    return [_row(r) for r in rows]


def get_app(app_id: int):
    return _row(query_one("SELECT * FROM deploy_apps WHERE id = %s", (app_id,)))


def create_app(data: dict) -> int:
    now = utc_now()
    top = query_one("SELECT COALESCE(MAX(sort_order), 0) AS n FROM deploy_apps")
    fields = list(TEXT_FIELDS)
    values = [data[f] for f in fields] + [json.dumps(data["steps"]), (top["n"] if top else 0) + 1, now, now]
    cols = ", ".join(fields + ["steps", "sort_order", "created_at", "updated_at"])
    marks = ", ".join(["%s"] * len(values))
    return execute(f"INSERT INTO deploy_apps ({cols}) VALUES ({marks})", tuple(values))


def update_app(app_id: int, data: dict) -> None:
    fields = list(TEXT_FIELDS)
    sets = ", ".join(f"{f} = %s" for f in fields + ["steps", "updated_at"])
    values = [data[f] for f in fields] + [json.dumps(data["steps"]), utc_now(), app_id]
    execute(f"UPDATE deploy_apps SET {sets} WHERE id = %s", tuple(values))


def delete_app(app_id: int) -> None:
    execute("DELETE FROM deploy_apps WHERE id = %s", (app_id,))


def fill(command: str, app: dict) -> str:
    """Swap {ssh}, {folder}, {site}... for the app's own details. A detail
    that's still empty keeps its placeholder, so it's obvious what's missing."""
    for mark, field in PLACEHOLDERS.items():
        if app.get(field):
            command = command.replace(mark, app[field])
    return command


def lines(text: str):
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def export_markdown(app: dict) -> str:
    """The app as a Markdown guide (for tutorials, or a new app's README)."""
    out = [f"# Deploying {app['name']}", ""]
    details = [(FIELD_LABELS[f], app.get(f)) for f in
               ("site_url", "github_url", "host", "local_folder", "server_folder")]
    for label, value in details:
        if value:
            out.append(f"- **{label}:** {value}")
    if app.get("ssh_command"):
        out += ["", "**SSH:**", "", "```", app["ssh_command"], "```"]
    if lines(app.get("env_names")):
        out += ["", "## Settings it needs", "", "Names only. The values live outside the code.", ""]
        out += [f"- `{name}`" for name in lines(app["env_names"])]
    if lines(app.get("secret_places")):
        out += ["", "## Where the secrets live", ""]
        out += [f"- {place}" for place in lines(app["secret_places"])]
    if app.get("steps"):
        out += ["", "## Deploy steps", ""]
        for n, step in enumerate(app["steps"], 1):
            out.append(f"{n}. {step['title']}")
            command = fill(step["command"], app)
            if command:
                out += ["", "   ```", *("   " + c for c in command.splitlines()), "   ```", ""]
    if app.get("notes"):
        out += ["", "## Notes", "", app["notes"]]
    return "\n".join(out).rstrip() + "\n"
