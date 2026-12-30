"""Contest workspace. Mutations delegate eligibility, locking and audit to contests."""

import io
import json
import sqlite3
import time
from datetime import datetime
from functools import wraps

from flask import (
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from markupsafe import escape

from shop_bot import contests
from shop_bot.bot.contest_ui import MSK
from shop_bot.data_manager.database import get_setting
from shop_bot.webhook_server.ticket_xlsx import build_tickets_xlsx

SOURCES = {
    "new": "Покупка",
    "extend": "Продление",
    "gift": "Подарок",
    "invite": "Приглашение",
}
CATALOG_SIZE = 10
PAGE_KEYS = (
    "section",
    "id",
    "tab",
    "new",
    "catalog_q",
    "catalog_status",
    "catalog_page",
    "tickets_q",
    "tickets_status",
    "tickets_page",
    "all_q",
    "all_status",
    "all_page",
    "history_q",
    "history_page",
)


def _context():
    # Retain only navigation state. Never accept a redirect URL from a form.
    return {key: request.args[key][:200] for key in PAGE_KEYS if request.args.get(key)}


def _url(**changes):
    return url_for("contests_page", **{**_context(), **changes})


def _time(timestamp, fmt="%d.%m.%Y %H:%M"):
    return datetime.fromtimestamp(timestamp, MSK).strftime(fmt) if timestamp else "—"


def _history_changes(event):
    """Present stored snapshots as a short before/after list, retaining free-text notes."""
    names = {
        "title": "Название",
        "description": "Условия",
        "help_text": "Подсказка",
        "prize_places": "Призы",
        "sources": "Источники",
        "hosts": "Пакеты",
        "plans": "Тарифы",
        "starts_at": "Начало",
        "ends_at": "Конец приёма",
        "draw_at": "Эфир",
        "gift_tickets": "Подарок",
        "invite_tickets": "Приглашение",
        "extend_tickets": "Продление",
        "rules": "Покупка",
        "legacy": "Только 30 дней",
        "enabled": "Включён",
    }

    def display(key, value):
        if value is None:
            return "—"
        if key.endswith("_at"):
            return _time(value) + " МСК"
        if key in {"enabled", "legacy"}:
            return "Да" if value else "Нет"
        if key == "rules":
            return (
                "; ".join(
                    f"{rule.get('host_name') or 'Общее'}"
                    f"{' · тариф ' + str(rule['plan_id']) if rule.get('plan_id') else ''}: "
                    f"{rule['tickets']}"
                    for rule in value
                )
                or "—"
            )
        if isinstance(value, list):
            return (
                ", ".join(
                    SOURCES.get(v, str(v)) if key == "sources" else str(v)
                    for v in value
                )
                or "—"
            )
        return str(value) or "—"

    if event["action"] not in {
        "Создание конкурса",
        "Изменение конкурса",
        "Правила начисления",
        "Исправлен прежний результат",
    }:
        return []
    try:
        diff = json.loads(event["details"])
        if event["action"] == "Исправлен прежний результат":
            previous = diff["было"]
            old = f"№{previous['label']} · {previous['prize']} · владелец {previous['user_id']}"
            return [
                ("Результат", old, diff["стало"]),
                ("Причина", "—", diff["причина"]),
            ]
        if isinstance(diff, list):
            before, after = diff
            diff = {
                k: (before.get(k), v) for k, v in after.items() if before.get(k) != v
            }
        return [
            (names[key], display(key, old), display(key, new))
            for key, (old, new) in diff.items()
            if key in names
        ]
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
        return []


def _catalog():
    now = int(time.time())
    query = request.args.get("catalog_q", "").strip().casefold()
    status = request.args.get("catalog_status", "")
    rows = [dict(row) for row in contests.admin_contest_rows()]
    for row in rows:
        row["phase"], row["phase_label"] = contests.contest_phase(row, now)
        if row["phase"] == "off" and row["ticket_count"]:
            row["phase"] = "paused"
    rank = {
        "open": 0,
        "waiting": 1,
        "due": 1,
        "scheduled": 2,
        "drawn": 4,
        "cancelled": 5,
        "archived": 6,
    }
    rows.sort(key=lambda row: (rank.get(row["phase"], 3), -row["id"]))
    phases = {row["phase"]: row["phase_label"] for row in rows}
    filtered = [
        row
        for row in rows
        if query in row["title"].casefold() and (not status or status == row["phase"])
    ]
    pages = max(1, (len(filtered) + CATALOG_SIZE - 1) // CATALOG_SIZE)
    page = min(pages, max(1, request.args.get("catalog_page", 1, type=int)))
    start = (page - 1) * CATALOG_SIZE
    return dict(
        rows=filtered[start : start + CATALOG_SIZE],
        total=len(filtered),
        page=page,
        pages=pages,
        phases=phases,
        size=len(rows),
    )


def _workspace():
    section = request.args.get("section", "contests")
    if section not in {"contests", "all", "rules", "history"}:
        abort(404)
    ctx = dict(
        section=section,
        selected=None,
        creating=False,
        tab=None,
        contests_enabled=contests.module_enabled(),
        contest_ui_hidden=contests.buttons_hidden(),
        limits=contests.TEXT_LIMITS,
        display_time=_time,
        sources=SOURCES,
        page_url=_url,
        navigation=_context(),
        ticket_statuses=contests.TICKET_STATUSES,
    )
    if section == "history":
        ctx["history"] = contests.history(
            page=request.args.get("history_page", 1, type=int),
            query=request.args.get("history_q", ""),
        )
        ctx["changes"] = _history_changes
    elif section == "rules":
        ctx["rules"] = contests.global_rules()
    elif section == "contests":
        catalog = ctx["catalog"] = _catalog()
        ctx["creating"] = bool(request.args.get("new"))
        if ctx["creating"]:
            ctx["entry"] = contests.DEFAULTS
        elif "id" in request.args or catalog["rows"]:
            cid = (
                request.args.get("id", type=int)
                if "id" in request.args
                else catalog["rows"][0]["id"]
            )
            if not cid or not 0 < cid < 2**63:
                abort(404)
            _, item, counts, winners = contests.admin_state(cid)
            if not item:
                abort(404)
            phase, label = contests.contest_phase(item)
            tab = request.args.get("tab")
            if tab not in {"tickets", "draw", "results", "settings"}:
                tab = "results" if item["drawn_at"] else "tickets"
            occupied = {winner["place"]: winner for winner in winners}
            places = [
                (idx, prize, occupied.get(idx))
                for idx, prize in enumerate(item["prize_places"], 1)
            ]
            ctx.update(
                selected=item,
                entry=item,
                counts=counts,
                winners=winners,
                places=places,
                phase=phase,
                phase_label=label,
                tab=tab,
                accepting_results=bool(
                    item["enabled"]
                    and not item["drawn_at"]
                    and item["ends_at"] <= time.time()
                ),
                locked=bool(item["archived"] or item["cancelled"]),
                participating=contests.ticket_status_counts(cid).get(
                    "participating", 0
                ),
            )
            if tab == "settings":
                ctx["rules"] = contests.global_rules()
    if section == "all" or ctx["tab"] == "tickets":
        prefix = "all" if section == "all" else "tickets"
        ctx["ticket_table"] = contests.list_tickets(
            None if section == "all" else ctx["selected"]["id"],
            page=request.args.get(f"{prefix}_page", 1, type=int),
            query=request.args.get(f"{prefix}_q", ""),
            status=request.args.get(f"{prefix}_status", ""),
        )
    return ctx


class FieldError(ValueError):
    def __init__(self, field, message):
        self.field = field
        super().__init__(message)


def _number(value, field, message, *, minimum=1, maximum=2**63 - 1):
    try:
        number = int(value)
    except (ValueError, TypeError):
        raise FieldError(field, message) from None
    if not minimum <= number <= maximum:
        raise FieldError(field, message)
    return number


def _revision():
    return _number(
        request.form.get("revision"),
        "revision",
        "Обновите страницу перед сохранением.",
        minimum=0,
    )


def _confirmed():
    if request.form.get("confirm") != "1":
        raise FieldError("confirm", "Подтвердите действие.")


def _contest_id():
    return _number(request.form.get("id"), "id", "Конкурс не выбран.")


def _dates(form):
    dates = {}
    for key in ("starts_at", "ends_at", "draw_at"):
        raw = form.get(key, "")
        if not raw and key == "draw_at":
            dates[key] = dates["ends_at"]
            continue
        try:
            dates[key] = int(
                datetime.strptime(raw, "%Y-%m-%dT%H:%M").replace(tzinfo=MSK).timestamp()
            )
        except (ValueError, OverflowError, OSError):
            raise FieldError(key, "Укажите дату и время по Москве.") from None
    if dates["starts_at"] >= dates["ends_at"]:
        raise FieldError("ends_at", "Окончание приёма должно быть позже начала.")
    if dates["draw_at"] < dates["ends_at"]:
        raise FieldError("draw_at", "Эфир не может начаться до окончания приёма.")
    return dates


def _changes(block, form):
    data = {}
    if block in {"create", "description"}:
        for field in ("title", "description", "help_text"):
            data[field] = form.get(field, "").strip()
            if len(data[field]) > contests.TEXT_LIMITS[field]:
                raise FieldError(field, "Текст превышает допустимую длину.")
        if not data["title"]:
            raise FieldError("title", "Укажите название конкурса.")
    if block in {"create", "schedule"}:
        data.update(_dates(form))
    if block == "eligibility":
        sources = form.getlist("sources")
        if not sources or not set(sources) <= SOURCES.keys():
            raise FieldError("sources", "Выберите хотя бы один источник билетов.")
        data.update(
            sources=sources,
            hosts=form.getlist("hosts"),
            plans=[
                _number(value, "plans", "Проверьте тариф.")
                for value in form.getlist("plans")
            ],
        )
    if block == "prizes":
        prizes = [
            value.strip() for value in form.get("prize_places", "").strip().splitlines()
        ]
        if not 1 <= len(prizes) <= 50 or not all(prizes):
            raise FieldError(
                "prize_places", "Укажите от 1 до 50 призов, без пустых строк."
            )
        if any(len(prize) > 120 for prize in prizes):
            raise FieldError(
                "prize_places", "Для каждого приза доступно до 120 символов."
            )
        data["prize_places"] = prizes
    return data


def _action(view):
    """Support native POST/redirect and inline validation without losing form data."""

    @wraps(view)
    def decorated():
        actor = session.get("username") or get_setting("panel_login") or "admin"
        as_json = request.accept_mimetypes.best == "application/json"
        try:
            message, target = view(actor)
        except ValueError as exc:
            error, field, status = str(exc), getattr(exc, "field", None), 422
        except sqlite3.Error:
            current_app.logger.exception(
                "Cannot apply contest action: %s", request.endpoint
            )
            error, field, status = (
                "Не удалось сохранить данные. Повторите попытку.",
                None,
                503,
            )
        else:
            # The visibility badge already confirms the new state. A toast
            # here would cover the navigation after the redirect.
            if request.endpoint != "contests_visibility" and (
                not as_json or request.form.get("block") in (None, "create")
            ):
                flash(message, "success")
            if as_json:
                return jsonify(ok=True, message=message, target=target)
            return redirect(target, 303)
        if as_json:
            return jsonify(ok=False, message=error, field=field), status
        flash(str(escape(error)), "warning")
        return redirect(_url(), 303)

    return decorated


def register_contest_admin(app, login_required, common_data):
    @app.get("/contests")
    @login_required
    def contests_page():
        response = app.make_response(
            render_template("contests.html", **_workspace(), **common_data())
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/contests")
    @login_required
    @_action
    def contests_save(actor):
        form = request.form
        block = form.get("block", "create")
        if block == "create" and not form.get("id"):
            cid = contests.save(None, _changes(block, form), False, actor=actor)
            return "Черновик создан.", url_for("contests_page", id=cid, tab="settings")
        if block not in {"description", "schedule", "eligibility", "prizes"}:
            abort(400)
        cid = _contest_id()
        _, current, _, _ = contests.admin_state(cid)
        if not current:
            abort(404)
        contests.save(
            cid,
            _changes(block, form),
            bool(current["enabled"]),
            actor=actor,
            revision=_revision(),
        )
        return "Изменения сохранены.", _url(
            id=cid, tab="settings", new=None, _anchor=block
        )

    @app.post("/contests/switch")
    @login_required
    @_action
    def contests_switch(actor):
        value = request.form.get("enabled")
        if value not in {"0", "1"}:
            abort(400)
        contests.set_module_enabled(value == "1", actor=actor)
        return (
            "Работа конкурсов возобновлена." if value == "1" else "Конкурсы на паузе."
        ), _url()

    @app.post("/contests/visibility")
    @login_required
    @_action
    def contests_visibility(actor):
        contests.set_ui_hidden(request.form.get("hidden") == "1", actor=actor)
        return "Настройка показа сохранена.", _url()

    @app.post("/contests/lifecycle")
    @login_required
    @_action
    def contests_lifecycle(actor):
        action = request.form.get("action")
        if action not in {"pause", "resume", "cancel", "archive"}:
            abort(400)
        if action in {"cancel", "archive"}:
            _confirmed()
        cid = _contest_id()
        contests.set_lifecycle(cid, action, actor=actor, revision=_revision())
        return "Статус конкурса изменён.", _url(id=cid)

    @app.post("/contests/rules")
    @login_required
    @_action
    def contests_rules(actor):
        form = request.form
        block = form.get("block")
        if block not in SOURCES:
            abort(400)
        rules = contests.global_rules()
        if block == "new":
            if rules["legacy"]:
                _confirmed()
            if form.get("rule_all") != "1" or not form.get("rule_all_tickets"):
                raise FieldError(
                    "rule_all_tickets", "Укажите общее число билетов, от 0 до 20."
                )
            ticket_rules = contests.parse_ticket_rules_form(form)
        else:
            ticket_rules = None
            key = f"{block}_tickets"
            value = form.get(key, "")
            rules[key] = (
                None
                if block == "extend" and not value
                else _number(
                    value, key, "Укажите от 0 до 20 билетов.", minimum=0, maximum=20
                )
            )
        contests.save_rules(
            ticket_rules,
            rules["gift_tickets"],
            rules["invite_tickets"],
            rules["extend_tickets"],
            actor=actor,
            revision=_revision(),
        )
        return "Правило сохранено.", _url(section="rules", _anchor=block)

    @app.post("/contests/tickets")
    @login_required
    @_action
    def contests_tickets(actor):
        form = request.form
        if form.get("scope", "selected") != "selected" or form.get("action") not in {
            "delete",
            "exclude",
        }:
            abort(400)
        _confirmed()
        ids = {
            _number(value, "ticket_ids", "Проверьте список билетов.")
            for value in form.getlist("ticket_ids")
        }
        if not ids:
            raise FieldError("ticket_ids", "Выберите билеты.")
        if form["action"] == "delete":
            count = contests.delete_tickets(sorted(ids), actor=actor)
            return f"Удалено билетов: {count}.", _url(section="all")
        cid = _contest_id()
        count = contests.exclude_tickets(cid, sorted(ids), actor=actor)
        return f"Исключено из конкурса: {count}.", _url(id=cid, tab="tickets")

    @app.post("/contests/refund")
    @login_required
    @_action
    def contests_refund(actor):
        _confirmed()
        payment = request.form.get("payment_id", "").strip()
        if not payment:
            raise FieldError("payment_id", "Укажите оплату.")
        contests.refund_payment(payment, actor=actor, manual=True)
        return "Возврат учтён. Проверьте результат в истории.", _url(
            section="history", history_page=None, history_q=None
        )

    @app.get("/contests/preview")
    @login_required
    def contests_preview():
        cid = request.args.get("id", type=int)
        label = request.args.get("label", type=int)
        if not cid or not label or not 0 < cid < 2**63 or not 0 < label < 2**63:
            return (
                jsonify(ok=False, message="Введите номер билета.", field="label"),
                422,
            )
        try:
            ticket = contests.preview_ticket(cid, label)
        except ValueError as exc:
            return jsonify(ok=False, message=str(exc), field="label"), 422
        response = jsonify(
            ok=True, username=ticket["username"], user_id=ticket["user_id"]
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/contests/results")
    @login_required
    @_action
    def contests_results(actor):
        _confirmed()
        cid = _contest_id()
        form = request.form
        action = form.get("action")
        target = _url(id=cid, tab="results")
        if action == "publish":
            contests.publish_results(cid, actor=actor, revision=_revision())
            return "Итоги опубликованы.", target
        place = _number(form.get("place"), "place", "Выберите место.")
        if action == "issue":
            tid = _number(form.get("ticket_id"), "ticket_id", "Не указан билет.")
            contests.issue_prize(cid, place, tid, actor=actor)
            return "Выдача приза отмечена.", target
        label = _number(form.get("label"), "label", "Введите номер билета.")
        if action == "record":
            contests.record_winner(cid, place, label, actor=actor, revision=_revision())
            return "Выигрыш записан.", _url(id=cid, tab="draw")
        if action == "correct":
            reason = form.get("reason", "").strip()
            if not reason:
                raise FieldError("reason", "Укажите причину исправления.")
            contests.correct_winner(
                cid, place, label, reason=reason, actor=actor, revision=_revision()
            )
            return "Исправление записано в историю.", target
        abort(400)

    @app.get("/contests/tickets.xlsx")
    @login_required
    def contests_tickets_xlsx():
        cid = request.args.get("id", type=int)
        if not cid or not 0 < cid < 2**63 or not contests.admin_state(cid)[1]:
            abort(404)
        payload = build_tickets_xlsx(contests.export_tickets(cid))
        response = send_file(
            io.BytesIO(payload),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=f"contest-{cid}-tickets.xlsx",
        )
        response.headers["Cache-Control"] = "no-store"
        return response
