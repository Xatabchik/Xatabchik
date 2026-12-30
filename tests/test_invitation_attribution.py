"""End-to-end handler tests: first visit, interruptions, retry and monetary effects."""
import asyncio
import os
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from conftest import insert_gift_key, insert_user, make_telegram_init_data
from shop_bot.data_manager import attribution


@pytest.fixture
def invites(temp_db):
    insert_user(temp_db.DB_FILE, 101)
    insert_user(temp_db.DB_FILE, 102)
    temp_db.update_setting("referral_reward_type", "fixed_start_referrer")
    temp_db.update_setting("referral_on_start_referrer_amount", "25")
    temp_db.update_setting("captcha_enabled", "true")
    insert_gift_key(temp_db.DB_FILE, from_user_id=102, gift_code="TEST")
    return temp_db


@pytest.fixture
def telegram(invites, monkeypatch):
    from aiogram import Router
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage
    from shop_bot.bot.user_router import onboarding, gift_activation

    router = Router()
    onboarding.register_onboarding(router)
    handlers = {h.callback.__name__: h.callback for h in router.message.handlers + router.callback_query.handlers}
    monkeypatch.setattr(onboarding, "show_main_menu", AsyncMock())
    monkeypatch.setattr(gift_activation, "show_main_menu", AsyncMock())

    async def run(*steps):
        user = SimpleNamespace(id=201, username="guest", full_name="Guest")
        bot = SimpleNamespace(send_message=AsyncMock())
        msg = SimpleNamespace(from_user=user, bot=bot, answer=AsyncMock())
        for step in ("restart", *steps):
            if step == "restart":
                state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=201, user_id=201))
            elif step == "solve":
                challenge = (await state.get_data())["captcha_challenge_id"]
                with sqlite3.connect(invites.DB_FILE) as conn:
                    kind, answer = conn.execute(
                        "SELECT challenge_type, correct_answer FROM captcha_challenges WHERE id = ?", (challenge,)
                    ).fetchone()
                if kind == "button":
                    cb = SimpleNamespace(from_user=user, bot=bot, answer=AsyncMock(), message=msg,
                                         data="captcha_answer:" + answer)
                    await handlers["captcha_button_answer_handler"](cb, state)
                else:
                    msg.text = answer
                    await handlers["captcha_answer_handler"](msg, state)
            else:
                await handlers["start_handler"](msg, state, bot, SimpleNamespace(args=step))
        return bot

    return lambda *steps: asyncio.run(run(*steps))


@pytest.mark.parametrize("captcha", ["math", "button"])
@pytest.mark.parametrize("steps, owner, gift", [
    (["ref_101", "restart", None, "ref_102"], 101, False),
    (["gift_TEST", "gift_TEST", "restart", None], 102, True),
    (["ref_101", "gift_TEST"], 101, True),
    (["gift_TEST", "ref_101"], 102, True),
])
def test_first_invitation_survives_captcha(invites, telegram, captcha, steps, owner, gift):
    invites.update_setting("captcha_type", captcha)
    bot = telegram(*steps, "solve", "ref_102", "ref_101")
    assert invites.get_user(201)["referred_by"] == owner
    assert invites.get_gift_by_code("TEST")["activated_by_user_id"] == (201 if gift else None)
    assert invites.get_referral_balance(101) == (25 if owner == 101 else 0)
    assert invites.get_referral_balance(102) == 0
    assert bot.send_message.await_count == int(owner == 101)


def test_existing_account_receives_key_but_no_relation_or_bonus(invites, telegram):
    telegram(None, "solve", "gift_TEST", "ref_101")
    assert invites.get_gift_by_code("TEST")["activated_by_user_id"] == 201
    assert invites.get_user(201)["referred_by"] is None
    assert not attribution.credit_start_bonus(201, 101)
    assert invites.get_referral_balance(101) == 0


@pytest.mark.parametrize("captcha", ["math", "button"])
def test_utm_first_touch_survives_captcha_without_replacing_referral(invites, telegram, captcha):
    invites.update_setting("captcha_type", captcha)
    assert invites.create_utm_link("first")
    assert invites.create_utm_link("next")
    telegram("utm_unknown", "utm_first", "utm_first", "restart", "ref_101", "utm_next")
    assert not invites.get_user(201)
    assert not any(link["registrations"] for link in invites.get_utm_analytics())
    telegram(None, "solve", "utm_next")
    user = invites.get_user(201)
    assert user["utm_slug"] == "first"
    assert user["referred_by"] == 101
    assert invites.get_referral_balance(101) == 25
    links = {link["slug"]: link for link in invites.get_utm_analytics()}
    assert links["first"]["starts"] == links["next"]["starts"] == 2
    assert links["first"]["unique_users"] == links["next"]["unique_users"] == 1
    assert links["first"]["registrations"] == 1
    assert links["next"]["registrations"] == 0
    assert invites.create_utm_link("unknown")
    assert not any(link["starts"] for link in invites.get_utm_analytics() if link["slug"] == "unknown")


def test_utm_start_does_not_reassign_existing_account(invites, telegram):
    assert invites.create_utm_link("later")
    telegram(None, "solve", "utm_later")
    assert invites.get_user(201)["utm_slug"] is None
    link, = invites.get_utm_analytics()
    assert link["starts"] == 1
    assert link["registrations"] == 0


def test_utm_immediate_signup_no_captcha(invites, telegram):
    invites.update_setting("captcha_enabled", "false")
    assert invites.create_utm_link("now")
    telegram("utm_now")
    assert invites.get_user(201)["utm_slug"] == "now"


def test_expired_intent_cannot_be_restored_from_fsm(invites, telegram):
    telegram("ref_101")
    assert not invites.get_user(201)
    with sqlite3.connect(invites.DB_FILE) as conn:
        conn.execute("UPDATE referral_intents SET expires_at = datetime('now', '-1 minute')")
    telegram(None, "solve")
    assert invites.get_user(201)["referred_by"] is None


@pytest.mark.parametrize("link, owner", [("/ref/101", 101), ("/gift/TEST", 102)])
def test_bot_auth_settles_before_browser_returns(invites, telegram, app_client, link, owner):
    pending = app_client.get(link).url.params["pending_token"]
    auth = app_client.get("/api/auth/request-token", params={"pending_token": pending}).json()["token"]
    telegram("auth_" + auth)
    assert invites.get_user(201)["referred_by"] == owner
    assert invites.get_pending_action(pending)["consumed_by_user_id"] == 201
    assert app_client.get("/api/auth/check-token/" + auth).json()["authorized"]


def test_first_browser_referral_and_later_gift(invites, app_client):
    first = app_client.get("/ref/101").url.params["pending_token"]
    app_client.get("/ref/102")
    token = app_client.get("/gift/TEST").url.params["pending_token"]
    invites.register_user_if_not_exists(201, "guest", None)
    result = attribution.complete_after_login(201, token)
    assert result["status"] == "activated"
    assert invites.get_user(201)["referred_by"] == 101
    assert invites.get_gift_by_code("TEST")["activated_by_user_id"] == 201
    assert attribution.complete_after_login(201, first)["already_completed"]
    assert invites.get_referral_balance(101) == 25


@pytest.mark.parametrize("via_bot", [False, True])
def test_two_gifts_only_redeem_selected_key_but_keep_first_owner(invites, telegram, app_client, via_bot):
    insert_gift_key(invites.DB_FILE, from_user_id=101, gift_code="SECOND")
    if via_bot:
        telegram("gift_TEST", "gift_SECOND", "restart", None, "solve")
    else:
        app_client.get("/gift/TEST")
        token = app_client.get("/gift/SECOND").url.params["pending_token"]
        invites.register_user_if_not_exists(201, "guest", None)
        assert attribution.complete_after_login(201, token)["status"] == "activated"
    assert invites.get_user(201)["referred_by"] == 102
    assert not invites.get_gift_by_code("TEST")["is_activated"]
    assert invites.get_gift_by_code("SECOND")["activated_by_user_id"] == 201
    assert invites.get_referral_balance(102) == 0


@pytest.mark.parametrize("site", [False, True])
def test_reopen_login_keeps_first_gift_without_extending_ttl(invites, app_client, site):
    if site:
        from fastapi.testclient import TestClient
        from shop_bot.webapp.site import app
        app_client = TestClient(app)
    login = "/login" if site else "/"
    first = app_client.get("/gift/TEST").url.params["pending_token"]
    assert app_client.get(login).url.params["pending_token"] == first
    assert app_client.get("/ref/101").url.params["pending_token"] == first
    with sqlite3.connect(invites.DB_FILE) as conn:
        conn.execute("UPDATE auth_pending_actions SET expires_at = datetime('now', '-1 hour')")
    assert "pending_token" not in app_client.get(login).url.params
    assert not invites.get_gift_by_code("TEST")["is_activated"]


@pytest.mark.parametrize("link", ["/ref/101", "/gift/TEST"])
def test_delayed_signup_in_moscow_timezone(invites, app_client, link):
    original = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "Europe/Moscow"
        time.tzset()
        token = app_client.get(link).url.params["pending_token"]
        uid = invites.create_user_by_email("visitor@example.com", "Passw0rd!")["telegram_id"]
        assert abs(invites._registration_age_seconds(invites.get_user(uid)["registration_date"])) < 30
        with sqlite3.connect(invites.DB_FILE) as conn:
            conn.execute("UPDATE auth_pending_actions SET created_at = datetime('now', '-23 hours')")
            conn.execute("UPDATE users SET registration_date = datetime('now', '-22 hours') WHERE telegram_id = ?", (uid,))
        attribution.remember_signup(uid, token)
        invites.mark_email_verified(uid)
        attribution.complete_after_login(uid)
        assert invites.get_user(uid)["referred_by"] == (101 if link.startswith("/ref") else 102)
    finally:
        if original is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original
        time.tzset()


def test_retry_preserves_negative_outcome(invites, app_client):
    invites.register_user_if_not_exists(201, "existing", None)
    token = app_client.get("/ref/101").url.params["pending_token"]
    for _ in range(2):
        body = app_client.post("/api/webapp/pending-actions/complete", json={
            "pending_token": token, "init_data": make_telegram_init_data(201),
        }).json()
        assert body["ok"] is False and body["status"] == "not_eligible"
    assert invites.get_user(201)["referred_by"] is None


@pytest.mark.parametrize("gift", [True, False])
def test_rollback_keeps_invitation_retryable(invites, gift):
    token = (invites.create_pending_action("gift", gift_code="TEST") if gift
             else invites.create_pending_action("referral", referrer_id=101))
    invites.register_user_if_not_exists(201, "new", None)
    column = "referred_by" if gift else "referral_balance"
    with sqlite3.connect(invites.DB_FILE) as conn:
        conn.execute(f"""CREATE TRIGGER stop BEFORE UPDATE OF {column} ON users
                        BEGIN SELECT RAISE(ABORT, 'temporary failure'); END""")
    assert attribution.complete_after_login(201, token)["retryable"]
    assert not invites.get_pending_action(token)["consumed_at"]
    assert not invites.get_user(201)["referral_start_bonus_received"]
    assert invites.get_user(201)["referred_by"] is None
    key_id = invites.get_gift_by_code("TEST")["key_id"]
    assert invites.get_key_by_id(key_id)["user_id"] == 102
    assert not invites.get_gift_by_code("TEST")["is_activated"]
    with sqlite3.connect(invites.DB_FILE) as conn:
        conn.execute("DROP TRIGGER stop")
    assert attribution.complete_after_login(201, token)["status"] == ("activated" if gift else "linked")
    assert invites.get_user(201)["referred_by"] == (102 if gift else 101)


def test_old_links_resolve_to_synced_owner(invites, app_client):
    old = invites.create_user_by_email("owner@example.com", "Passw0rd!")["telegram_id"]
    assert invites.link_telegram_to_email_user(old, 301) is True
    token = app_client.get(f"/ref/{old}").url.params["pending_token"]
    invites.register_user_if_not_exists(201, "new", None)
    assert attribution.complete_after_login(201, token)["status"] == "linked"
    attribution.remember_bot_visit(202, old)
    attribution.finish_bot_signup(202, "another")
    assert invites.get_referral_count(301) == 2
    assert invites.get_referral_balance(301) == 50
