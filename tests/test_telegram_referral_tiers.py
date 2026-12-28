"""Настоящие фильтры, FSM и SQLite; вместо Telegram записываем запросы бота."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.methods import AnswerCallbackQuery, EditMessageText, GetMe, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from conftest import FAKE_BOT_TOKEN, insert_user

UID = 90123456


def _actions(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


@pytest.fixture
def send(temp_db):
    from shop_bot.bot.admin_router import referral as admin
    from shop_bot.bot.user_router import referral as user

    insert_user(temp_db.DB_FILE, UID, referral_balance=100)
    temp_db.update_setting("admin_telegram_id", str(UID))
    router = Router()
    admin.register_referral(router)
    user.register_referral(router)
    dp = Dispatcher()
    dp.include_router(router)
    requests = []

    def record(bot, method, **kwargs):
        requests.append(method)
        if isinstance(method, GetMe):
            return User(id=123456, first_name="Shop", username="TestVpnBot", is_bot=True)
        return True

    bot = Bot(token=FAKE_BOT_TOKEN, session=AsyncMock(side_effect=record))

    def dispatch(callback=None, *, text=None, uid=UID, group=False, edited=False):
        requests.clear()
        sender = User(id=uid, first_name="Test", is_bot=False)
        msg = Message(
            message_id=1, date=datetime.now(timezone.utc), text=text, from_user=sender,
            chat=Chat(id=-10 if group else uid, type="group" if group else "private"),
        )
        if callback:
            cb = CallbackQuery(id="cb", from_user=sender, chat_instance="test", message=msg, data=callback)
            update = Update(update_id=1, callback_query=cb)
        else:
            update = Update(update_id=1, message=msg)
        asyncio.run(dp.feed_update(bot, update))
        if edited:
            return next(r for r in reversed(requests) if isinstance(r, EditMessageText))
        return next(r for r in reversed(requests) if isinstance(r, (EditMessageText, SendMessage, AnswerCallbackQuery)))

    return dispatch


def test_tier_progress_grace_personal_rate_and_levels(send, temp_db, monkeypatch):
    from shop_bot.data_manager import referral_tiers as tiers

    levels = [
        dict(id=n + 1, name=f"Клуб <{n}>", emoji="🎖", threshold=n * 10, percentage=n + 1)
        for n in range(52)
    ]
    info = dict(
        tiers.summary(UID), mode="tiered", levels=levels, level=levels[1], next_level=levels[2],
        total_count=15, active_count=8, override=0.0, percentage=0.0, grace_until="2026-12-31 23:15:00",
    )
    monkeypatch.setattr(tiers, "summary", lambda uid: info)
    temp_db.update_setting("referral_reward_type", "fixed_purchase")
    temp_db.update_setting("enable_referral_days_bonus", "true")
    temp_db.update_setting("referral_withdraw_enabled", "true")
    result = send("show_referral_program")
    assert "Клуб &lt;1&gt;" in result.text and "01.01.2027 02:15 МСК" in result.text
    assert "████░░░░░░" in result.text and "8/20" in result.text and "ещё 12" in result.text
    assert "Неактивных: <b>7" in result.text and "0% от покупок (персональная" in result.text
    assert "+1 день" not in result.text and "50 ₽" not in result.text
    assert {"referral_levels:1", "referral_history:1", "referral_invitees:1",
            "referral_transfer_start", "referral_withdraw_start"} <= set(_actions(result.reply_markup))
    assert "https://t.me/TestVpnBot?start=ref_" in result.text
    first = send("referral_levels:1")
    assert len(first.text) < 4096 and "referral_levels:2" in _actions(first.reply_markup)
    last = send("referral_levels:6")
    assert "Клуб &lt;51&gt;" in last.text and "referral_levels:5" in _actions(last.reply_markup)
    assert "referral_levels:7" not in _actions(last.reply_markup)


def test_paginated_details_and_ranking_do_not_disclose_user_data(send, temp_db, monkeypatch):
    from shop_bot.data_manager import referral_tiers as tiers

    temp_db.update_setting("referral_mode", "tiered")
    private = dict(username="other", telegram_id=812345678, email="other@example.org")
    for n in range(11):
        insert_user(temp_db.DB_FILE, private["telegram_id"] + n, private["username"], referred_by=UID,
                    registration_date="2026-10-31 22:50:00")
    first = send("referral_invitees:1")
    assert "№ 11 · 01.11.2026" in first.text and "referral_invitees:2" in _actions(first.reply_markup)
    second = send("referral_invitees:2")
    assert "№ 1 ·" in second.text and "referral_invitees:1" in _actions(second.reply_markup)
    assert "referral_invitees:3" not in _actions(second.reply_markup)
    assert "Операций пока нет" in send("referral_history:1").text

    def history(uid, page, limit):
        assert (uid, page, limit) == (UID, 2, 10)
        item = dict(private, created_at="2026-01-01 18:00:00", kind="topup", amount=15,
                    title="Пополнение баланса рефералом", status_label="Выполнено", processed_at=None,
                    base_amount=100, percentage=15, level_name="A&B")
        return dict(page=2, has_more=True, items=[item, dict(item, percentage=None, base_amount=None, level_name=None)])

    monkeypatch.setattr(tiers, "history", history)
    details = send("referral_history:2")
    assert "Пополнение баланса рефералом · 100.00 ₽ · 15% · A&amp;B" in details.text
    assert "21:00 МСК" in details.text and "None" not in details.text
    assert {"referral_history:1", "referral_history:3"} <= set(_actions(details.reply_markup))
    monkeypatch.setattr(tiers, "ranking", lambda uid: dict(
        rank=12, count=3, top=[dict(private, name="А*** & Б***", count=7)],
    ))
    rating = send("show_referral_top")
    assert "А*** &amp; Б***" in rating.text and "Ваше место: <b>12" in rating.text
    for screen in (first, second, details, rating):
        assert all(str(value) not in screen.text for value in [UID, *private.values()])
        assert "show_referral_program" in _actions(screen.reply_markup)
    assert send("referral_history:1", group=True).show_alert


def test_history_shows_confirmed_payout_and_transfer(send, temp_db):
    temp_db.update_setting("referral_mode", "tiered")
    temp_db.update_setting("referral_withdraw_enabled", "true")
    temp_db.update_setting("referral_withdraw_sbp_enabled", "true")
    temp_db.update_setting("minimum_withdrawal", "100")
    assert temp_db.adjust_user_referral_balance(UID, 150)
    ok, msg, method = temp_db.add_referral_payout_method(UID, "sbp", "+79001234567", bank_name="Сбер")
    assert ok, msg
    ok, msg, wid = temp_db.create_referral_withdrawal_request(UID, 100, method)
    assert ok, msg
    assert temp_db.update_referral_withdrawal_request_status(wid, "paid")[0]
    send("referral_transfer_start")
    assert "Переведено" in send(text="25").text
    text = send("referral_history:1").text
    assert "История операций" in text and "Начисление администратором" in text
    assert "Перевод на основной баланс" in text and "-25.00 ₽" in text
    assert f"Вывод · СБП · №{wid}" in text and "Выплачено" in text
    assert text.count("-100.00 ₽") == 1 and "79001234567" not in text
    requests = send("referral_withdraw_requests", edited=True).text
    assert "Запросы на вывод" in requests and f"№{wid}" in requests and "Выплачено" in requests


def test_disabled_program_keeps_only_earned_funds_access(send, temp_db):
    from shop_bot.bot import keyboards

    temp_db.update_setting("referral_mode", "tiered")
    enabled = _actions(keyboards.create_dynamic_main_menu_keyboard([], False, False, show_create_bot=False))
    assert {"gift_new_key", "show_referral_program"} <= set(enabled)
    temp_db.update_setting("enable_referrals", "false")
    temp_db.update_setting("referral_withdraw_enabled", "true")
    for menu in (keyboards.create_main_menu_keyboard, keyboards.create_dynamic_main_menu_keyboard):
        actions = _actions(menu([], False, False, show_create_bot=False))
        assert "show_referral_program" not in actions
        assert actions.count("referral_my_balance") == 1
    result = send("show_referral_program")
    assert "100.00 ₽" in result.text and "https://" not in result.text
    assert "referral_withdraw_start" in _actions(result.reply_markup)
    temp_db.update_setting("referral_withdraw_enabled", "false")
    balance = send("referral_my_balance")
    assert _actions(balance.reply_markup) == ["referral_transfer_start", "back_to_main_menu"]
    for action in ("referral_levels:1", "referral_invitees:1", "referral_history:2", "show_referral_top"):
        assert send(action).show_alert


def test_legacy_controls_validate_and_share_settings_with_user_bot(send, temp_db):
    from shop_bot.data_manager import referral_tiers as tiers

    assert "admin_referral_set_type" in _actions(send("admin_referral").reply_markup)
    send("admin_referral_set_percent")
    for value in ("101", "-1", "nan", "inf", "xxx"):
        assert "❌" in send(text=value).text
    send(text="17,25")
    assert tiers.config()["percentage"] == 17.25
    assert "17.25%" in send("show_referral_program").text
    send("admin_referral_set_type")
    send("admin_referral_type:fixed_start_referrer")
    send("admin_referral_set_start_bonus")
    assert "❌" in send(text="100001").text
    send(text="36")
    assert "36 ₽ за регистрацию" in send("show_referral_program").text
    assert temp_db.get_setting("enable_fixed_referral_bonus") == "true"
    send("admin_referral_toggle_days_bonus")
    assert "+1 день" not in send("show_referral_program").text
    send("admin_referral_toggle")
    assert not tiers.config()["enabled"]


@pytest.mark.parametrize("mode", ["percent", "tiered"])
def test_mode_switch_rejects_stale_admin_callbacks_and_open_inputs(send, temp_db, mode):
    from shop_bot.data_manager import referral_tiers as tiers

    assert send("admin_referral_toggle", uid=UID + 1).show_alert
    temp_db.update_setting("referral_reward_type", "fixed_purchase")
    temp_db.update_setting("enable_referral_days_bonus", "true")
    send("admin_referral_set_percent")
    tiers.save_config(dict(tiers.config(), mode=mode, percentage=13))
    before = tiers.config()
    result = send(text="99")
    assert "веб-панели" in result.text and "Бонус +1" not in result.text
    assert _actions(result.reply_markup) == ["admin_referral", "admin_settings_menu"]
    for action in ("toggle", "toggle_days_bonus", "set_discount", "type:fixed_start_referrer"):
        assert "веб-панели" in send("admin_referral_" + action).text
    assert tiers.config() == before
    assert temp_db.get_setting("referral_reward_type") == "fixed_purchase"
    assert temp_db.get_setting("enable_referral_days_bonus") == "true"
    user = send("show_referral_program")
    assert "+1 день" not in user.text and "50 ₽ за покупку" not in user.text
    if mode == "percent":
        assert "13%" in user.text and "referral_levels:1" not in _actions(user.reply_markup)
        assert send("referral_history:1").show_alert


def test_web_change_between_telegram_check_and_write_wins(send, monkeypatch):
    from shop_bot.data_manager import referral_tiers as tiers

    send("admin_referral")
    original_config = tiers.config

    def switch_mode():
        snapshot = original_config()
        monkeypatch.setattr(tiers, "config", original_config)
        tiers.save_config(dict(snapshot, mode="tiered"))
        return snapshot

    monkeypatch.setattr(tiers, "config", switch_mode)
    result = send("admin_referral_toggle")
    assert "По уровням" in result.text
    assert tiers.config()["enabled"]
