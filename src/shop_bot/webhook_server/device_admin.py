"""Формы лимитов и пакетов устройств в разделе «Хосты»."""
import logging
import sqlite3

from flask import flash, redirect, request, url_for

from shop_bot.data_manager import device_catalog


def plan_fields(form) -> dict:
    """Не менять отсутствующие поля при частичном редактировании тарифа."""
    fields = {}
    if "hwid_device_limit" in form:
        raw = form["hwid_device_limit"].strip()
        fields["hwid_device_limit"] = device_catalog.device_count(raw) if raw else None
    if "inherit_hwid_limit" in form:
        if form["inherit_hwid_limit"] not in ("0", "1"):
            raise ValueError("Выберите источник базового лимита.")
        fields["inherit_hwid_limit"] = form["inherit_hwid_limit"] == "1"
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
