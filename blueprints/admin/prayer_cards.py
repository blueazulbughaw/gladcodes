"""Prayer Cards pages (Faith → Prayer Cards, by request Jan 2027). Paul
Miller's A Praying Life cards: every-day cards plus a few per weekday,
prayed one at a time in Pray mode. Data access is services/prayer_cards.py.

Every action is a plain form POST (works with no JS; routes.csrf_protect
checks the token). Private like all of /gc-admin; never log card text.
"""
from flask import abort, redirect, render_template, request, url_for

from services import faithfulness as faith
from services import prayer_cards as cards

from . import admin_bp
from .checkin import local_today

TABS = ("today",) + cards.GROUPS + ("retired",)


def _tab(value):
    return value if value in TABS else "today"


def _desires(today):
    """Desires a card can belong to (His Promises), praying ones first.
    Never breaks the page if that part of the DB isn't there."""
    try:
        return faith.compact_list(today, include_answered=True)
    except Exception:  # noqa: BLE001 - a missing desire list only hides the picker
        return []


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _index_url(tab):
    return url_for("admin.prayer_cards_index") if tab == "today" else url_for("admin.prayer_cards_index", tab=tab)


@admin_bp.route("/prayer-cards")
def prayer_cards_index():
    today = local_today()
    tab = _tab(request.args.get("tab"))
    active = cards.active_cards(today)
    groups = cards.by_group(active)
    today_key = cards.weekday_key(today)
    if tab == "today":
        shown = cards.cards_for_day(today, active)
    elif tab == "retired":
        shown = cards.retired_cards()
    else:
        shown = groups[tab]
    desires = {d["id"]: d["title"] for d in _desires(today)}
    today_stack = cards.cards_for_day(today, active)
    return render_template(
        "prayer_cards.html",
        tab=tab, shown=shown, groups=groups, today=today, today_key=today_key,
        themes=cards.themes(), desires=desires,
        today_total=len(today_stack), today_done=sum(1 for c in today_stack if c["prayed_today"]),
        over_limit=tab in cards.GROUPS and len(shown) > cards.soft_limit(tab),
        limit=cards.soft_limit(tab) if tab in cards.GROUPS else None,
        names=cards.GROUP_NAMES, short=cards.SHORT_NAMES, weekdays=cards.WEEKDAYS,
        kind_names=cards.KIND_NAMES,
    )


@admin_bp.route("/prayer-cards/action", methods=["POST"])
def prayer_cards_action():
    today = local_today()
    tab = _tab(request.form.get("tab"))
    action = request.form.get("action")
    card_id = _int(request.form.get("card_id"))
    if action == "theme":
        try:
            cards.set_theme(request.form.get("day"), request.form.get("theme"))
        except cards.CardError:
            pass
        return redirect(_index_url(tab))
    if card_id is None or not cards.get_card(card_id):
        abort(404)
    if action == "amen":
        cards.mark_prayed(card_id, today)
    elif action == "unamen":
        cards.unmark_prayed(card_id, today)
    elif action in ("up", "down"):
        cards.move_card(card_id, action)
    elif action == "restore":
        cards.restore_card(card_id)
    elif action == "delete":
        cards.delete_card(card_id)
    else:
        abort(400)
    return redirect(_index_url(tab) + (f"#card-{card_id}" if action in ("amen", "unamen", "up", "down") else ""))


def _form_page(card, error=None, status=200):
    today = local_today()
    return render_template("prayer_cards_form.html", card=card, error=error, desires=_desires(today),
                           groups=cards.GROUPS, names=cards.GROUP_NAMES, themes=cards.themes(),
                           kinds=cards.KINDS, kind_names=cards.KIND_NAMES, kind_emoji=cards.KIND_EMOJI,
                           limits={"title": cards.TITLE_MAX, "ask": cards.ASK_MAX, "verse_ref": cards.VERSE_REF_MAX,
                                   "verse_text": cards.VERSE_TEXT_MAX, "note": cards.NOTE_MAX}), status


def _form_data():
    return {key: request.form.get(key, "") for key in ("title", "ask", "verse_ref", "verse_text", "kind",
                                                          "day", "desire_id")}


@admin_bp.route("/prayer-cards/new", methods=["GET", "POST"])
def prayer_cards_new():
    if request.method == "GET":
        day = request.args.get("day")
        return _form_page({"day_key": day if day in cards.GROUPS else cards.DAILY, "kind": "person"})
    data = _form_data()
    try:
        cards.create_card(data, local_today())
    except cards.CardError as e:
        return _form_page(dict(data, day_key=data["day"]), error=str(e), status=400)
    return redirect(_index_url(data["day"] if data["day"] in cards.GROUPS else "today"))


@admin_bp.route("/prayer-cards/<int:card_id>/edit", methods=["GET", "POST"])
def prayer_cards_edit(card_id):
    card = cards.get_card(card_id)
    if not card:
        abort(404)
    if request.method == "GET":
        return _form_page(card)
    if request.form.get("action") == "retire":
        try:
            cards.retire_card(card_id, request.form.get("retired_note"))
        except cards.CardError as e:
            return _form_page(card, error=str(e), status=400)
        return redirect(_index_url("retired"))
    data = _form_data()
    try:
        cards.update_card(card_id, data)
    except cards.CardError as e:
        return _form_page(dict(card, **data, day_key=data["day"]), error=str(e), status=400)
    return redirect(_index_url(data["day"]) + f"#card-{card_id}")


@admin_bp.route("/prayer-cards/pray", methods=["GET", "POST"])
def prayer_cards_pray():
    """Pray mode: one card on screen at a time (a focus help Glad asked
    for, and how Miller prays: "only one card in front of me"). ?day=today
    (default) or a group; ?i= the card's place in that stack."""
    today = local_today()
    which = request.values.get("day")
    which = which if which in cards.GROUPS else "today"
    active = cards.active_cards(today)
    stack = cards.cards_for_day(today, active) if which == "today" else cards.by_group(active)[which]
    i = max(0, _int(request.values.get("i")) or 0)
    if request.method == "POST":
        card_id = _int(request.form.get("card_id"))
        if card_id is not None and any(c["id"] == card_id for c in stack):
            cards.mark_prayed(card_id, today)
        return redirect(url_for("admin.prayer_cards_pray", day=which, i=i + 1))
    card = stack[i] if i < len(stack) else None
    key = cards.weekday_key(today)
    title = "Today" if which == "today" else cards.GROUP_NAMES[which]
    return render_template("prayer_cards_pray.html", card=card, i=i, total=len(stack), which=which, title=title,
                           theme=cards.themes().get(key if which == "today" else which, ""),
                           done=sum(1 for c in stack if c["prayed_today"]), kind_names=cards.KIND_NAMES)
