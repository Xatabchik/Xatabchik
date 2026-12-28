"""Оплата и окончание квот одного ключа с настоящим ledger и имитацией только панели."""
import asyncio
import json
import sqlite3
from unittest.mock import AsyncMock

import pytest

from conftest import insert_user
from shop_bot.data_manager import device_catalog, device_quota
from shop_bot.modules import remnawave_api

NOW = 1_800_000_000
DAY = 86400
HOST = "На 1 устройство"


@pytest.fixture()
def subscription(temp_db, monkeypatch):
    db = temp_db
    monkeypatch.setattr(device_quota, "_now", lambda: NOW)
    insert_user(db.DB_FILE, 101, balance=0)
    db.create_host(HOST, "https://panel.example", "", "", 0)
    db.set_host_lte_default_limit_bytes(HOST, 10 * 1024**3)
    device_catalog.set_host_settings(HOST, default_limit=1, enabled=True, max_total=3)
    db.create_plan(HOST, "Месяц", 1, 150, inherit_hwid_limit=True)
    plan_id = db.get_plans_for_host(HOST)[0]["plan_id"]
    package = device_catalog.create_package(host_name=HOST, devices=2, price=240)
    key_id = db.add_new_key(
        101, HOST, "123", "101-1@example.com", (NOW + DAY * 15) * 1000,
        description=json.dumps({"plan_id": plan_id}), tag="paid",
    )
    panel = {"id": 123, "hwidDeviceLimit": 1}
    monkeypatch.setattr(remnawave_api, "lookup_panel_user", AsyncMock(return_value=panel))

    async def patch(host, method, path, *, json_payload):
        assert (host, method, path) == (HOST, "PATCH", "/api/users")
        assert set(json_payload) == {"id", "hwidDeviceLimit"}
        assert json_payload["id"] == 123
        panel.update(json_payload)

    monkeypatch.setattr(remnawave_api, "_request_for_host", AsyncMock(side_effect=patch))
    return db, key_id, package, panel


def _pay(meta):
    from shop_bot.bot.handlers import process_successful_payment

    return asyncio.run(process_successful_payment(AsyncMock(id=0), {
        "payment_id": "invoice-1", "payment_method": "Balance", **meta,
    }))


def test_quote_rounding_and_eligibility(subscription, monkeypatch):
    db, key, package, panel = subscription
    quote = device_quota.quote(101, key, package)
    assert quote["price"] == 120 and quote["days"] == 15
    assert quote["base"] == 1 and quote["extra"] == 0
    with pytest.raises(ValueError):
        device_quota.quote(102, key, package)
    with pytest.raises(ValueError):
        device_quota.quote(101, key, package + 1)
    row = db.get_key_by_id(key)
    for change in (dict(tag="trial"), dict(description=""), dict(host_name="Другой"),
                   dict(missing_from_server_at="2026-01-01"), dict(remnawave_user_uuid=None)):
        assert not device_quota.card({**row, **change})["packages"]
    device_catalog.update_package(package, host_name=HOST, devices=2, price=100, is_active=True)
    monkeypatch.setattr(device_quota, "_now", lambda: NOW + 15 * DAY - 1)
    assert device_quota.quote(101, key, package)["price"] == 3.33
    monkeypatch.setattr(device_quota, "_now", lambda: NOW + 15 * DAY)
    assert not device_quota.card(row)["packages"]


def test_fulfillment_duplicate_and_early_renewal(subscription, monkeypatch):
    db, key, package, panel = subscription
    db.add_key_lte_boost_bytes(key, 555)
    before = db.get_key_by_id(key)
    lte = db.get_key_lte_state(key)
    meta = device_quota.quote(101, key, package)
    assert _pay(meta) and _pay(meta)
    assert db.check_transaction_exists("invoice-1")
    assert db.get_user(101)["total_spent"] == 120
    assert panel["hwidDeviceLimit"] == 3
    assert remnawave_api._request_for_host.await_count == 1
    assert db.get_key_by_id(key) == before and db.get_key_lte_state(key) == lte
    assert not device_quota.card(before)["packages"]
    assert device_quota.extra_devices(key) == 2
    with pytest.raises(ValueError):
        device_quota.quote(101, key, package)
    # Досрочное продление заново передаёт лимит в панель. До оплаченной даты он включает места.
    monkeypatch.setattr(remnawave_api.rw_repo, "get_squad", lambda h: {"squad_uuid": "base"})
    write = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(remnawave_api, "_write_key_on_host", write)
    asyncio.run(remnawave_api.create_or_update_key_on_host(
        HOST, before["key_email"], days_to_add=30, hwid_device_limit=1, renewal_key_id=key,
    ))
    assert write.await_args.kwargs["hwid_device_limit"] == 3
    db.update_key_fields(key, expire_at_ms=(NOW + 45 * DAY) * 1000)
    monkeypatch.setattr(device_quota, "_now", lambda: NOW + 15 * DAY)
    asyncio.run(device_quota.reconcile())
    asyncio.run(device_quota.reconcile())
    assert remnawave_api._request_for_host.await_count == 2
    assert panel["hwidDeviceLimit"] == 1 and device_quota.extra_devices(key) == 0
    assert device_quota.quote(101, key, package)["price"] == 240
    assert db.get_key_lte_state(key) == lte


@pytest.mark.parametrize("case", ["disabled", "max", "mismatch", "changed_expiry", "rejected"])
def test_unavailable_refunded_once_and_never_issued(subscription, case):
    db, key, package, panel = subscription
    meta = device_quota.quote(101, key, package)
    if case == "disabled":
        device_catalog.update_package(package, host_name=HOST, devices=2, price=240, is_active=False)
    elif case == "max":
        device_catalog.set_host_settings(HOST, default_limit=1, enabled=True, max_total=2)
    elif case == "mismatch":
        panel["hwidDeviceLimit"] = 10
    elif case == "changed_expiry":
        db.update_key_fields(key, expire_at_ms=(NOW + 25 * DAY) * 1000)
    else:
        remnawave_api._request_for_host.side_effect = remnawave_api.RemnawaveAPIError("rejected")
    assert not _pay(meta)
    panel["hwidDeviceLimit"] = 1
    assert not _pay(meta)
    assert db.get_balance(101) == 120
    assert not db.check_transaction_exists("invoice-1")
    assert device_quota.extra_devices(key) == 0
    assert remnawave_api._request_for_host.await_count == int(case == "rejected")


@pytest.mark.parametrize("applied", [True, False])
def test_ambiguous_patch_reconciled_before_refund(subscription, applied, monkeypatch):
    db, key, package, panel = subscription
    meta = device_quota.quote(101, key, package)
    remnawave_api._request_for_host.side_effect = remnawave_api.RemnawaveAmbiguousError("timeout")
    assert not _pay(meta)
    assert db.get_balance(101) == 0
    assert not db.check_transaction_exists("invoice-1")
    assert not device_quota.card(db.get_key_by_id(key))["packages"]
    with pytest.raises(ValueError):
        device_quota.quote(101, key, package)
    if applied:
        panel["hwidDeviceLimit"] = 3
    monkeypatch.setattr(device_quota, "_now", lambda: NOW + 300)
    bot = AsyncMock()
    asyncio.run(device_quota.reconcile(bot))
    asyncio.run(device_quota.reconcile(bot))
    bot.send_message.assert_awaited_once()
    assert ("увеличен" if applied else "возвращены") in bot.send_message.await_args.args[1]
    assert _pay(meta) is applied
    assert db.get_balance(101) == (0 if applied else 120)
    assert device_quota.extra_devices(key) == (2 if applied else 0)
    assert bool(device_quota.card(db.get_key_by_id(key))["packages"]) is not applied
    assert remnawave_api._request_for_host.await_count == 1


def test_two_concurrent_purchases_cannot_exceed_max(subscription):
    from shop_bot.bot.handlers import process_successful_payment

    db, key, package, panel = subscription
    meta = device_quota.quote(101, key, package)

    async def concurrent():
        return await asyncio.gather(*(
            process_successful_payment(AsyncMock(id=0), dict(meta, payment_id=pid, payment_method="Balance"))
            for pid in ("a", "b")
        ))

    assert sorted(asyncio.run(concurrent())) == [False, True]
    assert db.get_balance(101) == 120 and panel["hwidDeviceLimit"] == 3
    with sqlite3.connect(db.DB_FILE) as conn:
        assert conn.execute("SELECT count(*) FROM key_device_addons").fetchone()[0] == 1


def test_new_addon_after_renewal_keeps_separate_expiry(subscription, monkeypatch):
    db, key, package, panel = subscription
    device_catalog.set_host_settings(HOST, default_limit=1, enabled=True, max_total=5)
    first = device_quota.quote(101, key, package)
    assert _pay(first)
    db.update_key_fields(key, expire_at_ms=(NOW + 45 * DAY) * 1000)
    second = device_quota.quote(101, key, package)
    assert second["price"] == 360
    assert _pay(dict(second, payment_id="later"))
    row = db.get_key_by_id(key)
    card = device_quota.card(row)
    assert card["multiple_expiries"] and card["until"] == first["until"]
    assert card["total"] == panel["hwidDeviceLimit"] == 5
    monkeypatch.setattr(device_quota, "_now", lambda: NOW + 15 * DAY)
    asyncio.run(device_quota.reconcile())
    assert panel["hwidDeviceLimit"] == 3
    assert device_quota.card(row)["until"] == second["until"]


def test_cabinet_checkout_through_real_fulfillment(subscription, app_client, monkeypatch):
    from conftest import issue_auth_token
    from shop_bot.bot.user_router import fulfillment

    db, key, package, panel = subscription
    monkeypatch.setattr(fulfillment, "_deliver_to_user", AsyncMock())
    db.add_to_balance(101, 200)
    token = issue_auth_token(101)
    packages = app_client.get("/api/device-packages", params={"key_id": key},
                              headers={"Authorization": "Bearer " + token}).json()["packages"]
    payload = dict(packages[0], key_id=key, token=token, payment_method="pay_balance")
    result = app_client.post("/api/create-device-topup-payment", json=payload).json()
    assert result["paid"] and db.check_transaction_exists(result["payment_id"])
    assert db.get_balance(101) == 80
    assert panel["hwidDeviceLimit"] == 3
    assert not app_client.post("/api/create-device-topup-payment", json=payload).json()["ok"]
    assert db.get_balance(101) == 80
