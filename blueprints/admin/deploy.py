"""Deployments (Settings → Deployments, by request Jan 2027). One card per
app: where its code lives, where it runs, and its deploy steps as a checklist.
Data access is services/deploy.py; secret values are refused there."""
import re

from flask import Response, abort, redirect, render_template, request, url_for

from services import deploy
from services.content import render_markdown

from . import admin_bp


def _form_steps():
    """Steps from the form's step_title_N / step_command_N rows, in order."""
    numbers = sorted({int(k.rsplit("_", 1)[1]) for k in request.form
                      if k.startswith(("step_title_", "step_command_")) and k.rsplit("_", 1)[1].isdigit()})
    return [{"title": request.form.get(f"step_title_{n}", ""),
             "command": request.form.get(f"step_command_{n}", "")} for n in numbers]


def _get_or_404(app_id):
    app = deploy.get_app(app_id)
    if not app:
        abort(404)
    return app


@admin_bp.route("/deploy")
def deploy_index():
    return render_template("deploy_list.html", apps=deploy.list_apps())


def _form_page(app, error=None, status=200):
    return render_template("deploy_form.html", app=app, error=error,
                           placeholders=deploy.PLACEHOLDERS), status


@admin_bp.route("/deploy/new", methods=["GET", "POST"])
def deploy_new():
    if request.method == "GET":
        return _form_page({"steps": deploy.DEFAULT_STEPS})
    steps = _form_steps()
    try:
        data = deploy.clean_app(request.form, steps)
    except deploy.DeployError as e:
        # Show the form again without the rejected text, so a pasted key is
        # never echoed back into the page.
        return _form_page(_safe_echo(request.form, steps), error=str(e), status=400)
    app_id = deploy.create_app(data)
    return redirect(url_for("admin.deploy_view", app_id=app_id))


@admin_bp.route("/deploy/<int:app_id>")
def deploy_view(app_id):
    app = _get_or_404(app_id)
    steps = [dict(step, filled=deploy.fill(step["command"], app)) for step in app["steps"]]
    return render_template("deploy_view.html", app=app, steps=steps,
                           env_names=deploy.lines(app.get("env_names")),
                           secret_places=deploy.lines(app.get("secret_places")),
                           notes_html=render_markdown(app["notes"]) if app.get("notes") else "")


@admin_bp.route("/deploy/<int:app_id>/edit", methods=["GET", "POST"])
def deploy_edit(app_id):
    app = _get_or_404(app_id)
    if request.method == "GET":
        return _form_page(app)
    steps = _form_steps()
    try:
        data = deploy.clean_app(request.form, steps)
    except deploy.DeployError as e:
        echo = _safe_echo(request.form, steps)
        echo["id"] = app_id
        return _form_page(echo, error=str(e), status=400)
    deploy.update_app(app_id, data)
    return redirect(url_for("admin.deploy_view", app_id=app_id))


@admin_bp.route("/deploy/<int:app_id>/delete", methods=["POST"])
def deploy_delete(app_id):
    _get_or_404(app_id)
    deploy.delete_app(app_id)
    return redirect(url_for("admin.deploy_index"))


@admin_bp.route("/deploy/<int:app_id>/guide.md")
def deploy_export(app_id):
    app = _get_or_404(app_id)
    name = re.sub(r"[^a-z0-9]+", "-", app["name"].lower()).strip("-") or "app"
    response = Response(deploy.export_markdown(app), mimetype="text/markdown")
    response.headers["Content-Disposition"] = f'attachment; filename="deploy-{name}.md"'
    response.headers["Cache-Control"] = "no-store"
    return response


def _safe_echo(form, steps):
    """The submitted form, minus any field or step that looks like a secret."""
    echo = {}
    for field in deploy.TEXT_FIELDS:
        value = form.get(field, "")
        echo[field] = "" if deploy.find_secret(value) else value
    echo["steps"] = []
    for step in steps:
        title = "" if deploy.find_secret(step["title"]) else step["title"]
        command = "" if deploy.find_secret(step["command"]) else step["command"]
        echo["steps"].append({"title": title, "command": command})
    return echo
