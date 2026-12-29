import io
import sqlite3
import time
from datetime import datetime

from flask import abort, current_app, flash, redirect, render_template, request, send_file, url_for

from shop_bot import contests
from shop_bot.bot.contest_ui import MSK
from shop_bot.webhook_server.ticket_xlsx import build_tickets_xlsx


def _time_input(timestamp):
    return (
        datetime.fromtimestamp(timestamp, MSK).strftime("%Y-%m-%dT%H:%M")
        if timestamp
        else ""
    )


def _display_time(timestamp):
    return (
        datetime.fromtimestamp(timestamp, MSK).strftime("%d.%m.%Y %H:%M")
        if timestamp
        else "—"
    )


def _page_tab(selected, creating):
    tab = (request.args.get("tab") or "").strip()
    if creating or not selected:
        return "settings"
    if tab in {"tickets", "settings", "results"}:
        return tab
    return "results" if selected["drawn_at"] else "tickets"


def register_contest_admin(app, login_required, common_data):
    def _page_context():
        return {key: request.args[key] for key in (
            "id", "tab", "new", "tickets_page", "tickets_q", "tickets_status"
        ) if key in request.args}

    @app.get("/contests")
    @login_required
    def contests_page():
        contest_id = request.args.get("id", type=int)
        items, selected, counts, winners = contests.admin_state(contest_id)
        if contest_id and not selected:
            abort(404)
        if request.args.get("new"):
            selected, counts, winners = None, (0, 0), []
        ticket_table = None
        creating = bool(request.args.get("new"))
        tab = _page_tab(selected, creating)
        if selected:
            ticket_table = contests.list_tickets(
                selected["id"],
                page=request.args.get("tickets_page", 1, type=int) or 1,
                query=request.args.get("tickets_q", ""),
                status=request.args.get("tickets_status", ""),
            )
        running = contests.module_enabled()
        now = int(time.time())
        phases = {
            item["id"]: contests.contest_phase(item, now, running=running)
            for item in items
        }
        due = next((item for item in items if item["enabled"] and not item["drawn_at"]
                    and item["draw_at"] <= now), None)
        response = app.make_response(
            render_template(
                "contests.html",
                items=contests.admin_contest_rows(),
                selected=selected,
                entry=selected or contests.DEFAULTS,
                counts=counts,
                winners=winners,
                ticket_table=ticket_table,
                ticket_statuses=contests.TICKET_STATUSES,
                ticket_counts=contests.ticket_status_counts(selected["id"]) if selected else {},
                limits=contests.TEXT_LIMITS,
                time_input=_time_input,
                display_time=_display_time,
                phases=phases,
                selected_phase=phases.get(selected["id"]) if selected else None,
                tab=tab,
                creating=creating,
                contests_enabled=running,
                contest_ui_hidden=contests.buttons_hidden(),
                due_draw=due,
                contest_context=_page_context(),
                ticket_rules=contests.ticket_rule_form(selected or None),
                **common_data(),
            )
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/contests")
    @login_required
    def contests_save():
        contest_id = request.form.get("id", type=int)
        data = {field: request.form.get(field, "") for field in contests.DEFAULTS}
        try:
            for field in ("starts_at", "ends_at", "draw_at"):
                raw = request.form.get(field, "") or (
                    request.form.get("ends_at", "") if field == "draw_at" else ""
                )
                data[field] = int(
                    datetime.strptime(raw, "%Y-%m-%dT%H:%M")
                    .replace(tzinfo=MSK)
                    .timestamp()
                )
        except (ValueError, OverflowError, OSError):
            flash("Укажите корректные даты и время по Москве.", "warning")
        else:
            try:
                ticket_rules = None
                if request.form.get("ticket_rules_present") == "1":
                    ticket_rules = contests.parse_ticket_rules_form(request.form)
                    all_rule = next(
                        (rule for rule in ticket_rules if rule["scope"] == "all"),
                        None,
                    )
                    data["purchase_tickets"] = (
                        all_rule["tickets"] if all_rule else 0
                    )
                contest_id = contests.save(
                    contest_id,
                    data,
                    request.form.get("enabled") == "1",
                    ticket_rules=ticket_rules,
                )
                flash("Настройки конкурса сохранены.", "success")
            except ValueError as exc:
                flash(str(exc), "warning")
        target = (
            url_for("contests_page", id=contest_id, tab="settings")
            if contest_id
            else url_for("contests_page", new=1)
        )
        return redirect(target, 303)

    def _return_to_contests():
        return redirect(url_for("contests_page", **_page_context()), 303)

    @app.post("/contests/switch")
    @login_required
    def contests_switch():
        value = request.form.get("enabled")
        if value not in {"0", "1"}:
            abort(400)
        try:
            contests.set_module_enabled(value == "1", confirm_draw=request.form.get("confirm_draw"))
        except ValueError as exc:
            flash(str(exc), "warning")
        except sqlite3.Error:
            current_app.logger.exception("Cannot change the contest switch")
            flash("Не удалось изменить работу конкурсов. Повторите попытку.", "danger")
        else:
            flash("Конкурсы включены." if value == "1" else "Конкурсы отключены.", "success")
        return _return_to_contests()

    @app.post("/contests/visibility")
    @login_required
    def contests_visibility():
        try:
            contests.set_ui_hidden(request.form.get("hidden") == "1")
        except sqlite3.Error:
            current_app.logger.exception("Cannot change the contest visibility")
            flash("Не удалось сохранить настройку показа.", "danger")
        else:
            if not contests.module_enabled():
                flash("Показ сохранён. Пока конкурсы отключены, раздел скрыт.", "success")
            elif contests.buttons_hidden():
                flash("Кнопки и страницы конкурса скрыты в кабинете и боте.", "success")
            else:
                flash("Кнопки и страницы конкурса снова видны в кабинете и боте.", "success")
        return _return_to_contests()

    def _tickets_redirect(contest_id):
        return redirect(
            url_for(
                "contests_page",
                id=contest_id,
                tab="tickets",
                tickets_page=request.form.get("tickets_page", 1),
                tickets_q=request.form.get("tickets_q", ""),
                tickets_status=request.form.get("tickets_status", ""),
            ),
            303,
        )

    @app.post("/contests/tickets")
    @login_required
    def contests_tickets():
        contest_id = request.form.get("contest_id", type=int)
        if not contest_id:
            flash("Конкурс не выбран.", "warning")
            return redirect(url_for("contests_page"), 303)
        action = request.form.get("action", "")
        scope_all = request.form.get("scope") == "all"
        ticket_ids = request.form.getlist("ticket_ids")
        try:
            if action == "delete":
                changed = contests.delete_tickets(
                    contest_id, ticket_ids, all_tickets=scope_all
                )
                flash(f"Удалено билетов: {changed}.", "success")
            elif action == "status":
                changed = contests.set_ticket_statuses(
                    contest_id,
                    ticket_ids,
                    request.form.get("status", ""),
                    all_tickets=scope_all,
                )
                flash(f"Статус изменён у билетов: {changed}.", "success")
            else:
                flash("Выберите действие с билетами.", "warning")
        except ValueError as exc:
            flash(str(exc), "warning")
        return _tickets_redirect(contest_id)

    @app.get("/contests/tickets.xlsx")
    @login_required
    def contests_tickets_xlsx():
        contest_id = request.args.get("id", type=int)
        _items, selected, _counts, _winners = contests.admin_state(contest_id)
        if not contest_id or not selected:
            abort(404)
        tickets = contests.export_tickets(
            selected["id"],
            query=request.args.get("tickets_q", ""),
            status=request.args.get("tickets_status", ""),
        )
        rows = [[
            "Билет",
            "ID пользователя",
            "Имя",
            "Телефон",
            "Почта",
            "Откуда",
            "Статус",
            "ID оплаты",
            "Начислено, МСК",
        ]]
        for ticket in tickets:
            rows.append([
                ticket["label"],
                ticket["user_id"],
                ticket["username"],
                ticket["phone"],
                ticket["email"],
                ticket["reason"],
                ticket["status"],
                ticket["payment_id"],
                _display_time(ticket["awarded_at"]) if ticket["awarded_at"] else "",
            ])
        payload = build_tickets_xlsx(rows)
        return send_file(
            io.BytesIO(payload),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=f"contest-{selected['id']}-tickets.xlsx",
        )
