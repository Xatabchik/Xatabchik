"""Редактор устройств и учёт оплаченных мест при смене тарифа через веб-панель."""
import json
import re
import sqlite3
import time
from unittest.mock import AsyncMock, Mock, patch

import pytest

from shop_bot.data_manager import device_catalog as catalog


def test_bot_plan_editor_distinguishes_inherited_and_unlimited(temp_db):
    from shop_bot.bot.admin_router.plans import _format_devices, _parse_device_limit

    assert _parse_device_limit(" Хост ") is None
    assert _parse_device_limit("0") == 0
    assert _parse_device_limit("100") == 100
    assert _format_devices(dict(hwid_device_limit=3, inherit_hwid_limit=1)) == "3 (от хоста)"
    with pytest.raises(ValueError):
        _parse_device_limit("1.5")


@pytest.fixture
def admin(temp_db):
    # backup_manager иначе пытается создать /app/project/backups при импорте.
    with patch("pathlib.Path.mkdir"):
        from shop_bot.data_manager import backup_manager  # noqa: F401
    from shop_bot.webhook_server.app import create_webhook_app

    temp_db.create_host("Хост A", "https://panel.example", "", "", 0)
    controller = Mock()
    controller.get_status.return_value = {"is_running": False}
    app = create_webhook_app(controller)
    app.config.update(WTF_CSRF_ENABLED=False, TESTING=True)
    client = app.test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
    return client


def test_settings_edit_base_and_package_sources_independently(admin, temp_db):
    host = {"host_name": "Хост A", "hwid_default_limit": "3", "device_topup_enabled": "1", "device_max_total": "8"}
    admin.post("/admin/host-devices", data=host)
    admin.post("/admin/host-devices", data={**host, "hwid_default_limit": "4", "device_max_total": "-1"})
    assert temp_db.get_host("Хост A")["hwid_default_limit"] == 3
    form = dict(host_name="Хост A", plan_name="Тариф", price="200", months="1", hwid_device_limit="",
                device_package_mode="inherit", device_max_total="")
    admin.post("/add-plan", data=form)
    plan = temp_db.get_all_plans()[0]
    assert plan["raw_hwid_device_limit"] is None and plan["hwid_device_limit"] == 3
    pid = plan["plan_id"]
    route = "/admin/device-packages"
    package = dict(action="add", devices=2, price="15.50")
    admin.post(route, data={**package, "host_name": "Хост A"})
    assert catalog.offers(plan)[0] == 8
    assert catalog.offers(plan)[1][0]["price"] == 15.5

    admin.post(f"/update-plan/{pid}", data={**form, "device_package_mode": "own", "device_max_total": "6"})
    assert catalog.offers(plan) == (6, [])
    admin.post(route, data={**package, "plan_id": pid})
    item = catalog.offers(plan)[1][0]
    html = admin.get("/settings?tab=hosts").get_data(as_text=True)
    assert "Устройства пакета" in html and "3 устр. (пакет)" in html
    assert 'value="own" selected' in html and "₽ за 30 дней" in html
    assert 'name="hwid_device_limit" value="" placeholder="От пакета: 3"' in " ".join(html.split())

    update = dict(action="update", package_id=item["package_id"], devices="1", price="10")
    admin.post(route, data={**update, "host_name": "Хост A"})
    admin.post(route, data={**update, "plan_id": pid, "host_name": "Хост A"})
    assert catalog.offers(plan)[1] == [item]
    admin.post(route, data={**update, "plan_id": pid})
    assert catalog.offers(plan) == (6, [])
    admin.post(route, data={**update, "plan_id": pid, "is_active": "1"})
    assert catalog.offers(plan)[1] == [{"package_id": item["package_id"], "devices": 1, "price": 10}]
    admin.post(route, data=dict(action="delete", package_id=item["package_id"], plan_id=pid))
    assert not catalog.list_packages(plan_id=pid)
    admin.post(f"/update-plan/{pid}", data={**form, "hwid_device_limit": "0"})
    assert temp_db.get_plan_by_id(pid)["hwid_device_limit"] == 0
    assert catalog.offers(plan) == (0, [])
    admin.post(f"/update-plan/{pid}", data=form)
    assert temp_db.get_plan_by_id(pid)["hwid_device_limit"] == 3


def test_device_forms_require_admin_login(admin, temp_db):
    with admin.session_transaction() as session:
        session.clear()
    form = {"host_name": "Хост A", "device_topup_enabled": "1", "device_max_total": "5"}
    admin.post("/admin/host-devices", data=form)
    admin.post("/admin/device-packages", data={**form, "action": "add", "devices": 1, "price": 5})
    assert temp_db.get_host("Хост A")["device_topup_enabled"] == 0
    assert not catalog.list_packages(host_name="Хост A")


def test_key_limits_include_active_extras_once_on_manual_change(admin, temp_db, monkeypatch):
    from shop_bot.modules import remnawave_api as api

    catalog.set_host_settings("Хост A", default_limit=3)
    temp_db.create_plan("Хост A", "Базовый", 1, 100)
    temp_db.create_plan("Хост A", "Другой", 1, 150, hwid_device_limit=4)
    temp_db.create_plan("Хост A", "Безлимит", 1, 200, hwid_device_limit=0)
    first, second, unlimited = temp_db.get_all_plans()
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        key_id = conn.execute("""
            INSERT INTO vpn_keys (user_id, host_name, key_email, email, expire_at, description)
            VALUES (5, 'Хост A', 'a@example.org', 'a@example.org', datetime('now', '+30 days'), ?)
        """, (json.dumps({"plan_id": first["plan_id"]}),)).lastrowid
        for state, expires in (("active", "+1 day"), ("active", "-1 day"), ("pending", "+1 day")):
            conn.execute("""
                INSERT INTO key_device_addons (payment_id, key_id, user_id, devices, expires_at, target,
                                                state, metadata, created_at)
                VALUES (?, ?, 5, 2, unixepoch('now', ?), 5, ?, '{}', unixepoch())
            """, (state + expires, key_id, expires, state))
    path = f"/admin/keys/{key_id}"
    info = admin.get(f"{path}/details").get_json()
    assert info["plan"]["hwid_device_limit"] == 3
    assert info["key"]["hwid_device_limit"] == 5 and info["key"]["extra_devices"] == 2
    monkeypatch.setattr(api.rw_repo, "get_squad", lambda name: {"squad_uuid": "squad"})
    write = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(api, "_write_key_on_host", write)
    for plan, expected in ((second, 6), (unlimited, 0), (first, 5)):
        response = admin.post(f"{path}/change-plan", data={"plan_id": plan["plan_id"]})
        assert response.get_json()["ok"]
        assert write.await_args.kwargs["hwid_device_limit"] == expected
        assert admin.get(f"{path}/details").get_json()["key"]["hwid_device_limit"] == expected


def test_sync_host_preview_and_confirm_only_selected_inherited_keys(admin, temp_db, monkeypatch):
    from shop_bot.modules import remnawave_api as api
    from shop_bot.data_manager import device_quota

    host = "Хост A"
    for name, limit in (("Месяц", None), ("Безлимит", 0), ("Свой", 4)):
        temp_db.create_plan(host, name, 1, 200, hwid_device_limit=limit)
    inherited, unlimited, own = temp_db.get_all_plans()
    ids = {}
    for ref, plan in enumerate((inherited, inherited, unlimited, own, inherited, inherited, inherited,
                                inherited, inherited, inherited), start=1):
        ids[ref] = temp_db.add_new_key(
            5, host if ref != 9 else "Хост Б", str(ref), f"{ref}@example.org",
            int(time.time() + (-86400 if ref == 6 else 86400)) * 1000,
            description=json.dumps({"plan_id": plan["plan_id"]}), tag="trial" if ref == 5 else "paid",
        )
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        for ref, status in ((2, "active"), (7, "pending")):
            conn.execute("""
                INSERT INTO key_device_addons (payment_id, key_id, user_id, devices, expires_at, target,
                                                state, metadata, created_at)
                VALUES (?, ?, 5, 1, unixepoch('now', '+1 day'), 2, ?, '{}', unixepoch())
            """, (status, ids[ref], status))

    panel = {ref: {"id": ref, "hwidDeviceLimit": 1 if ref == 8 else 0} for ref in range(1, 11)}

    async def read(ref, **kw):
        if ref == "10":
            raise TimeoutError()
        return panel[int(ref)]

    async def write(host_name, method, path, *, json_payload):
        assert (host_name, method, path) == (host, "PATCH", "/api/users")
        assert set(json_payload) == {"id", "hwidDeviceLimit"}
        panel[json_payload["id"]].update(json_payload)

    monkeypatch.setattr(api, "lookup_panel_user", AsyncMock(side_effect=read))
    monkeypatch.setattr(api, "_request_for_host", AsyncMock(side_effect=write))
    admin.post("/admin/host-devices", data=dict(host_name=host, hwid_default_limit=1,
                                                device_topup_enabled=1, device_max_total=3))
    catalog.create_package(host_name=host, devices=1, price=120)
    route = "/admin/host-devices/sync"
    query = {"host_name": host}
    html = admin.get(route, query_string=query).get_data(as_text=True)
    assert "Не удалось проверить лимит" in html and "Без изменений" in html
    assert {call.args[0] for call in api.lookup_panel_user.await_args_list} == {"1", "2", "8", "10"}
    tokens = {int(key): token for token, key in re.findall(
        r'name="selected"[^>]*value="([^"]+)" aria-label="Выбрать ключ №(\d+)"', html)}
    assert set(tokens) == {ids[1], ids[2]}
    first, second = tokens[ids[1]], tokens[ids[2]]
    admin.post(route, query_string=query, data=dict(selected=first))
    admin.post(route, query_string=query, data=dict(selected=first + "x", confirm=1))
    api._request_for_host.assert_not_awaited()
    admin.post(route, query_string=query, data=dict(selected=second, confirm=1))
    assert panel[2]["hwidDeviceLimit"] == 2 and panel[1]["hwidDeviceLimit"] == 0
    admin.post(route, query_string=query, data=dict(selected=[first, second], confirm=1))
    assert panel[1]["hwidDeviceLimit"] == 1 and api._request_for_host.await_count == 2
    assert device_quota.card(temp_db.get_key_by_id(ids[1]))["packages"][0]["devices"] == 1
    # Ни изменение панели, ни новый лимит хоста не применяются по старому подтверждению.
    panel[1]["hwidDeviceLimit"] = 5
    admin.post(route, query_string=query, data=dict(selected=first, confirm=1))
    panel[1]["hwidDeviceLimit"] = 0
    catalog.set_host_settings(host, default_limit=3)
    admin.post(route, query_string=query, data=dict(selected=first, confirm=1))
    assert api._request_for_host.await_count == 2
    with admin.session_transaction() as session:
        session.clear()
    assert admin.get(route, query_string=query).location.endswith("/login")
    assert admin.post(route, query_string=query, data=dict(selected=first, confirm=1)).location.endswith("/login")
