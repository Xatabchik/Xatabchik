"""Кабинет и Mini App: серверный расчёт докупки, общая оплата с LTE."""
import json
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from conftest import insert_user, issue_auth_token
from shop_bot.data_manager import device_catalog, device_quota


OWNER = 97201
HOST = "До 100 устройств"
NOW = 1_900_000_000
LIST = "/api/device-packages"
PAY = "/api/create-device-topup-payment"


@pytest.fixture()
def order(temp_db, monkeypatch):
    db = temp_db
    monkeypatch.setattr(device_quota, "_now", lambda: NOW)
    insert_user(db.DB_FILE, OWNER, balance=500, referral_balance=500)
    db.create_host(HOST, "https://panel.example", "", "", 0)
    device_catalog.set_host_settings(HOST, enabled=True, max_total=102)
    db.create_plan(HOST, "Месяц", 1, 200, hwid_device_limit=100, lte_limit_bytes=10 * 1024**3)
    plan = db.get_plans_for_host(HOST)[0]["plan_id"]
    pkg = device_catalog.create_package(host_name=HOST, devices=2, price=149)
    key = db.add_new_key(
        OWNER, HOST, "device-user", "devices@example.com", (NOW + 15 * 86400) * 1000,
        description=json.dumps({"plan_id": plan}), tag="paid",
    )
    meta = device_quota.quote(OWNER, key, pkg)
    assert meta["price"] == 74.50
    fields = ("key_id", "package_id", "price", "devices", "until", "expires_at")
    return dict(token=issue_auth_token(OWNER), payment_method="pay_balance",
                **{name: meta[name] for name in fields})


def test_card_limit_breakdown_eligibility_and_lte(temp_db, order, monkeypatch):
    from shop_bot.webapp import handlers

    temp_db.add_host_squad(HOST, "lte-1", "lte", "LTE")
    key = dict(temp_db.get_key_by_id(order["key_id"]), used_ips=3)
    for render in (handlers._get_profile_keys_html, handlers._get_setup_keys_html):
        html = render([key])
        assert 'data-key-action="device-topup"' in html and "Докупить устройства" in html
        assert "3 / 100" in html and "Докуплено" not in html
        assert "Докупить устройства" not in render([dict(key, hwidDeviceLimit=99)])
        assert "Докупить устройства" not in render([dict(key, tag="trial")])
    assert "Докупить LTE" in handlers._get_key_card_html(key)

    quota = dict(base=100, extra=2, total=102, until=order["until"], packages=[])
    monkeypatch.setattr(device_quota, "card", lambda key: quota)
    html = handlers._get_key_card_html(key)
    assert "3 / 102" in html
    assert f"По тарифу: 100 · Докуплено: +2 до {order['until']}" in html
    assert "Докупить устройства" not in html and "Докупить LTE" in html
    quota["multiple_expiries"] = True
    assert f"Ближайшее окончание: {order['until']}" in handlers._get_key_card_html(key)


def test_live_state_hides_topup_on_panel_mismatch(app_client, order, monkeypatch):
    from shop_bot.modules import remnawave_api

    user = {"hwidDeviceLimit": 105, "uuid": "device-user"}
    monkeypatch.setattr(remnawave_api, "get_key_details_from_host", AsyncMock(return_value={"user": user}))
    monkeypatch.setattr(remnawave_api, "get_user_by_uuid", AsyncMock(return_value={}))
    monkeypatch.setattr(remnawave_api, "get_hwid_devices_for_user", AsyncMock(return_value={"total": 4}))
    state = app_client.post("/api/keys/live-state", json={"token": order["token"]}).json()["keys"][0]
    assert state["hwid_info"] == "4 / 105"
    assert state["show_device_topup"] is False


def test_packages_and_payment_only_for_owner(temp_db, app_client, order):
    params = {"key_id": order["key_id"]}
    assert app_client.get(LIST, params=params).status_code == 401
    assert app_client.post(PAY, json=dict(order, token="bad")).status_code == 401
    insert_user(temp_db.DB_FILE, OWNER + 1, username="foreign", balance=500)
    other = issue_auth_token(OWNER + 1)
    assert not app_client.get(LIST, params=params, headers={"Authorization": f"Bearer {other}"}).json()["ok"]
    assert not app_client.post(PAY, json=dict(order, token=other, user_id=OWNER)).json()["ok"]
    assert not app_client.post(PAY, json=dict(order, package_id=-1)).json()["ok"]
    assert temp_db.get_user(OWNER + 1)["balance"] == 500
    assert temp_db.get_user(OWNER)["balance"] == 500
    data = app_client.get(LIST, params=params, headers={"Authorization": "Bearer " + order["token"]}).json()
    assert data["ok"] and data["total"] == 100
    assert data["packages"] == device_quota.card(temp_db.get_key_by_id(order["key_id"]))["packages"]


@pytest.mark.parametrize("change", ["price", "expiry", "devices"])
def test_requote_before_deducting_or_creating_invoice(temp_db, app_client, order, monkeypatch, change):
    from shop_bot.webapp import handlers

    if change == "expiry":
        # Даже сдвиг на секунду, не видимый в строке до минут, меняет условия.
        temp_db.update_key_fields(order["key_id"], expire_at_ms=(order["expires_at"] - 1) * 1000)
    else:
        device_catalog.update_package(
            order["package_id"], host_name=HOST, is_active=True,
            price=150 if change == "price" else 149, devices=1 if change == "devices" else 2,
        )
    pending = Mock()
    monkeypatch.setattr(handlers, "_create_payload_pending_or_error", pending)
    for method in ("pay_balance", "pay_yookassa"):
        result = app_client.post(PAY, json=dict(order, payment_method=method)).json()
        assert not result["ok"] and result["requote"]
    pending.assert_not_called()
    assert temp_db.get_user(OWNER)["balance"] == 500


@pytest.mark.parametrize("wallet,method", [("balance", "Balance"), ("referral_balance", "ReferralBalance")])
def test_balance_metadata_and_uncertain_result(temp_db, app_client, order, monkeypatch, wallet, method):
    from shop_bot.webapp import handlers

    process = AsyncMock(side_effect=[True, False])
    monkeypatch.setattr(handlers, "process_successful_payment", process)
    order.update(payment_method=f"pay_{wallet}", user_id=1, action="extend", days=1, plan_id=999, base=1)
    paid = app_client.post(PAY, json=order).json()
    assert paid["ok"] and paid["paid"]
    quote = device_quota.quote(OWNER, order["key_id"], order["package_id"])
    assert process.await_args.args[1] == dict(quote, payment_id=paid["payment_id"], payment_method=method)
    assert temp_db.get_user(OWNER)[wallet] == 425.50
    failed = app_client.post(PAY, json=order).json()
    assert not failed["ok"] and "Не удалось подтвердить увеличение лимита" in failed["error"]
    # Результат может быть на сверке. Возвратом распоряжается только обработчик выдачи.
    assert temp_db.get_user(OWNER)[wallet] == 351


def test_device_yookassa_pending_and_receipt(temp_db, app_client, order, monkeypatch):
    from shop_bot.webapp import handlers

    for setting, value in {"yookassa_shop_id": "shop", "yookassa_secret_key": "secret",
                           "receipt_email": "receipt@example.com"}.items():
        temp_db.update_setting(setting, value)
    provider = Mock()
    provider.create.return_value = SimpleNamespace(
        id="provider-id", confirmation=SimpleNamespace(confirmation_url="https://pay.example"),
    )
    monkeypatch.setattr(handlers, "YookassaPayment", provider)
    monkeypatch.setattr(handlers, "_send_telegram_message", AsyncMock())
    data = app_client.post(PAY, json=dict(order, payment_method="pay_yookassa")).json()
    assert data["ok"] and data["payment_url"] == "https://pay.example"
    pid = data["payment_id"]
    quote = device_quota.quote(OWNER, order["key_id"], order["package_id"])
    assert temp_db.get_pending_metadata(pid) == dict(
        quote, payment_id=pid, payment_method="YooKassa", yookassa_payment_id="provider-id",
        yookassa_shop_id="shop", receipt=True,
    )
    item = provider.create.call_args.args[0]["receipt"]["items"][0]
    assert item["amount"] == {"value": "74.50", "currency": "RUB"}
    assert order["until"] in item["description"] and "LTE" not in item["description"]


def test_device_checkout_updates_quota_and_payment_result(temp_db, app_client, order, monkeypatch):
    from shop_bot.modules import remnawave_api
    from shop_bot.webapp import handlers

    panel = {"id": 42, "hwidDeviceLimit": 100}
    monkeypatch.setattr(remnawave_api, "lookup_panel_user", AsyncMock(return_value=panel))
    update = AsyncMock()
    monkeypatch.setattr(remnawave_api, "update_user_device_limit", update)
    monkeypatch.setattr(handlers, "Bot", Mock(return_value=AsyncMock(id=0)))
    temp_db.add_key_lte_boost_bytes(order["key_id"], 1024**3)
    before = temp_db.get_key_lte_state(order["key_id"])
    data = app_client.post(PAY, json=order).json()
    assert data["paid"]
    update.assert_awaited_once_with(HOST, panel, 102)
    check = {"payment_id": data["payment_id"], "token": order["token"]}
    assert app_client.post("/api/check-payment", json=check).json()["paid"]
    result = app_client.post("/api/payment/result", json=check).json()
    assert result["ready"] and result["action"] == "device_topup"
    html = handlers._get_key_card_html(temp_db.get_key_by_id(order["key_id"]))
    assert "Докупить устройства" not in html and f"Докуплено: +2 до {order['until']}" in html
    assert temp_db.get_key_lte_state(order["key_id"]) == before


def test_shared_checkout_accepts_lte_none(temp_db, app_client, order, monkeypatch):
    from shop_bot.webapp import handlers

    temp_db.add_host_squad(HOST, "lte-1", "lte", "LTE")
    plan = temp_db.get_plans_for_host(HOST)[0]["plan_id"]
    pkg = temp_db.create_traffic_package(plan, 5.0, 149.0, pool="lte")
    monkeypatch.setattr(handlers, "process_successful_payment", AsyncMock(return_value=None))
    data = app_client.post("/api/create-lte-topup-payment", json=dict(order, package_id=pkg)).json()
    assert data["ok"] and data["paid"]
    assert temp_db.get_user(OWNER)["balance"] == 351


def test_mini_app_stars_use_device_pre_checkout(temp_db, app_client, order, monkeypatch):
    from conftest import make_telegram_init_data
    from shop_bot.webapp import handlers

    temp_db.update_setting("stars_enabled", "true")
    temp_db.update_setting("stars_per_rub", "2")
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(handlers, "_send_invoice_stars", send)
    order.update(payment_method="pay_stars", init_data=make_telegram_init_data(OWNER))
    response = app_client.post(PAY, json=order).json()
    assert response["ok"] and response["payment_id"].startswith("device:")
    assert send.await_args.args[-2:] == (response["payment_id"], 149)
    assert temp_db.get_pending_metadata(response["payment_id"])["stars_amount"] == 149
    send.return_value = False
    assert not app_client.post(PAY, json=order).json()["ok"]


@pytest.mark.skipif(not shutil.which("node"), reason="требуется node")
def test_device_package_confirmation_and_payment_in_node():
    script = r"""
const assert = require('node:assert/strict');
const src = require('fs').readFileSync('src/shop_bot/webapp/static/js/app.js', 'utf8');
const nodes = {};
const document = {getElementById(id) {
    return nodes[id] ||= {style: {}, classList: {add(){}, remove(){}, toggle(c,v){ this[c] = v; }}};
}};
const pkg = {package_id: 17, devices: 2, until: '01.01.2030 12:30 МСК', expires_at: 1893490200, price: 74.5, days: 15};
const window = {getAuthToken: () => 'token', getTgInitData: () => '', apiFetch: async url => {
    assert.equal(url, '/api/device-packages?key_id=9');
    return {json: async () => ({ok: true, total: 3, packages: [pkg]})};
}};
let currentPaymentData, selectedMethod, activePaymentUrl, sent, step, stored;
const RENDERED_USER_ID = 123, localStorage = {getItem: () => stored};
const requestAnimationFrame = fn => fn(), changePaymentStep = s => step = s;
const getSubscriptionEndDate = () => '', escapeHtmlAttr = String, showNotification = () => {};
const fetch = async (url, opts) => {
    sent = {url, body: JSON.parse(opts.body)};
    return {json: async () => ({ok: false, requote: true})};
};
eval(src.slice(src.indexOf('let packageState ='), src.indexOf('function _isPlategaMethodId'))
    + src.slice(src.indexOf('function restorePendingPayment()'), src.indexOf('function toggleSettingsMenu('))
    + `(async () => {
        await openDeviceTopup(9);
        assert.match(nodes['lte-packages-list'].innerHTML, /\\+2 устройства/);
        assert.match(nodes['lte-packages-list'].innerHTML, /74,50 ₽/);
        assert.match(nodes['lte-packages-info'].textContent, /Лимит LTE не изменится/);
        await pickTopupPackage(pkg, packageState);
        assert.equal(step, 'confirm');
        assert.equal(nodes['confirm-promo-wrap'].classList.hidden, true);
        assert.ok(nodes['confirm-plan-details'].textContent.includes(pkg.until));
        assert.match(nodes['confirm-plan-details'].textContent, /Без автопродления/);
        stored = JSON.stringify({planId: null, paymentId: 'old', packageKey: currentPaymentData.packageKey});
        await pickTopupPackage({...pkg, expires_at: pkg.expires_at + 1}, packageState);
        assert.equal(activePaymentUrl, null);
        stored = null;
        await pickTopupPackage(pkg, packageState);
        selectedMethod = {id: 'pay_balance'};
        await processPayment();
        assert.equal(sent.url, '/api/create-device-topup-payment');
        assert.deepEqual(sent.body, {token: 'token', init_data: '', payment_method: 'pay_balance', key_id: 9,
            package_id: 17, devices: 2, price: 74.5, expires_at: pkg.expires_at, until: pkg.until});
        assert.equal(step, 'lte-packages');
    })()`);
"""
    subprocess.run(["node", "-e", script], check=True, timeout=10)
