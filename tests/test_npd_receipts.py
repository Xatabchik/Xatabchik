import re
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import pytest

from shop_bot import npd_worker
from shop_bot.npd_receipts import ensure_np_receipt_outbox


@pytest.fixture
def receipts(temp_db, tmp_path, monkeypatch):
    queue = tmp_path / "outbox.sqlite"
    monkeypatch.setattr(npd_worker, "QUEUE", queue)
    monkeypatch.setattr(npd_worker, "_private_mode", lambda *args: None)
    monkeypatch.setattr(npd_worker, "_settings_lock", nullcontext)
    monkeypatch.setattr(npd_worker, "_deferred", {})
    with sqlite3.connect(queue) as conn:
        ensure_np_receipt_outbox(conn)

    activated = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
    state = {
        "enabled_from": activated.isoformat(),
        "shop_id": "123456",
        "device_id": "test-device",
        "inn": "123456789012",
        "token": "test-token",
    }
    monkeypatch.setattr(npd_worker, "read_state", lambda: state.copy())
    temp_db.update_setting("yookassa_shop_id", state["shop_id"])
    temp_db.update_setting("yookassa_secret_key", "test-secret")

    client = Mock()
    client.profile.return_value = {"inn": state["inn"]}
    client.register_income.return_value = "test-receipt"
    connector = Mock()
    connector.return_value.__enter__ = Mock(return_value=client)
    connector.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(npd_worker, "MoyNalogClient", connector)
    return temp_db, activated, state, client


def _insert_payment(database, created, *, status="paid", **metadata):
    internal_id, provider_id = str(uuid4()), str(uuid4())
    meta = {
        "payment_method": "YooKassa",
        "action": "lte_gb_topup",
        "user_id": 101,
        "payment_id": internal_id,
        "yookassa_payment_id": provider_id,
        **metadata,
    }
    assert database.create_payload_pending(internal_id, 101, 125.5, meta)
    if status == "paid":
        assert database.find_and_complete_pending_transaction(internal_id)
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute(
            "UPDATE pending_transactions SET created_at=? WHERE payment_id=?",
            (created.strftime("%Y-%m-%d %H:%M:%S"), internal_id),
        )
    return internal_id, provider_id


def _provider_payment(payment, created):
    internal_id, provider_id = payment
    return {
        "id": provider_id,
        "status": "succeeded",
        "paid": True,
        "test": False,
        "amount": {"currency": "RUB", "value": "125.50"},
        "refunded_amount": {"currency": "RUB", "value": "0.00"},
        "recipient": {"account_id": "123456"},
        "metadata": {"payment_id": internal_id},
        "created_at": created.isoformat(),
        "captured_at": (created + timedelta(seconds=10)).isoformat(),
    }


def test_worker_uses_target_db_and_registers_a_verified_payment_once(
    receipts, monkeypatch
):
    database, activated, state, client = receipts
    created = activated + timedelta(seconds=1)
    payment = _insert_payment(database, created)
    _insert_payment(database, activated - timedelta(seconds=1))
    _insert_payment(database, created, status="pending")
    _insert_payment(database, created, payment_method="Platega")
    _insert_payment(database, created, yookassa_payment_id="invalid")
    _insert_payment(database, created, factory_bot_id=99)

    fetch = Mock(return_value=_provider_payment(payment, created))
    monkeypatch.setattr(npd_worker, "_fetch_payment", fetch)
    npd_worker.run_npd_cycle(Event())
    npd_worker.run_npd_cycle(Event())

    assert [call.args[1:] for call in fetch.call_args_list] == [
        (state["shop_id"], "test-secret", payment[1]),
        (state["shop_id"], "test-secret", payment[1]),
    ]
    client.register_income.assert_called_once_with(
        "test-token",
        label="Оплата дополнительного LTE-трафика",
        amount_kopecks=12550,
        paid_at=(created + timedelta(seconds=10)).isoformat(),
    )
    assert npd_worker.npd_admin_status()["registered"] == 1


@pytest.mark.parametrize(
    "reason", ["test", "wrong_sum", "wrong_shop", "refund", "old_provider_invoice"]
)
def test_worker_skips_ineligible_provider_payments(receipts, monkeypatch, reason):
    database, activated, _, client = receipts
    created = activated + timedelta(seconds=1)
    payment = _insert_payment(database, created)
    remote = _provider_payment(payment, created)
    if reason == "test":
        remote["test"] = True
    elif reason == "wrong_sum":
        remote["amount"]["value"] = "500.00"
    elif reason == "wrong_shop":
        remote["recipient"]["account_id"] = "987654"
    elif reason == "refund":
        remote["refunded_amount"]["value"] = "1.00"
    else:
        remote["created_at"] = (activated - timedelta(milliseconds=1)).isoformat()
    monkeypatch.setattr(npd_worker, "_fetch_payment", lambda *args: remote)

    npd_worker.run_npd_cycle(Event())

    client.register_income.assert_not_called()
    assert npd_worker.npd_admin_status()["waiting"] == 0


def test_worker_does_not_repeat_an_uncertain_registration(receipts, monkeypatch):
    database, activated, _, client = receipts
    created = activated + timedelta(seconds=1)
    payment = _insert_payment(database, created)
    monkeypatch.setattr(
        npd_worker, "_fetch_payment", lambda *args: _provider_payment(payment, created)
    )
    client.register_income.side_effect = npd_worker.NalogError("timeout")

    npd_worker.run_npd_cycle(Event())
    npd_worker.run_npd_cycle(Event())

    assert client.register_income.call_count == 1
    assert npd_worker.npd_admin_status()["review"] == 1


def test_worker_rechecks_refund_before_sending(receipts, monkeypatch):
    database, activated, _, client = receipts
    created = activated + timedelta(seconds=1)
    payment = _insert_payment(database, created)
    remote = _provider_payment(payment, created)
    refunded = {**remote, "refunded_amount": {"currency": "RUB", "value": "125.50"}}
    fetch = Mock(side_effect=[remote, refunded])
    monkeypatch.setattr(npd_worker, "_fetch_payment", fetch)

    npd_worker.run_npd_cycle(Event())

    assert fetch.call_count == 2
    client.register_income.assert_not_called()
    assert npd_worker.npd_admin_status()["review"] == 1


def test_admin_settings_requires_login_https_origin_and_csrf(temp_db, monkeypatch):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    monkeypatch.setenv("SHOPBOT_NPD_ADMIN_ORIGIN", "https://panel.example:8443")
    monkeypatch.setenv("SHOPBOT_NPD_PROXY_PEER", "172.20.0.1")
    connect = Mock()
    toggle = Mock()
    monkeypatch.setattr(npd_worker, "connect_cabinet", connect)
    monkeypatch.setattr(npd_worker, "set_cabinet_enabled", toggle)
    monkeypatch.setattr(npd_worker, "read_state", lambda: None)
    client = app.test_client()
    base = "http://panel.example"
    path = "/settings/moy-nalog"
    proxy = {"REMOTE_ADDR": "172.20.0.1"}
    headers = {"X-Forwarded-Proto": "https", "Origin": "https://panel.example:8443"}

    with client.session_transaction(base_url=base) as session:
        session["logged_in"] = True
    page = client.get(
        "/settings?tab=moy-nalog",
        base_url=base,
        headers=headers,
        environ_overrides=proxy,
    )
    assert page.status_code == 200
    assert b'href="#moy-nalog"' in page.data
    assert b'action="/settings/moy-nalog"' in page.data
    token = (
        re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
    )
    login = {"action": "login", "inn": "123456789012", "password": "no-live-password"}

    def post(data, request_headers=headers, remote=proxy):
        return client.post(
            path,
            data=data,
            base_url=base,
            headers=request_headers,
            environ_overrides=remote,
        )

    assert post(login).status_code == 400
    assert (
        post(
            login | {"csrf_token": token}, remote={"REMOTE_ADDR": "198.51.100.10"}
        ).status_code
        == 403
    )
    assert (
        post(
            login | {"csrf_token": token}, headers | {"Origin": "https://panel.example"}
        ).status_code
        == 403
    )
    connect.assert_not_called()

    result = post(login | {"csrf_token": token})
    assert result.status_code == 303
    assert result.location == "/settings?tab=moy-nalog#moy-nalog"
    assert b"no-live-password" not in result.data
    connect.assert_called_once_with(login["inn"], login["password"])
    assert post({"action": "enable", "csrf_token": token}).status_code == 303
    toggle.assert_not_called()
    assert (
        post({"action": "enable", "csrf_token": token, "confirm": "on"}).status_code
        == 303
    )
    toggle.assert_called_once_with(True)
    monkeypatch.delenv("SHOPBOT_NPD_ADMIN_ORIGIN")
    assert (
        post(
            {"action": "pause", "csrf_token": token},
            headers | {"Host": "panel.example:8443"},
        ).status_code
        == 303
    )
    assert toggle.call_args.args == (False,)

    with client.session_transaction(base_url=base) as session:
        session.pop("logged_in")
    assert post(login | {"csrf_token": token}).status_code == 302
    assert connect.call_count == 1
