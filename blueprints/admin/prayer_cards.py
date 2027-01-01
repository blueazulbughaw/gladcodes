"""Prayer Cards pages (Faith → Prayer Cards, by request Jan 2027). Paul
Miller's A Praying Life cards, kept very simple (by request): a card is
just the prayer, no titles. Glad never types a verse: the morning devotion
picks one per card per day (connector save_card_verses), shown on today's. Tabs are Monday to
Sunday, opening on today; each day shows the every-day cards and that day's.
Pray mode shows one card at a time. Data access is services/prayer_cards.py.

Every action is a plain form POST (works with no JS; routes.csrf_protect
checks the token). Private like all of /gc-admin; never log card text.
"""
from flask import abort, redirect, render_template, request, url_for

from services import prayer_cards as cards

from . import admin_bp
from .checkin import local_today


def _weekday(value, today):
    return value if value in cards.WEEKDAYS else cards.weekday_key(today)


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _day_url(day, today):
    if day == "retired":
        return url_for("admin.prayer_cards_index", shelf="retired")
    if day not in cards.WEEKDAYS or day == cards.weekday_key(today):
        return url_for("admin.prayer_cards_index")
    return url_for("admin.prayer_cards_index", day=day)


@admin_bp.route("/prayer-cards")
def prayer_cards_index():
    today = local_today()
    today_key = cards.weekday_key(today)
    retired = request.args.get("shelf") == "retired"
    day = _weekday(request.args.get("day"), today)
    active = cards.active_cards(today)
    shown = cards.retired_cards() if retired else cards.cards_for_weekday(day, active)
    if not retired and day == today_key:
        cards.attach_verses(shown, today)
    return render_template(
        "prayer_cards.html",
        retired=retired, day=day, shown=shown, today=today, today_key=today_key, themes=cards.themes(),
        done=sum(1 for c in shown if c.get("prayed_today")) if not retired else 0,
        names=cards.GROUP_NAMES, short=cards.SHORT_NAMES, weekdays=cards.WEEKDAYS,
    )


@admin_bp.route("/prayer-cards/action", methods=["POST"])
def prayer_cards_action():
    today = local_today()
    back = request.form.get("back") or ""
    action = request.form.get("action")
    card_id = _int(request.form.get("card_id"))
    if card_id is None or not cards.get_card(card_id):
        abort(404)
    if action == "amen":
        cards.mark_prayed(card_id, today)
    elif action == "unamen":
        cards.unmark_prayed(card_id, today)
    elif action == "restore":
        cards.restore_card(card_id)
    elif action == "delete":
        cards.delete_card(card_id)
    else:
        abort(400)
    anchor = f"#card-{card_id}" if action in ("amen", "unamen") else ""
    return redirect(_day_url(back, today) + anchor)


def _form_page(card, error=None, status=200):
    return render_template("prayer_cards_form.html", card=card, error=error, weekdays=cards.WEEKDAYS,
                           names=cards.GROUP_NAMES,
                           limits={"ask": cards.ASK_MAX, "note": cards.NOTE_MAX}), status


def _form_data(today):
    """Only what the simple form sends: the prayer and the day
    (the "Pray this every day" tick wins over the weekday)."""
    day = request.form.get("day")
    day = day if day in cards.WEEKDAYS else cards.weekday_key(today)
    data = {"ask": request.form.get("ask", "")}
    data["title"] = ""  # no titles (by request); an older card's title was folded into the prayer box
    data["day"] = cards.DAILY if request.form.get("every_day") else day
    return data


@admin_bp.route("/prayer-cards/new", methods=["GET", "POST"])
def prayer_cards_new():
    today = local_today()
    if request.method == "GET":
        return _form_page({"day_key": _weekday(request.args.get("day"), today)})
    data = _form_data(today)
    try:
        cards.create_card(data, today)
    except cards.CardError as e:
        return _form_page(dict(data, day_key=data["day"]), error=str(e), status=400)
    back = request.form.get("day")
    return redirect(_day_url(back, today))


@admin_bp.route("/prayer-cards/<int:card_id>/edit", methods=["GET", "POST"])
def prayer_cards_edit(card_id):
    today = local_today()
    card = cards.get_card(card_id)
    if not card:
        abort(404)
    if request.method == "GET":
        return _form_page(dict(card, ask=cards.merged_prayer(card)))
    if request.form.get("action") == "retire":
        try:
            cards.retire_card(card_id, request.form.get("retired_note"))
        except cards.CardError as e:
            return _form_page(card, error=str(e), status=400)
        return redirect(_day_url("retired", today))
    data = _form_data(today)
    try:
        # partial: fields the simple form no longer shows (kind, desire) stay as they are
        cards.update_card(card_id, data, partial=True)
    except cards.CardError as e:
        return _form_page(dict(card, **data, day_key=data["day"]), error=str(e), status=400)
    return redirect(_day_url(request.form.get("day"), today) + f"#card-{card_id}")


@admin_bp.route("/prayer-cards/pray", methods=["GET", "POST"])
def prayer_cards_pray():
    """Pray mode: one card on screen at a time (how Miller prays: "only one
    card in front of me"). ?day=mon..sun (default today) = the every-day
    cards then that day's; ?i= the card's place in that stack."""
    today = local_today()
    day = _weekday(request.values.get("day"), today)
    stack = cards.cards_for_weekday(day, cards.active_cards(today))
    if day == cards.weekday_key(today):
        cards.attach_verses(stack, today)
    i = max(0, _int(request.values.get("i")) or 0)
    if request.method == "POST":
        card_id = _int(request.form.get("card_id"))
        if card_id is not None and any(c["id"] == card_id for c in stack):
            cards.mark_prayed(card_id, today)
        return redirect(url_for("admin.prayer_cards_pray", day=day, i=i + 1))
    card = stack[i] if i < len(stack) else None
    title = "Today" if day == cards.weekday_key(today) else cards.GROUP_NAMES[day]
    return render_template("prayer_cards_pray.html", card=card, i=i, total=len(stack), day=day, title=title,
                           theme=cards.themes().get(day, ""), done=sum(1 for c in stack if c["prayed_today"]))
