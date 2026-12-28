"""Flask panel for partner rates, levels and reward history."""

from datetime import date, datetime, timedelta, timezone

from flask import abort, flash, redirect, render_template, request, url_for

from shop_bot.data_manager import database
from shop_bot.data_manager import referral_tiers as tiers
from shop_bot.webhook_server import referral_reports as reports


MSK = timezone(timedelta(hours=3))
MODES = {"legacy": "Классический", "percent": "Единый процент", "tiered": "По уровням"}
EVENTS = {
    "up": "Повышение", "down": "Понижение", "warning": "Риск понижения",
    "restored": "Уровень сохранён", "override": "Личный процент", "config": "Настройки",
}
KINDS = {"purchase": "Покупка", "topup": "Пополнение"}


def _time(value):
    if not value:
        return "—"
    try:
        stamp = datetime.fromisoformat(str(value))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(MSK).strftime("%d.%m.%Y %H:%M")
    except (ValueError, OverflowError):
        return "—"


def _page():
    return min(1_000_000, max(1, request.args.get("page", 1, type=int)))


def _period():
    dates = {}
    for key in ("start", "end"):
        raw = request.args.get(key, "").strip()
        dates[key] = date.fromisoformat(raw).isoformat() if raw else ""
    if dates["end"] and dates["start"] > dates["end"]:
        raise ValueError
    return dates


def _config_input():
    form = request.form
    fields = ("id", "name", "emoji", "threshold", "percentage")
    columns = [form.getlist("level_" + field) for field in fields]
    try:
        # Keep decimal inputs intact for the service's precision checks.
        levels = [dict(zip(fields, values)) for values in zip(*columns, strict=True)]
        return {
            "enabled": form.get("enabled") == "on",
            "mode": form["mode"],
            "notifications": form.get("notifications") == "on",
            "revision": int(form["revision"]),
            "percentage": form["percentage"],
            "grace_days": int(form["grace_days"]),
            "levels": levels,
        }
    except (KeyError, ValueError) as exc:
        raise ValueError("Проверьте числовые поля и заполните все строки уровней.") from exc


def register_referral_admin(app, login_required, common_data):
    def render(tab, config, **context):
        response = app.make_response(render_template(
            f"referral_program/{tab}.html",
            active_tab="partners" if tab == "partner" else tab,
            program=config, levels={row["id"]: row for row in config["levels"]},
            modes=MODES, events=EVENTS, kinds=KINDS, msk=_time,
            **context, **common_data(),
        ))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/referral-program/tiers")
    @login_required
    def referral_program_tiers_page():
        return render("tiers", tiers.config())

    @app.post("/referral-program/tiers")
    @login_required
    def referral_program_tiers_save():
        data = None
        try:
            data = _config_input()
            if request.form.get("action") == "preview":
                config = tiers.config()
                draft = tiers.validate_config(data, config)
                return render("tiers", config, draft=draft, preview=reports.preview(config, draft["levels"]))
            if request.form.get("action") != "save":
                abort(400)
            tiers.save_config(data)
        except ValueError as exc:
            return render("tiers", tiers.config(), draft=data, error=str(exc)), 400
        flash("Уровни и параметры программы сохранены.", "success")
        return redirect(url_for("referral_program_tiers_page"), 303)

    @app.get("/referral-program/partners")
    @login_required
    def referral_program_partners_page():
        config = tiers.config()
        filters = {
            "q": request.args.get("q", "").strip()[:100],
            "level": request.args.get("level", type=int),
            "status": request.args.get("status", ""),
            "sort": request.args.get("sort", "active"),
        }
        if filters["level"] is not None and filters["level"] not in {r["id"] for r in config["levels"]}:
            abort(400)
        table = reports.partners(
            config, _page(), filters["q"], filters["level"], filters["status"], filters["sort"]
        )
        return render("partners", config, table=table, filters=filters)

    def partner(user_id):
        if not 0 < user_id < 2**63:
            abort(404)
        user = database.get_user(user_id)
        if not user:
            abort(404)
        return user

    @app.get("/referral-program/partners/<int:user_id>")
    @login_required
    def referral_program_partner_page(user_id):
        user = partner(user_id)
        stats = tiers.summary(user_id)
        return render(
            "partner", stats, user=user, stats=stats,
            table=reports.history(user_id, _page()), filters={"user_id": user_id},
        )

    @app.post("/referral-program/partners/<int:user_id>/override")
    @login_required
    def referral_program_override(user_id):
        partner(user_id)
        action = request.form.get("action")
        if action not in {"set", "clear"}:
            abort(400)
        try:
            percentage = request.form["percentage"] if action == "set" else None
            tiers.set_override(user_id, percentage)
        except ValueError:
            flash("Не удалось изменить личный процент. Укажите число от 0 до 100.", "danger")
        else:
            flash("Личный процент сохранён." if action == "set" else "Личный процент сброшен.", "success")
        return redirect(url_for("referral_program_partner_page", user_id=user_id), 303)

    @app.get("/referral-program/rewards")
    @login_required
    def referral_program_rewards_page():
        filters = {
            key: request.args.get(key, "").strip()
            for key in ("partner", "invitee", "payment", "kind")
        }
        try:
            filters.update(_period())
        except ValueError:
            flash("Проверьте даты начала и окончания периода.", "warning")
            return redirect(url_for("referral_program_rewards_page"))
        return render("rewards", tiers.config(), filters=filters, table=reports.ledger(_page(), **filters))

    @app.get("/referral-program/analytics")
    @login_required
    def referral_program_analytics_page():
        try:
            period = _period()
        except ValueError:
            flash("Проверьте даты начала и окончания периода.", "warning")
            return redirect(url_for("referral_program_analytics_page"))
        config = tiers.config()
        return render("analytics", config, period=period, **reports.analytics(config, period))
