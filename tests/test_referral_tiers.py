import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import pytest

from conftest import insert_user
from shop_bot.data_manager import attribution, referral_tiers as tiers


@pytest.fixture
def partner(temp_db):
    insert_user(temp_db.DB_FILE, 1, referral_balance=20, referral_balance_all=40)
    for uid in (2, 3, 4):
        insert_user(temp_db.DB_FILE, uid, referred_by=1)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        for n, uid in enumerate((2, 3, 4, 2), start=2):
            conn.execute("""INSERT INTO vpn_keys(key_id,user_id,expire_at)
                VALUES (?,?,datetime('now','+30 days'))""", (n, uid))
    cfg = tiers.config()
    cfg.update(mode="tiered", levels=cfg["levels"][:3])
    cfg["levels"][1].update(threshold=1, percentage=12.5)
    cfg["levels"][2].update(threshold=2)
    tiers.save_config(cfg)
    return temp_db


def pay(uid, pid, key_id=None, method="YooKassa", amount=100):
    return tiers.settle(pid, uid, amount, method, "new", key_id=key_id or uid, days=30)


def test_threshold_payment_and_future_edits_only(partner):
    assert tiers.summary(1)["active_count"] == 0  # действующий ключ без оплаты
    assert pay(2, "one")["amount"] == 12.5
    assert pay(2, "second-key", 5)["percentage"] == 12.5
    assert pay(3, "two")["amount"] == 15
    assert tiers.summary(1)["next_level"] is None
    assert tiers.ranking(1)["count"] == 2
    assert tiers.invitees(1, limit=2)["has_more"]
    assert sum(u["active"] for u in tiers.invitees(1)["items"]) == 2
    cfg = tiers.config()
    cfg["levels"][-1].update(percentage="17,25")
    tiers.save_config(cfg)
    assert pay(3, "two") is None
    assert pay(3, "three")["amount"] == 17.25
    info = tiers.summary(1)
    assert (info["earned_month"], info["earned"], info["available"]) == (57.25, 97.25, 77.25)
    items = tiers.history(1, limit=2)["items"]
    assert [r["percentage"] for r in items] == [17.25, 15]
    assert all(r["level_name"] == "Золото" and r["base_amount"] == 100 for r in items)
    assert tiers.history(4)["items"] == []


def test_single_award_for_redelivery_and_concurrent_threshold_crossing(partner):
    with ThreadPoolExecutor(max_workers=8) as pool:
        rewards = list(pool.map(lambda uid: pay(uid, f"payment-{uid}"), [2, 3]*5))
    assert sorted(r["amount"] for r in rewards if r) == [12.5, 15]
    assert tiers.summary(1)["available"] == 47.5
    assert [r["event"] for r in tiers.claim_notifications()] == ["up", "up"]
    assert not tiers.claim_notifications()


def test_failed_credit_rolls_back_period_level_and_history(partner):
    with sqlite3.connect(partner.DB_FILE) as conn:
        conn.execute("""CREATE TRIGGER reject_credit BEFORE UPDATE OF referral_balance ON users
            BEGIN SELECT RAISE(ABORT, 'failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        pay(2, "pending")
    assert not tiers.claim_notifications()
    assert tiers.summary(1)["active_count"] == 0
    assert tiers.history(1)["items"] == []
    with sqlite3.connect(partner.DB_FILE) as conn:
        conn.execute("DROP TRIGGER reject_credit")
    assert pay(2, "pending")["amount"] == 12.5


def test_grace_period_restoration_and_demotion(partner, monkeypatch):
    pay(2, "key1")
    pay(3, "key2")
    tiers.claim_notifications()
    with sqlite3.connect(partner.DB_FILE) as conn:
        conn.execute("UPDATE vpn_keys SET expire_at=CURRENT_TIMESTAMP WHERE key_id=3")
    monkeypatch.setattr(tiers, "_now", lambda conn: "2030-01-01 00:00:00")
    tiers.refresh()
    tiers.refresh()
    assert tiers.summary(1)["grace_until"] == "2030-01-08 00:00:00"
    assert tiers.summary(1)["percentage"] == 15
    assert [r["event"] for r in tiers.claim_notifications()] == ["warning"]
    with sqlite3.connect(partner.DB_FILE) as conn:
        conn.execute("UPDATE vpn_keys SET expire_at=datetime('now','+1 day') WHERE key_id=3")
    tiers.refresh()
    assert tiers.summary(1)["grace_until"] is None
    assert [r["event"] for r in tiers.claim_notifications()] == ["restored"]
    partner.unlink_all_referrals(1)
    tiers.refresh()
    monkeypatch.setattr(tiers, "_now", lambda conn: "2030-01-08 00:00:00")
    tiers.refresh()
    assert tiers.summary(1)["percentage"] == 10
    assert tiers.summary(1)["grace_until"] is None
    assert [r["event"] for r in tiers.claim_notifications()] == ["warning", "down"]


def test_override_config_validation_and_rollback(partner):
    partner.update_setting("minimum_withdrawal", "345")
    tiers.set_override(1, 0)
    assert pay(2, "no-commission") is None
    tiers.set_override(1, 21.5)
    assert pay(2, "no-commission") is None
    assert pay(2, "personal")["amount"] == 21.5
    tiers.set_override(1, None)
    assert tiers.summary(1)["percentage"] == 12.5
    old = tiers.config()
    for value in ("NaN", "inf", "100.1", "-1", "0.123"):
        with pytest.raises(ValueError):
            tiers.set_override(1, value)
    for patch in ({"name": "<script>"}, {"threshold": 0}, {"percentage": -1},
                  {"percentage": 55}, {"percentage": "NaN"}, {"id": 99}):
        bad = tiers.config()
        bad["levels"][1].update(patch)
        with pytest.raises(ValueError):
            tiers.save_config(bad)
        assert tiers.config() == old
    edited = tiers.config()
    edited["levels"].pop(1)
    edited["levels"].append(dict(name="Новый", emoji="", percentage=20, threshold=5))
    tiers.save_config(edited)
    assert tiers.summary(1)["percentage"] == 10
    with pytest.raises(ValueError):
        tiers.save_config(old)
    tiers.save_config({**tiers.config(), "mode": "percent", "percentage": 7.5})
    assert pay(2, "uniform")["amount"] == 7.5
    assert partner.get_setting("minimum_withdrawal") == "345"


def test_legacy_controls_cannot_override_newer_settings(temp_db):
    old = tiers.config()
    change = {"referral_percentage": "11.00"}
    with pytest.raises(ValueError):
        tiers.update_legacy({"referral_mode": "tiered"}, old["revision"])
    assert tiers.update_legacy(change, old["revision"])
    assert not tiers.update_legacy({"enable_referrals": "false"}, old["revision"])
    with pytest.raises(ValueError):
        tiers.save_config(old)
    tiers.save_config({**tiers.config(), "mode": "tiered"})
    assert not tiers.update_legacy({"enable_referrals": "false"}, tiers.config()["revision"])
    assert tiers.config()["enabled"] and tiers.config()["percentage"] == 11


def test_pending_notifications_are_invalidated_when_terms_change(partner):
    pay(2, "first")
    cfg = tiers.config()
    cfg["levels"][1].update(name="Новый", percentage=13)
    tiers.save_config(cfg)
    assert not tiers.claim_notifications()
    pay(3, "second")
    tiers.set_override(1, 19)
    assert not tiers.claim_notifications()
    with sqlite3.connect(partner.DB_FILE) as conn:
        assert conn.execute("SELECT COUNT(*) FROM referral_tier_events WHERE event='up'").fetchone()[0] == 2
    assert tiers.summary(1)["percentage"] == 19


def test_legacy_notification_switch_does_not_cancel_credits(temp_db, monkeypatch):
    from shop_bot.bot.user_router import menu, referral_bonus

    insert_user(temp_db.DB_FILE, 1)
    insert_user(temp_db.DB_FILE, 2, referred_by=1)
    temp_db.update_setting("referral_reward_type", "fixed_start_referrer")
    temp_db.update_setting("referral_on_start_referrer_amount", "25")
    temp_db.update_setting("referral_notifications", "false")
    temp_db.update_setting("enable_referral_days_bonus", "true")
    temp_db.update_setting("referral_days_bonus_host", "test")
    bot = AsyncMock()
    asyncio.run(menu._maybe_pay_referral_start_bonus(bot, 2, 1))
    assert temp_db.get_referral_balance(1) == 25
    monkeypatch.setattr(referral_bonus, "create_numbered_key_on_host", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(referral_bonus, "record_key_from_payload", lambda **kwargs: 1)
    asyncio.run(referral_bonus.grant_referrer_day_bonus_for_trial(referred_user_id=2, bot=bot))
    assert temp_db.get_user(2)["referral_trial_day_bonus_received"]
    bot.send_message.assert_not_awaited()


def test_no_fixed_or_day_bonus_no_duplicate_on_balance_spend(partner):
    from shop_bot.bot.user_router.referral_bonus import grant_referrer_day_bonus_for_trial
    partner.update_setting("referral_reward_type", "fixed_start_referrer")
    assert not attribution.credit_start_bonus(2, 1)
    bot = AsyncMock()
    asyncio.run(grant_referrer_day_bonus_for_trial(referred_user_id=2, bot=bot))
    bot.send_message.assert_not_called()
    assert tiers.settle("deposit", 2, 100, "YooKassa", "top_up")["amount"] == 10
    assert tiers.summary(1)["active_count"] == 0
    assert pay(2, "balance", method="Balance") is None
    assert pay(3, "bonus", method="ReferralBalance") is None
    assert pay(4, "zero", amount=0) is None
    assert tiers.summary(1)["active_count"] == 1
    assert tiers.summary(1)["available"] == 30
    tiers.save_config({**tiers.config(), "enabled": False})
    assert not tiers.claim_notifications()
    assert not pay(4, "disabled")
    assert tiers.summary(1)["available"] == 30
    tiers.save_config({**tiers.config(), "enabled": True, "notifications": False})
    assert not pay(4, "disabled")
    assert not pay(4, "silent")["notify"]
    assert not tiers.claim_notifications()


def test_migration_existing_ledger_and_1000_referrals(temp_db):
    insert_user(temp_db.DB_FILE, 101, referral_balance=70, referral_balance_all=110)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("DROP TABLE referral_rewards")
        conn.execute("""CREATE TABLE referral_rewards(payment_id TEXT,kind TEXT,referrer_id INTEGER,
            amount REAL,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(payment_id,kind))""")
        conn.execute("INSERT INTO referral_rewards(payment_id,kind,referrer_id,amount) VALUES ('old','purchase',101,30)")
        conn.executemany("INSERT INTO users(telegram_id,referred_by) VALUES (?,101)", [(i,) for i in range(200,1200)])
        conn.execute("""INSERT INTO vpn_keys(key_id,user_id,expire_at)
            SELECT telegram_id,telegram_id,datetime('now','+1 year') FROM users WHERE referred_by=101""")
        conn.execute("""INSERT INTO referral_paid_periods
            SELECT 'pid'||user_id,user_id,key_id,CURRENT_TIMESTAMP,expire_at FROM vpn_keys""")
    temp_db.run_migration()
    temp_db.run_migration()
    assert tiers.config()["mode"] == "legacy"
    tiers.save_config({**tiers.config(), "mode": "tiered"})
    info = tiers.summary(101)
    assert info["active_count"] == 1000 and info["percentage"] == 30
    assert info["earned"] == 110 and info["available"] == 70
    assert not tiers.claim_notifications()
    assert tiers.history(101)["items"][0]["percentage"] is None
    assert not pay(200, "old")
    assert tiers.summary(101)["available"] == 70
    for level in reversed(info["levels"]):
        with sqlite3.connect(temp_db.DB_FILE) as conn:
            conn.execute("DELETE FROM referral_paid_periods WHERE user_id>=?", (200 + level["threshold"],))
        tiers.save_config({**tiers.config(), "grace_days": 0})
        assert tiers.summary(101)["percentage"] == level["percentage"]


def test_real_fulfillment_and_scheduler_dispatch_once(temp_db, monkeypatch):
    from test_referral_reward_idempotent import _setup, _meta, _run, REFERRER
    from shop_bot.data_manager import scheduler
    plan, key = _setup(temp_db, monkeypatch)
    cfg = tiers.config()
    cfg["levels"][1].update(threshold=1, percentage=12.5)
    tiers.save_config({**cfg, "mode": "tiered"})
    assert _run(_meta(plan, key, "ext-paid"))
    assert _run(_meta(plan, key, "ext-paid"))
    assert tiers.summary(REFERRER)["active_count"] == 1
    assert tiers.summary(REFERRER)["earned"] == 12.5
    bot = AsyncMock()
    asyncio.run(scheduler.check_referral_tiers(bot))
    asyncio.run(scheduler.check_referral_tiers(bot))
    bot.send_message.assert_awaited_once()
    uid, message = bot.send_message.await_args.args
    assert uid == REFERRER and "Серебро" in message and "12.5%" in message


@pytest.mark.parametrize("restored", [False, True])
def test_renewal_uses_its_delivered_period_even_if_key_changes(temp_db, monkeypatch, restored):
    from test_referral_reward_idempotent import _setup, _meta, _run, REFERRER
    from shop_bot.bot.user_router import fulfillment

    plan, key = _setup(temp_db, monkeypatch)
    cfg = tiers.config()
    cfg["levels"][1].update(threshold=1, percentage=12.5)
    tiers.save_config({**cfg, "mode": "tiered"})
    if restored:
        with sqlite3.connect(temp_db.DB_FILE) as conn:
            conn.execute("UPDATE vpn_keys SET missing_from_server_at=CURRENT_TIMESTAMP WHERE key_id=?", (key,))

    async def next_renewal(*args, **kwargs):
        # Вторая выдача успела продлить тот же ключ до расчёта первой комиссии.
        with sqlite3.connect(temp_db.DB_FILE) as conn:
            conn.execute("UPDATE vpn_keys SET expire_at=datetime(expire_at,'+30 days') WHERE key_id=?", (key,))

    monkeypatch.setattr(fulfillment, "award_after_payment", next_renewal)
    assert _run(_meta(plan, key, "first"))
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert conn.execute("""SELECT p.ends_at=datetime(k.expire_at,'-30 days'), k.missing_from_server_at
            FROM referral_paid_periods p JOIN vpn_keys k USING(key_id)
            WHERE p.payment_id='first'""").fetchone() == (1, None)
    assert tiers.summary(REFERRER)["earned"] == 12.5


def test_only_applied_auto_renewal_counts_without_paying_twice(partner):
    from shop_bot.data_manager import auto_renew_ledger
    with sqlite3.connect(partner.DB_FILE) as conn:
        conn.execute("""INSERT INTO auto_renew_charges
            (charge_id,key_id,user_id,price,days,target_ms,state,created_at,updated_at)
            VALUES ('auto',2,2,200,30,strftime('%s','now','+29 days')*1000,'charged',0,0)""")
    assert tiers.summary(1)["active_count"] == 0
    assert auto_renew_ledger.mark_applied("auto")
    assert not auto_renew_ledger.mark_applied("auto")
    assert tiers.summary(1)["active_count"] == 1
    assert [e["event"] for e in tiers.claim_notifications()] == ["up"]
    assert tiers.summary(1)["available"] == 20
    assert tiers.history(1)["items"] == []
