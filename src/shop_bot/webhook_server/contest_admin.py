from datetime import datetime

from flask import abort, flash, redirect, render_template, request, url_for

from shop_bot import contests
from shop_bot.bot.contest_ui import MSK


def _time_input(timestamp):
    return (
        datetime.fromtimestamp(timestamp, MSK).strftime("%Y-%m-%dT%H:%M")
        if timestamp
        else ""
    )


def register_contest_admin(app, login_required, common_data):
    @app.get("/contests")
    @login_required
    def contests_page():
        contest_id = request.args.get("id", type=int)
        items, selected, counts, winners = contests.admin_state(contest_id)
        if contest_id and not selected:
            abort(404)
        if request.args.get("new"):
            selected, counts, winners = None, (0, 0), []
        response = app.make_response(
            render_template(
                "contests.html",
                items=items,
                selected=selected,
                entry=selected or contests.DEFAULTS,
                counts=counts,
                winners=winners,
                limits=contests.TEXT_LIMITS,
                time_input=_time_input,
                contest_ui_hidden=contests.ui_hidden(),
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
                contest_id = contests.save(
                    contest_id, data, request.form.get("enabled") == "1"
                )
                flash("Настройки конкурса сохранены.", "success")
            except ValueError as exc:
                flash(str(exc), "warning")
        target = (
            url_for("contests_page", id=contest_id)
            if contest_id
            else url_for("contests_page", new=1)
        )
        return redirect(target, 303)

    @app.post("/contests/visibility")
    @login_required
    def contests_visibility():
        contests.set_ui_hidden(request.form.get("hidden") == "1")
        if contests.ui_hidden():
            flash("Кнопки и страницы конкурса скрыты в кабинете и боте.", "success")
        else:
            flash("Кнопки и страницы конкурса снова видны в кабинете и боте.", "success")
        return redirect(url_for("contests_page"), 303)
