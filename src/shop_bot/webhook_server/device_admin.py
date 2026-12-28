"""Формы лимитов и пакетов устройств в разделе «Хосты»."""
import asyncio
import logging
import sqlite3

from flask import flash, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from shop_bot.data_manager import database, device_catalog, device_quota


def plan_fields(form) -> dict:
    """Не менять отсутствующие поля при частичном редактировании тарифа."""
    fields = {}
    if "hwid_device_limit" in form:
        raw = form["hwid_device_limit"].strip()
        fields["hwid_device_limit"] = device_catalog.device_count(raw) if raw else None
    # Форма, открытая до обновления, могла передать ещё и неактивное поле лимита.
    if form.get("inherit_hwid_limit") == "1":
        fields["hwid_device_limit"] = None
    if "device_package_mode" in form:
        mode = form["device_package_mode"]
        if mode not in ("inherit", "own", "disabled"):
            raise ValueError("Выберите источник пакетов устройств.")
        fields["device_package_mode"] = mode
    if "device_max_total" in form:
        raw = form["device_max_total"].strip()
        fields["device_max_total"] = device_catalog.device_count(raw, minimum=1) if raw else None
    return fields


def register_routes(app, login_required):
    @app.route("/admin/host-devices/sync", methods=["GET", "POST"])
    @login_required
    def sync_host_devices():
        host_name = request.args.get("host_name", "")
        page = request.args.get("page", default=1, type=int)
        host = database.get_host(host_name) if host_name else None
        if not host or not host.get("hwid_default_limit") or not 1 <= page <= 1_000_000:
            flash("Сначала сохраните базовый лимит устройств хоста больше нуля.", "warning")
            return redirect(url_for("settings_page", tab="hosts"))
        signer = URLSafeTimedSerializer(app.secret_key, salt="host-device-limit-preview")
        if request.method == "GET":
            rows, has_next = asyncio.run(device_quota.preview_host_limits(host_name, page))
            for row in rows:
                if not row.get("error") and row["actual"] != row["target"]:
                    row["token"] = signer.dumps(row)
            return render_template("device_sync.html", rows=rows, host_name=host_name,
                                   page=page, has_next=has_next)

        preview = url_for("sync_host_devices", host_name=host_name, page=page)
        tokens = request.form.getlist("selected")
        if request.form.get("confirm") != "1" or not 1 <= len(tokens) <= device_quota.SYNC_PAGE_SIZE:
            flash("Выберите ключи и подтвердите изменение лимитов.", "warning")
            return redirect(preview)
        try:
            rows = [signer.loads(token, max_age=600) for token in tokens]
            if any(row["host"] != host_name for row in rows) or len({r["key_id"] for r in rows}) != len(rows):
                raise BadData("invalid selection")
        except BadData:
            flash("Предпросмотр устарел или изменён. Проверьте лимиты заново.", "warning")
            return redirect(preview)

        result = asyncio.run(device_quota.sync_host_limits(rows))
        flash(f"Обновлено ключей: {len(result['updated'])}.", "success" if result["updated"] else "info")
        if result["skipped"]:
            flash("Данные изменились, пропущены ключи: " + ", ".join(map(str, result["skipped"])), "warning")
        if result["failed"]:
            flash("Не удалось подтвердить лимит ключей: " + ", ".join(map(str, result["failed"])), "danger")
        return redirect(preview)

    @app.post("/admin/host-devices")
    @login_required
    def update_host_devices():
        form = request.form
        try:
            ok = device_catalog.set_host_settings(
                form.get("host_name"),
                default_limit=form.get("hwid_default_limit") or None,
                enabled=form.get("device_topup_enabled") == "1",
                max_total=form.get("device_max_total") or 0,
            )
            if not ok:
                raise ValueError("Хост не найден.")
            flash("Настройки устройств сохранены.", "success")
        except ValueError as exc:
            flash(str(exc), "danger")
        except sqlite3.Error:
            logging.exception("Ошибка сохранения лимитов устройств")
            flash("Не удалось сохранить настройки устройств.", "danger")
        return redirect(url_for("settings_page", tab="hosts"))

    @app.post("/admin/device-packages")
    @login_required
    def edit_device_package():
        form = request.form
        scope = dict(host_name=form.get("host_name"), plan_id=form.get("plan_id"))
        action = form.get("action")
        package_id = form.get("package_id", type=int)
        try:
            if action == "add" and "package_id" not in form:
                ok = device_catalog.create_package(devices=form.get("devices"), price=form.get("price"), **scope)
            elif action == "update" and package_id:
                ok = device_catalog.update_package(
                    package_id, devices=form.get("devices"), price=form.get("price"),
                    is_active=form.get("is_active") == "1", **scope,
                )
            elif action == "delete" and package_id:
                ok = device_catalog.delete_package(package_id, **scope)
            else:
                raise ValueError("Проверьте параметры пакета устройств.")
            if not ok:
                raise ValueError("Пакет устройств не найден.")
            flash("Список пакетов устройств обновлён.", "success")
        except (ValueError, OverflowError) as exc:
            flash(str(exc), "danger")
        except sqlite3.Error:
            logging.exception("Ошибка сохранения пакета устройств")
            flash("Не удалось обновить пакет устройств.", "danger")
        return redirect(url_for("settings_page", tab="hosts"))
