"""Makes the admin installable as an app ("Today") with check-in reminders.

The manifest and service worker are served from /gc-admin/ rather than
/static/ on purpose: a public static file naming /gc-admin/today would
disclose the admin URL. Both are exempt from the auth gate (see
routes.PUBLIC_ENDPOINTS, along with the reminder tick) so installs and the browser's background service
worker updates keep working after the 30-minute JWT expires; neither
contains anything beyond the app's name and start URL.
"""
from flask import Response, current_app, jsonify, render_template, request, url_for

from database.db import query_one
from services import declarations, faithfulness, planner, trivia
from services import reminders, tracking

from services import push
from services.push import delete_subscription, enabled, save_subscription, send_to_all

from . import admin_bp
from .checkin import hour_label, local_now, save_timezone
from .mfa import device_label

SERVICE_WORKER_JS = """
// Check-in reminders (sent by services/push.py). No offline caching:
// every admin page needs a live, authenticated response.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("push", (e) => {
  let data = {};
  try { data = e.data ? e.data.json() : {}; } catch (_) {}
  e.waitUntil(self.registration.showNotification(data.title || "Today", {
    body: data.body || "",
    icon: "%(icon)s",
    badge: "%(badge)s",  // status-bar icon: white <G/C>, Android uses only its shape
    tag: data.tag || "checkin",
    renotify: true,
    data: { url: data.url || "%(start)s" },
  }));
});

// Tapping it opens the page the notification is about (prayers, water,
// devotion...) in the open app window, or a new one. navigate() only works
// on a window this worker controls and can reject, so the page is also told
// to go there itself (_shell.html listens), and a new window is the last resort.
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL((e.notification.data && e.notification.data.url) || "%(start)s", self.location.origin).href;
  e.waitUntil((async () => {
    // Outside the app (e.g. a new Claude chat): always a new window, never the admin one.
    if (!url.startsWith(self.registration.scope)) return clients.openWindow(url);
    const open = await clients.matchAll({ type: "window", includeUncontrolled: true });
    const win = open.find((c) => c.url.startsWith(self.registration.scope));
    if (!win) return clients.openWindow(url);
    try { await win.focus(); } catch (_) {}
    if (win.url === url) return;
    try { if (win.navigate && await win.navigate(url)) return; } catch (_) {}
    win.postMessage({ type: "open-url", url });
  })());
});
"""


@admin_bp.route("/manifest.webmanifest")
def manifest():
    icon = lambda name: url_for("static", filename=f"icons/{name}")  # noqa: E731
    data = {
        # id stays /gc-admin/today: changing it would make installed copies a different app.
        "id": url_for("admin.today"),
        "name": "GladCodes Today",
        "short_name": "Today",
        "description": "Daily check-in: mood, reading, gratitude, and the one thing to ship.",
        "start_url": url_for("admin.personal_dashboard"),
        "scope": url_for("admin.index"),
        "display": "standalone",
        "background_color": "#FBF3E2",
        "theme_color": "#85CED1",
        "icons": [
            {"src": icon("app-192.png"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": icon("app-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": icon("app-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    response = jsonify(data)
    response.mimetype = "application/manifest+json"
    return response


@admin_bp.route("/sw.js")
def service_worker():
    js = SERVICE_WORKER_JS % {
        "icon": url_for("static", filename="icons/app-192.png"),
        "badge": url_for("static", filename="icons/badge-96.png"),
        "start": url_for("admin.personal_dashboard"),
    }
    response = Response(js, mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    return response


def _valid_subscription(endpoint, p256dh, auth):
    return (
        endpoint.startswith("https://") and len(endpoint) <= 500
        and 0 < len(p256dh) <= 255 and 0 < len(auth) <= 255
    )


@admin_bp.route("/push/subscribe", methods=["POST"])
def push_subscribe():
    endpoint = request.form.get("endpoint", "")
    p256dh = request.form.get("p256dh", "")
    auth = request.form.get("auth", "")
    if not _valid_subscription(endpoint, p256dh, auth):
        return jsonify({"ok": False}), 400
    save_subscription(endpoint, p256dh, auth, request.user_agent.string or "")
    save_timezone(request.form.get("tz"))
    return jsonify({"ok": True})


@admin_bp.route("/push/unsubscribe", methods=["POST"])
def push_unsubscribe():
    endpoint = request.form.get("endpoint", "")
    if endpoint:
        delete_subscription(endpoint[:500])
    return jsonify({"ok": True})


@admin_bp.route("/push/test", methods=["POST"])
def push_test():
    if not enabled():
        return jsonify({"ok": False, "sent": 0}), 503
    sent = send_to_all("It works ✨", "This is where your check-in reminders will show up.", url_for("admin.notifications"), tag="test")
    return jsonify({"ok": sent > 0, "sent": sent})


@admin_bp.route("/notifications", methods=["GET", "POST"])
def notifications():
    """Settings → Notifications: turn reminders on for this device, send a
    test, and see what each subscribed device said (by request, like
    Secret Santa's Send Me a Test)."""
    message = error = results = None
    if request.method == "POST" and request.form.get("action") == "save_schedule":
        reminders.save_settings({
            "reminders": {key: {"on": request.form.get(f"on_{key}") == "1",
                                "times": request.form.getlist(f"times_{key}"),
                                **({"open": request.form.get(f"open_{key}")} if key in reminders.OPEN_OPTIONS else {})}
                          for key in reminders.BY_KEY},
            "quiet": {"from": request.form.get("quiet_from"), "until": request.form.get("quiet_until")},
        })
        message = "Saved."
    if request.method == "POST" and request.form.get("action") == "test_push":
        if not enabled():
            error = "Notifications aren't set up on the server yet."
        else:
            results = [dict(r, label=device_label(r["user_agent"])) for r in push.deliver(
                "It works ✨", "Notifications are working on this device.",
                url_for("admin.notifications"), tag="test")]
            sent = sum(1 for r in results if r["result"] == "sent")
            if not results:
                error = "No device has notifications on. Tap Turn on notifications first."
            elif sent:
                message = f"Test sent to {sent} device{'s' if sent != 1 else ''}. It should pop up in a few seconds."
            else:
                error = "The test didn't reach any device. Each one's answer is below."
    devices = [dict(d, label=device_label(d["user_agent"])) for d in push.list_devices()] if enabled() else []
    return render_template(
        "notifications.html", message=message, error=error, push_on=enabled(), push_results=results,
        push_devices=devices, vapid_public_key=current_app.config.get("VAPID_PUBLIC_KEY") or None,
        schedule=reminders.load_settings(), reminder_list=reminders.REMINDERS,
        morning_hour=hour_label(current_app.config["CHECKIN_MORNING_HOUR"]),
        evening_hour=hour_label(current_app.config["CHECKIN_EVENING_HOUR"]),
    )


@admin_bp.route("/reminders/tick")
def reminders_tick():
    """Pinged every 15 minutes by the cron job .cpanel.yml installs. Exempt
    from auth (cron has no session) — safe because it can only send what's
    already due, once per day each (reminders.claim), and always answers an
    empty 204 so it reveals nothing. Rules: services/reminders.py."""
    if enabled():
        now = local_now()
        today = now.date()
        settings = reminders.load_settings()
        entry = query_one("SELECT * FROM daily_checkins WHERE checkin_date = %s", (today,))

        # Ready ones Duet saved while quiet hours held them back.
        ready = {"devotion_ready": bool(entry and (entry.get("devotion_markdown") or "").strip()),
                 "trivia_ready": bool(trivia.get_trivia(today))}
        for key, saved in ready.items():
            if saved and reminders.ready_now(key, today, now, settings) and reminders.claim(today, key):
                send_to_all(*reminders.message(key), url_for(reminders.BY_KEY[key][5]), tag=key)

        medicine_left = 0
        if settings["reminders"]["medicine"]["on"]:
            meds = [dict(m, doses=tracking.dose_count(m)) for m in tracking.active_medications()]
            medicine_left = reminders.medicines_left(meds, tracking.doses_taken(today, today), today,
                                                     tracking.medication_due)
        praise_count = faithfulness.praise_count(today) if settings["reminders"]["praise_report"]["on"] else 0
        declared = (not settings["reminders"]["declarations"]["on"] or not declarations.all_rows()
                    or planner.is_ticked(declarations.tick_id(today), today.year))
        for key, hhmm, _, _ in reminders.due_timed(now, settings, entry, medicine_left, praise_count, declared):
            if reminders.claim(today, f"{key}@{hhmm}"):
                send_to_all(*reminders.message(key, entry, medicine_left),
                            reminders.tap_url(key, settings, url_for(reminders.BY_KEY[key][5])), tag=key)
    return "", 204
