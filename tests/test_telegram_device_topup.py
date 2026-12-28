"""Покупка устройств через реальные фильтры aiogram, FSM и временную SQLite."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendInvoice, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, PreCheckoutQuery, SuccessfulPayment, Update, User

from conftest import FAKE_BOT_TOKEN, insert_user
from shop_bot.data_manager import device_catalog, device_quota
from shop_bot.modules import remnawave_api

OWNER = 7521
OTHER = 7522
NOW = 1_800_000_000
EXPIRY = NOW + 15 * 86400
HOST = "Host"


def _buttons(screen):
    return {b.callback_data: b.text for row in screen.reply_markup.inline_keyboard for b in row}


def _pay(screen, method="balance"):
    return next(data for data in _buttons(screen) if data and data.startswith(f"device_pay_{method}:"))


@pytest.fixture
def ui(temp_db, monkeypatch):
    from shop_bot.bot import handlers

    db = temp_db
    monkeypatch.setattr(device_quota, "_now", lambda: NOW)
    insert_user(db.DB_FILE, OWNER, balance=500, referral_balance=300)
    insert_user(db.DB_FILE, OTHER, username="other", balance=500)
    db.create_host(HOST, "https://panel.example", "", "", 0)
    db.create_plan(HOST, "Месяц", 1, 300, hwid_device_limit=3, lte_limit_bytes=10 * 1024**3)
    plan = db.get_plans_for_host(HOST)[0]["plan_id"]
    db.add_host_squad(HOST, "lte", "lte", "Белые списки")
    lte = db.create_traffic_package(plan, 5, 120, pool="lte")
    device_catalog.set_host_settings(HOST, enabled=True, max_total=8)
    package = device_catalog.create_package(host_name=HOST, devices=2, price=99)
    key = db.add_new_key(
        OWNER, HOST, "13", "key@example.com", EXPIRY * 1000,
        description=json.dumps({"plan_id": plan}), subscription_url="https://example.com/sub",
    )
    panel = {"hwidDeviceLimit": 3, "hwidDeviceCount": 2}
    details = {"connection_string": "https://example.com/sub", "user": panel}
    monkeypatch.setattr(remnawave_api, "get_key_details_from_host", AsyncMock(return_value=details))
    fulfill = AsyncMock(return_value=True)
    monkeypatch.setattr(handlers, "process_successful_payment", fulfill)
    dp = Dispatcher()
    dp.include_router(handlers.get_user_router())
    session = AsyncMock(return_value=True)
    bot = Bot(token=FAKE_BOT_TOKEN, session=session)

    def send(data, uid=OWNER):
        session.reset_mock()
        sender = User(id=uid, first_name="Test", is_bot=False)
        msg = Message(message_id=10, date=datetime.now(timezone.utc), chat=Chat(id=uid, type="private"))
        cb = CallbackQuery(id="cb", from_user=sender, chat_instance="test", message=msg, data=data)
        asyncio.run(dp.feed_update(bot, Update(update_id=1, callback_query=cb)))
        return session.await_args.args[1] if session.await_args else None

    def pre_checkout(invoice, uid=OWNER):
        query = PreCheckoutQuery(
            id="pc", from_user=User(id=uid, first_name="Test", is_bot=False),
            currency="XTR", total_amount=invoice.prices[0].amount, invoice_payload=invoice.payload,
        )
        asyncio.run(dp.feed_update(bot, Update(update_id=2, pre_checkout_query=query)))
        return session.await_args.args[1]

    def paid(invoice):
        msg = Message(
            message_id=11, date=datetime.now(timezone.utc), chat=Chat(id=OWNER, type="private"),
            from_user=User(id=OWNER, first_name="Test", is_bot=False),
            successful_payment=SuccessfulPayment(
                currency="XTR", total_amount=invoice.prices[0].amount, invoice_payload=invoice.payload,
                telegram_payment_charge_id="charge", provider_payment_charge_id="",
            ),
        )
        asyncio.run(dp.feed_update(bot, Update(update_id=3, message=msg)))

    return SimpleNamespace(
        key=key, package=package, pick=f"device_pick_{key}_{package}", lte_pick=f"lte_gb_pick_{key}_{lte}",
        panel=panel, send=send, pre_checkout=pre_checkout, paid=paid,
        fulfill=fulfill, quote=device_quota.quote(OWNER, key, package),
    )


def test_card_and_confirmation_show_prorated_total_and_keep_custom_traffic_label(ui, monkeypatch):
    card = ui.send(f"show_key_{ui.key}")
    assert isinstance(card, EditMessageText)
    assert "2 / 3" in card.text and "3 по тарифу" in card.text and "+0" not in card.text
    assert "Белые списки" in card.text
    assert "Докупить Белые списки" in _buttons(card)[f"lte_gb_start_{ui.key}"]
    start = f"device_start_{ui.key}"
    assert "Докупить устройства" in _buttons(card)[start]
    packages = ui.send(start)
    assert "49.50 ₽" in _buttons(packages)[ui.pick]
    assert f"show_key_{ui.key}" in _buttons(packages)
    confirmation = ui.send(ui.pick)
    assert "3 → 5" in confirmation.text and "49.50 ₽" in confirmation.text
    assert ui.quote["until"] in confirmation.text and confirmation.text.count("МСК") == 1
    assert "Трафик не изменится" in confirmation.text and "LTE" not in confirmation.text
    assert "не продлеваются автоматически" in confirmation.text
    assert start in _buttons(confirmation)
    assert all(len(data.encode()) <= 64 for data in _buttons(confirmation))

    quota = dict(base=3, extra=2, total=5, until=ui.quote["until"], packages=[])
    monkeypatch.setattr(device_quota, "card", lambda key: quota)
    ui.panel["hwidDeviceLimit"] = 5
    refreshed = ui.send(f"cancel_rename_key_{ui.key}")
    assert "2 / 5" in refreshed.text and "3 по тарифу +2" in refreshed.text
    assert f"до {ui.quote['until']}" in refreshed.text and start not in _buttons(refreshed)
    quota["multiple_expiries"] = True
    refreshed = ui.send(f"show_key_{ui.key}")
    assert f"ближайшее окончание {ui.quote['until']}" in refreshed.text


@pytest.mark.parametrize("limit", [100, 0])
def test_panel_limit_wins_and_hides_offer_on_mismatch(ui, limit):
    ui.panel["hwidDeviceLimit"] = str(limit)
    card = ui.send(f"show_key_{ui.key}")
    assert f"2 / {limit or '∞'}" in card.text
    assert f"Лимит устройств:</b> {limit or '∞'}" in card.text
    assert f"device_start_{ui.key}" not in _buttons(card)


def test_owner_only_stale_buttons_and_cross_flow_callbacks(ui, temp_db):
    for data in (f"device_start_{ui.key}", ui.pick):
        assert ui.send(data, OTHER).show_alert
    old = _pay(ui.send(ui.pick))
    current = _pay(ui.send(ui.pick))
    assert ui.send(old).show_alert
    ui.send(current, OTHER)
    ui.send("ltegb_pay_balance")
    ui.send(ui.lte_pick)
    ui.send(current)
    ui.fulfill.assert_not_awaited()
    assert temp_db.get_balance(OWNER) == temp_db.get_balance(OTHER) == 500


@pytest.mark.parametrize("change", ["price", "expires_at", "disabled", "owner"])
def test_checkout_requotes_before_debit_or_invoice(ui, temp_db, change):
    temp_db.update_setting("stars_enabled", "true")
    temp_db.update_setting("stars_per_rub", "1")
    button = _pay(ui.send(ui.pick), "stars" if change == "price" else "balance")
    if change == "expires_at":
        # Время изменилось на секунду, отображаемая дата и цена прежние.
        temp_db.update_key_fields(ui.key, expire_at_ms=(EXPIRY - 1) * 1000)
    elif change == "owner":
        temp_db.update_key_fields(ui.key, user_id=OTHER)
    else:
        device_catalog.update_package(
            ui.package, host_name=HOST, devices=2, price=100, is_active=change != "disabled",
        )
    error = ui.send(button)
    assert isinstance(error, EditMessageText) and "❌" in error.text
    assert temp_db.get_latest_pending_for_user(OWNER) is None
    assert temp_db.get_balance(OWNER) == 500
    ui.fulfill.assert_not_awaited()


@pytest.mark.parametrize("referral", [True, False])
def test_balance_metadata_and_failed_delivery_does_not_refund_twice(ui, temp_db, referral):
    ui.fulfill.return_value = False
    button = _pay(ui.send(ui.pick), "referral_balance" if referral else "balance")
    result = ui.send(button)
    assert isinstance(result, SendMessage) and "не подтверждено" in result.text
    metadata = ui.fulfill.await_args.args[1]
    assert ui.quote.items() <= metadata.items()
    assert metadata["payment_method"] == ("ReferralBalance" if referral else "Balance")
    assert metadata["payment_id"].startswith(f"{'referral_' if referral else ''}balance:{OWNER}:")
    ui.send(button)
    ui.fulfill.assert_awaited_once()
    assert temp_db.get_balance(OWNER) == (500 if referral else 450.50)
    assert temp_db.get_referral_balance(OWNER) == (250.50 if referral else 300)


@pytest.mark.parametrize("method", ["balance", "referral_balance"])
def test_lte_none_still_means_success(ui, method):
    ui.fulfill.return_value = None
    button = f"ltegb_pay_{method}"
    assert button in _buttons(ui.send(ui.lte_pick))
    result = ui.send(button)
    assert isinstance(result, AnswerCallbackQuery) and not result.show_alert
    metadata = ui.fulfill.await_args.args[1]
    assert metadata["action"] == "lte_gb_topup" and metadata["price"] == 120
    assert metadata["size_gb"] == 5 and "devices" not in metadata


@pytest.mark.parametrize("provider", ["CryptoBot", "Heleket"])
def test_crypto_invoice_persists_entire_quote_with_actual_provider_id(ui, temp_db, monkeypatch, provider):
    from shop_bot.bot.user_router import payment_providers

    crypto = provider == "CryptoBot"
    if crypto:
        temp_db.update_setting("cryptobot_token", "test")
    else:
        temp_db.update_setting("heleket_merchant_id", "test")
        temp_db.update_setting("heleket_api_key", "test")
    session = MagicMock()
    post = MagicMock()
    session.return_value.__aenter__.return_value.post = post
    response = post.return_value.__aenter__.return_value
    response.status = 200
    response.json = AsyncMock(return_value={
        "ok": True, "state": 0,
        "result": {"invoice_id": 31, "bot_invoice_url": "https://pay.example",
                   "url": "https://pay.example", "uuid": "test-uuid"},
    })
    monkeypatch.setattr(payment_providers.aiohttp, "ClientSession", session)
    result = ui.send(_pay(ui.send(ui.pick), provider.lower()))
    assert isinstance(result, EditMessageText) and "для оплаты" in result.text
    body = post.call_args.kwargs["json"]
    pending = temp_db.get_pending_metadata(body["payload" if crypto else "order_id"])
    assert ui.quote.items() <= pending.items()
    assert pending["payment_method"] == provider
    assert pending["cryptobot_invoice_id" if crypto else "heleket_uuid"] == ("31" if crypto else "test-uuid")
    assert body["amount"] == "49.50"


def test_stars_invoice_persists_quote(ui, temp_db):
    temp_db.update_setting("stars_enabled", "true")
    temp_db.update_setting("stars_per_rub", "2")
    invoice = ui.send(_pay(ui.send(ui.pick), "stars"))
    assert isinstance(invoice, SendInvoice) and invoice.prices[0].amount == 99
    assert "устройств" in invoice.title and "LTE" not in invoice.description
    pending = temp_db.get_pending_metadata(invoice.payload)
    assert ui.quote.items() <= pending.items()
    assert pending["payment_method"] == "Telegram Stars"
    assert ui.pre_checkout(invoice, OTHER).ok is False
    assert ui.pre_checkout(invoice).ok is True
    temp_db.update_key_fields(ui.key, expire_at_ms=(EXPIRY - 1) * 1000)
    assert ui.pre_checkout(invoice).ok is False


def test_duplicate_device_stars_update_cannot_pay_another_invoice(ui, temp_db):
    temp_db.update_setting("stars_enabled", "true")
    temp_db.update_setting("stars_per_rub", "2")
    invoice = ui.send(_pay(ui.send(ui.pick), "stars"))
    ui.paid(invoice)
    ui.fulfill.assert_awaited_once()
    assert ui.fulfill.await_args.args[1]["action"] == "device_topup"
    another = ui.send(_pay(ui.send(ui.pick), "stars"))
    ui.paid(invoice)
    ui.fulfill.assert_awaited_once()
    assert ui.pre_checkout(another).ok is True


def test_yookassa_device_receipt_and_pending(ui, temp_db, monkeypatch):
    from shop_bot.bot.user_router import lte_topup

    for key, value in {
        "yookassa_shop_id": "shop", "yookassa_secret_key": "test", "receipt_email": "shop@example.com",
    }.items():
        temp_db.update_setting(key, value)
    payment = MagicMock()
    payment.create.return_value = SimpleNamespace(
        id="provider", confirmation=SimpleNamespace(confirmation_url="https://pay.example"),
    )
    monkeypatch.setattr(lte_topup, "Payment", payment)
    monkeypatch.setattr(lte_topup, "Configuration", SimpleNamespace())
    ui.send(_pay(ui.send(ui.pick), "yookassa"))
    body = payment.create.call_args.args[0]
    assert body["amount"]["value"] == "49.50"
    item = body["receipt"]["items"][0]
    assert "устройства" in item["description"] and item["amount"] == body["amount"]
    pending = temp_db.get_pending_metadata(body["metadata"]["payment_id"])
    assert ui.quote.items() <= pending.items()
    assert pending["payment_method"] == "YooKassa" and pending["yookassa_payment_id"] == "provider"


@pytest.mark.parametrize("provider", ["Platega", "RollyPay", "YooMoney"])
def test_payment_links_preserve_device_quote(ui, temp_db, monkeypatch, provider):
    from shop_bot.bot import handlers

    method = provider.lower()
    for key, value in {
        "platega_merchant_id": "shop", "platega_secret": "test",
        "rollypay_api_key": "test", "rollypay_signing_secret": "test",
        "yoomoney_enabled": "true", "yoomoney_wallet": "410012345678", "yoomoney_secret": "test",
    }.items():
        temp_db.update_setting(key, value)
    if provider != "YooMoney":
        link = AsyncMock(return_value=("https://pay.example", "provider-id"))
        monkeypatch.setattr(handlers, f"_create_{method}_payment_link", link)
    result = ui.send(_pay(ui.send(ui.pick), method))
    assert isinstance(result, EditMessageText)
    check = next(data for data in _buttons(result) if data and data.startswith("check_"))
    pending = temp_db.get_pending_metadata(check.split(":")[1])
    assert ui.quote.items() <= pending.items() and pending["payment_method"] == provider
    if provider != "YooMoney":
        assert "provider-id" in pending.values()
        assert "устройства" in link.await_args.kwargs["description"]
