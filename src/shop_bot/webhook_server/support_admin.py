"""Очередь поддержки, карточки и справочники панели управления."""
from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import wait
from datetime import datetime, timedelta, timezone

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for

from shop_bot import smart_support, support_activity, support_problems, support_queue, support_refund_intake
from shop_bot.data_manager import database as db
from shop_bot.smart_support import CATEGORIES, REASONS
from shop_bot.support_bot.ticket_media import public_support_message


log = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))
PER_PAGE = support_queue.PAGE_SIZE
SECTIONS = {
    "all": ("Все", "inbox"),
    "waiting": ("Ожидают ответа", "clock"),
    "open": ("Открытые", "lock-open"),
    "closed": ("Закрытые", "lock"),
    "refund": ("Возвраты", "receipt-refund"),
    "idea": ("Идеи", "bulb"),
}
CATALOGS = {
    "region": ("Регионы", "Регион", "map-pin"),
    "operator": ("Операторы", "Оператор", "antenna-bars-5"),
    "program": ("Программы", "Программа", "apps"),
}
SORTS = {
    "queue": "По очереди",
    "updated_at": "По обновлению",
    "category": "По категории",
    "region": "По региону",
    "operator": "По оператору",
}
ATTACHMENTS = {"receipt": "Подтверждение оплаты", "ping": "Пинг", "settings": "Настройки программы"}


def _utc(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _msk(value):
    stamp = _utc(value)
    return stamp.astimezone(MSK).strftime("%d.%m.%Y %H:%M МСК") if stamp else "—"


def _wait_label(ticket):
    if ticket["status"] == "closed":
        return "Закрыт"
    if not ticket.get("waiting_since"):
        return "Ждём пользователя"
    stamp = _utc(ticket["waiting_since"])
    if not stamp:
        return "Ждёт ответа"
    minutes = max(0, int((datetime.now(timezone.utc) - stamp).total_seconds() // 60))
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        duration = f"{days} д {hours} ч"
    elif hours:
        duration = f"{hours} ч {minutes} мин"
    else:
        duration = f"{minutes} мин" if minutes else "< 1 мин"
    return f"Ждёт {duration}"


def _queue_args():
    """Only forward known queue parameters, never a raw redirect URL."""
    args = {}
    for key, allowed in (
        ("status", ("waiting", "open", "closed")),
        ("category", (*CATEGORIES, "legacy")),
        ("sort", SORTS),
        ("dir", ("asc", "desc")),
    ):
        value = request.args.get(key)
        if value in allowed:
            args[key] = value
    for key in ("q", *CATALOGS):
        value = request.args.get(key, "").strip()
        if value:
            args[key] = value[:256]
    page = request.args.get("page", 1, type=int)
    if 1 < page <= 1_000_000:
        args["page"] = page
    return args


def queue_url():
    return url_for("support_list_page", **_queue_args())


def apply_bulk_action(action):
    values = request.form.getlist("ticket_id")
    if not 1 <= len(values) <= PER_PAGE or len(request.form.getlist("scope")) != 1:
        abort(400)
    try:
        ids = [int(value) for value in values]
    except ValueError:
        abort(400)
    if len(set(ids)) != len(ids) or not all(0 < tid < 2**63 for tid in ids):
        abort(400)
    scope = request.form["scope"]
    args = _queue_args()
    through = total = None
    if scope == "matching":
        through = request.form.get("through", type=int)
        total = request.form.get("total", type=int)
        if not through or not total or not max(ids) <= through < 2**63 or total <= PER_PAGE:
            abort(400)
        remaining = total - (args.get("page", 1) - 1) * PER_PAGE
        if len(ids) != min(remaining, PER_PAGE):
            abort(400)
    elif scope != "selected":
        abort(400)
    return support_queue.bulk_action(action, args, ids, through=through, total=total)


def user_profile(user_id):
    profile = support_queue.profile(user_id) or {}
    return {key: profile.get(key) for key in CATALOGS}


def _navigation(counts=None):
    if counts is None:
        counts = support_queue.counts()
    return dict(sections=SECTIONS, catalogs=CATALOGS, counts=counts, open_tickets_count=counts["open"])


def _messages(ticket_id):
    result = []
    for row in db.get_ticket_messages(ticket_id):
        message = public_support_message(row)
        message["attachment_label"] = ATTACHMENTS.get(row.get("attachment_kind"))
        message["time_msk"] = _msk(row.get("created_at"))
        result.append(message)
    return result


def _payment(ticket):
    try:
        data = json.loads(ticket.get("payment_snapshot") or "{}")
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for field in ("provider_id", "payment_id", "key_id"):
        if ticket.get(field):
            data[field] = ticket[field]
    return data


def _telegram(controller, ticket, action, message):
    """Delivery to Telegram is separate from saving the answer in the account."""
    ticket_id = ticket["ticket_id"]
    notify_user = not db.is_email_only_user(ticket["user_id"])
    has_topic = ticket.get("forum_chat_id") and ticket.get("message_thread_id")
    if not notify_user and not has_topic:
        return
    try:
        bot = controller.get_bot_instance()
        loop = controller.get_loop()
    except Exception:
        log.exception("Не удалось получить бота поддержки для тикета #%s", ticket_id)
        bot = None
    if not bot or not loop or not loop.is_running():
        flash("Изменения сохранены. Бот поддержки недоступен, Telegram не уведомлён.", "warning")
        return

    deliveries = {}
    if notify_user:
        try:
            markup = {}
            if action == "reply":
                text = f"Ответ по тикету #{ticket_id}:\n\n{message}"
            elif action == "invite_refund":
                from shop_bot.support_bot.ticket_view import refund_invitation

                markup = refund_invitation(ticket_id)
                text = markup.pop("text")
            elif action == "close":
                text = f"✅ Ваш тикет #{ticket_id} закрыт администратором. При необходимости создайте новое обращение."
            else:
                text = f"🔓 Ваш тикет #{ticket_id} снова открыт. Вы можете продолжить переписку."
            task = bot.send_message(chat_id=int(ticket["user_id"]), text=text, parse_mode=None, **markup)
            deliveries["пользователю"] = asyncio.run_coroutine_threadsafe(task, loop)
        except Exception:
            log.exception("Не удалось отправить уведомление по тикету #%s", ticket_id)
            flash("Изменения сохранены, но уведомление в Telegram не отправлено.", "warning")
    if has_topic:
        try:
            topic = dict(chat_id=int(ticket["forum_chat_id"]), message_thread_id=int(ticket["message_thread_id"]))
            if action == "reply":
                task = bot.send_message(**topic, text=f"💬 Ответ из панели по тикету #{ticket_id}:\n\n{message}", parse_mode=None)
            elif action == "invite_refund":
                from shop_bot.support_bot.forum import admin_actions, card_text

                text = card_text(f"По тикету #{ticket_id} открыта форма возврата.", ticket["user_id"])
                task = bot.send_message(**topic, text=text,
                                        reply_markup=admin_actions(ticket_id))
            elif action == "close":
                task = bot.close_forum_topic(**topic)
            else:
                task = bot.reopen_forum_topic(**topic)
            deliveries["в тему форума"] = asyncio.run_coroutine_threadsafe(task, loop)
        except Exception:
            log.exception("Не удалось обновить тему форума по тикету #%s", ticket_id)
            flash("Не удалось обновить тему форума.", "warning")
    wait(deliveries.values(), timeout=5)
    for recipient, delivery in deliveries.items():
        try:
            delivery.result(timeout=0)
        except Exception:
            log.warning("Telegram не подтвердил отправку по тикету #%s", ticket_id, exc_info=True)
            flash(f"Изменения сохранены, но доставка {recipient} в Telegram не подтверждена.", "warning")


def _ticket_action(ticket, controller, action):
    ticket_id = ticket["ticket_id"]
    message = request.form.get("message", "").strip()
    if action == "invite_refund":
        if not smart_support.invite_refund(ticket, f"panel:{session.get('username') or 'admin'}"):
            flash("Форма уже открыта или тикет изменился.", "warning")
            return
        flash("Пользователю доступна форма возврата. Выплата не одобрена.", "success")
    elif action in ("reply", "note"):
        if not 1 <= len(message) <= 3500:
            flash("Введите сообщение длиной от 1 до 3500 символов.", "warning")
            return
        if action == "reply" and ticket["status"] != "open":
            flash("Нельзя ответить в закрытом тикете. Сначала откройте его.", "warning")
            return
        sender = "note" if action == "note" else "admin"
        if not db.add_support_message(ticket_id, sender=sender, content=message):
            flash("Не удалось сохранить сообщение. Оно не отправлено.", "danger")
            return
        if action == "note":
            flash("Внутренняя заметка сохранена.", "success")
            return
        flash("Ответ сохранён в переписке.", "success")
    else:
        status = "closed" if action == "close" else "open"
        if ticket["status"] == status or not db.set_ticket_status(ticket_id, status):
            flash("Не удалось открыть тикет. Проверьте, нет ли уже открытого обращения."
                  if action == "open" else "Не удалось закрыть тикет.", "danger")
            return
        flash("Тикет закрыт." if action == "close" else "Тикет открыт.", "success")
    _telegram(controller, ticket, action, message)


def register_routes(app, login_required, get_common_template_data, controller, refund_context=None):
    app.add_template_filter(_msk, "support_msk")
    app.add_template_filter(_wait_label, "support_wait")

    @app.get("/support", endpoint="support_list_page")
    @app.get("/support/table.partial", endpoint="support_table_partial")
    @login_required
    def queue():
        args = _queue_args()
        current = args.pop("page", 1)
        partial = request.endpoint == "support_table_partial"
        tickets, total, counts = support_queue.admin_page(args, current, partial=partial)
        pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
        current = min(current, pages)
        numbers = sorted({1, pages, *range(max(1, current - 1), min(pages, current + 1) + 1)})
        categories = {**CATEGORIES, "legacy": "Без категории"}
        context = dict(
            tickets=tickets, total=total, current_page=current, total_pages=pages,
            page_numbers=numbers, per_page=PER_PAGE,
            filters=args, categories=categories, queue_args={**args, "page": current},
        )
        if partial:
            return render_template("partials/support_table.html", **context)
        category = args.get("category")
        section = category if category in ("refund", "idea") else args.get("status", "all")
        return render_template(
            "support.html", section=section, sorts=SORTS,
            **context, **_navigation(counts), **get_common_template_data(),
        )

    @app.get("/support/filter-options")
    @login_required
    def support_filter_options():
        return jsonify(support_queue.filter_options()), 200, {"Cache-Control": "private, no-store"}

    @app.get("/support/problems")
    @login_required
    def support_problems_page():
        return render_template("support_problems.html", optional_regions=support_problems.optional_regions(),
                               **get_common_template_data())

    @app.get("/support/problems/data")
    @login_required
    def support_problems_data():
        try:
            data = support_problems.report(
                request.args.get("start"), request.args.get("end"), days=int(request.args.get("days", "7")),
            )
        except ValueError:
            return jsonify(error="Выберите даты в пределах последних 30 дней по Москве."), 400
        return jsonify(data), 200, {"Cache-Control": "private, no-store"}

    @app.route("/support/catalog/<kind>", methods=["GET", "POST"])
    @login_required
    def support_catalog_page(kind):
        if kind not in CATALOGS:
            abort(404)
        search = request.args.get("q", "").strip()[:256]
        if request.method == "POST":
            action = request.form.get("action")
            entry_id = request.form.get("entry_id", type=int)
            if action not in ("add", "rename", "up", "down", "toggle", "delete"):
                abort(400)
            if action != "add" and (not entry_id or not 0 < entry_id < 2**63):
                abort(400)
            try:
                support_queue.edit_catalog(kind, action, entry_id=entry_id, name=request.form.get("name"))
            except ValueError as exc:
                flash(str(exc), "warning")
            else:
                flash("Справочник обновлён.", "success")
                if action in ("add", "rename"):
                    search = ""
            return redirect(url_for("support_catalog_page", kind=kind, q=search or None))
        entries = support_queue.catalog(kind)
        if search:
            entries = [e for e in entries if search.casefold() in e["name"].casefold()]
        return render_template(
            "support_catalog.html", section=kind, entries=entries, search=search,
            **_navigation(), **get_common_template_data(),
        )

    @app.route("/support/<int:ticket_id>", methods=["GET", "POST"])
    @login_required
    def support_ticket_page(ticket_id):
        if not 0 < ticket_id < 2**63:
            abort(404)
        ticket = support_queue.ticket(ticket_id)
        if not ticket:
            abort(404)
        args = _queue_args()
        if request.method == "POST":
            action = request.form.get("action")
            if action in ("reply", "note", "open", "close", "invite_refund"):
                _ticket_action(ticket, controller, action)
                return redirect(url_for("support_ticket_page", ticket_id=ticket_id, **args))

        user_id = ticket["user_id"]
        history_page = max(1, min(1_000_000, request.args.get("history", 1, type=int)))
        history, history_more = support_queue.history(user_id, ticket_id, history_page)
        messages = _messages(ticket_id)
        extra = {}
        if (ticket.get("category") == "refund" or ticket.get("refund_requested_at")) and refund_context:
            extra = refund_context(ticket)
        elif ticket.get("payment_id") and ticket.get("category") != "idea":
            extra["refund_transaction"] = support_refund_intake.linked_transaction(ticket)
        return render_template(
            "ticket.html", ticket=ticket, messages=messages, categories=CATEGORIES, reasons=REASONS,
            ticket_payment=_payment(ticket), catalogs=CATALOGS, profile=user_profile(user_id),
            can_invite_refund=smart_support.can_invite_refund(ticket),
            activity=support_activity.recent(user_id),
            owner=db.get_user(user_id), history=history, queue_args=args,
            history_page=history_page, history_more=history_more,
            **extra, **get_common_template_data(),
        )

    @app.get("/support/<int:ticket_id>/messages.json")
    @login_required
    def support_ticket_messages_api(ticket_id):
        ticket = support_queue.ticket(ticket_id) if 0 < ticket_id < 2**63 else None
        if not ticket:
            return jsonify(error="not_found"), 404
        return jsonify(ticket_id=ticket_id, status=ticket["status"], messages=_messages(ticket_id),
                       wait_label=_wait_label(ticket),
                       refund_invited=smart_support.can_request_refund(ticket),
                       refund_requested=bool(ticket.get("refund_requested_at") or ticket.get("category") == "refund"))
