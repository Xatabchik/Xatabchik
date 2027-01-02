"""Факты выдачи для поддержки не меняют оплату, ключ или реферальную программу."""
import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from conftest import insert_user
from shop_bot import support_periods


@pytest.fixture
def db(temp_db):
    insert_user(temp_db.DB_FILE, 42, balance=500)
    with closing(sqlite3.connect(temp_db.DB_FILE, isolation_level=None)) as conn:
        yield conn


def _ms(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp() * 1000)


def test_stars_and_early_extension_follow_panel_not_payment_or_latest_expiry(db, temp_db, monkeypatch):
    from aiogram import Router
    from shop_bot.bot.user_router import balance_topup, fulfillment

    bot = SimpleNamespace(id=887766, send_message=AsyncMock())
    result = dict(client_uuid="abc", email="support@bot.local", connection_string="https://vpn.example/abc",
                  expiry_timestamp_ms=_ms("2030-07-10 09:20:30.123"))
    monkeypatch.setattr(fulfillment.rw_repo, "create_numbered_key_on_host", AsyncMock(return_value=result))
    metadata = dict(payment_id="new", user_id=42, action="new", payment_method="Telegram Stars",
                    host_name="test", duration_days=9, price=95)
    assert temp_db.create_payload_pending("new", 42, 95, metadata)
    router = Router()
    balance_topup.register_balance_topup(router)
    handler = next(h.callback for h in router.message.handlers if h.callback.__name__ == "stars_success_handler")
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42, username="buyer"),
        date=datetime.fromisoformat("2030-07-01T10:20:30+03:00"),
        successful_payment=SimpleNamespace(
            invoice_payload="new", currency="XTR", total_amount=127, telegram_payment_charge_id="charge",
        ),
    )
    asyncio.run(handler(message, bot, AsyncMock()))
    amount, currency, raw = db.execute(
        "SELECT amount_currency,currency_name,metadata FROM transactions WHERE payment_id='new'"
    ).fetchone()
    assert (amount, currency) == (127, "XTR")
    meta = json.loads(raw)
    assert (meta["stars_bot_id"], meta["telegram_payment_charge_id"], meta["stars_amount"]) == (887766, "charge", 127)
    assert json.loads(db.execute("SELECT metadata FROM pending_transactions").fetchone()[0])["stars_amount"] == 127
    key = meta["key_id"]
    result["expiry_timestamp_ms"] = _ms("2030-07-21 00:00:00")
    monkeypatch.setattr(fulfillment.remnawave_api, "create_or_update_key_on_host", AsyncMock(return_value=result))
    renewal = dict(metadata, payment_id="extension", action="extend", key_id=key, payment_method="Balance")
    assert asyncio.run(fulfillment.process_successful_payment(bot, renewal))
    db.execute("UPDATE vpn_keys SET expire_at='2040-01-01'")
    support_periods.record("extension", 42, key, "Balance", 100, _ms("2040-01-01"))
    # Если запись в support_periods не дошла, восстановить точный ответ из проводки.
    assert db.execute("DELETE FROM support_periods WHERE payment_id='new'").rowcount == 1
    support_periods.ensure_schema(db.cursor())
    assert db.execute("""
        SELECT payment_id, key_id, starts_at, ends_at, auto FROM support_periods ORDER BY ends_at
    """).fetchall() == [
        ("new", key, "2030-07-01 09:20:30.123000", "2030-07-10 09:20:30.123000", 0),
        ("extension", key, "2030-07-12 00:00:00", "2030-07-21 00:00:00", 0),
    ]
    assert db.execute("SELECT paid_at FROM support_periods WHERE payment_id='new'").fetchone()[0] == "2030-07-01 07:20:30"


@pytest.mark.parametrize(("method", "field"), [("TON", "ton_tx_hash"), ("YooMoney", "yoomoney_operation_id")])
def test_topup_keeps_webhook_reference_and_original_currency(db, method, field):
    from shop_bot.bot.user_router import fulfillment

    bot = SimpleNamespace(id=22, send_message=AsyncMock())
    metadata = dict(payment_id="p", user_id=42, action="top_up", payment_method=method, price=50)
    metadata[field] = "a" * 64
    if method == "TON":
        db.execute("""INSERT INTO transactions(payment_id,user_id,status,amount_rub,payment_method,
                      amount_currency,currency_name) VALUES('p',42,'paid',50,'TON',0.125,'TON')""")
    assert asyncio.run(fulfillment.process_successful_payment(bot, metadata))
    raw, amount, currency = db.execute("SELECT metadata,amount_currency,currency_name FROM transactions").fetchone()
    assert json.loads(raw)[field] == metadata[field]
    if method == "TON":
        assert (amount, currency) == (0.125, "TON")
    assert not db.execute("SELECT 1 FROM support_periods").fetchone()


def test_migration_requires_proven_delivery_and_leaves_unknown_payment_time_null(db):
    done = dict(state="done", days=2, target_ms=_ms("2025-07-09"))
    for pid, extra in (
        ("ref", {"action": "new"}), ("estimate", {"action": "new"}), ("delta", {}),
        ("archived", {"extension": done}), ("started", {"extension": dict(done, state="started")}),
        ("guessed", {"extension": done, "key_id_guessed": True}), ("refunded", {"extension": done}),
    ):
        meta = {"action": "extend", "key_id": 3, "duration_days": 30, **extra}
        db.execute("""INSERT INTO transactions(payment_id,user_id,status,amount_rub,payment_method,metadata)
                      VALUES (?,42,'paid',100,'Balance',?)""", (pid, json.dumps(meta)))
    db.execute("INSERT INTO processed_payments VALUES ('delta','2025-07-01 02:00:00'),('refund:refunded',CURRENT_TIMESTAMP)")
    db.execute("INSERT INTO referral_settlements(payment_id) VALUES ('ref')")
    db.executemany("INSERT INTO referral_paid_periods VALUES (?,42,3,'2025-06-01','2025-07-01')", [("ref",), ("estimate",)])
    db.execute("""INSERT INTO key_extension_applied(payment_id,lock_key,state,target_ms,days,created_at)
                  VALUES ('delta','k','done',?,2,0)""", (done["target_ms"],))
    db.execute("BEGIN")
    support_periods.ensure_schema(db.cursor())
    assert db.in_transaction
    assert db.execute("SELECT payment_id,starts_at,paid_at FROM support_periods ORDER BY payment_id").fetchall() == [
        ("archived", "2025-07-07 00:00:00", None),
        ("delta", "2025-07-07 00:00:00", "2025-07-01 02:00:00"),
        ("ref", "2025-06-01", None),
    ]
    db.rollback()
    assert not db.execute("SELECT 1 FROM support_periods").fetchone()


def test_toggles_are_per_key_atomic_and_no_consent_is_invented(db, temp_db):
    db.execute("INSERT INTO vpn_keys(key_id,user_id,auto_renew) VALUES (1,42,1),(2,42,0)")
    support_periods.ensure_schema(db.cursor())
    assert temp_db.set_key_auto_renew(1, True)
    assert temp_db.set_key_auto_renew(2, True)
    db.execute("BEGIN")
    db.execute("UPDATE vpn_keys SET auto_renew=0")
    db.rollback()
    assert db.execute("SELECT key_id,enabled FROM support_auto_renew_history").fetchall() == [(2, 1)]
    db.execute("UPDATE vpn_keys SET auto_renew=0 WHERE user_id=42")
    assert db.execute("SELECT key_id,enabled FROM support_auto_renew_history ORDER BY id").fetchall() == [
        (2, 1), (1, 0), (2, 0),
    ]


def test_auto_uses_applied_delta_and_history_at_charge_not_confirmation(db):
    db.executemany("""
        INSERT INTO support_auto_renew_history(user_id,key_id,enabled,changed_at) VALUES(42,3,?,?)
    """, [(1, "2025-01-01"), (0, "2025-01-02"), (1, "2025-03-01"), (0, "2025-04-02"), (1, "2025-04-03")])
    db.execute("""INSERT INTO auto_renew_charges(charge_id,user_id,key_id,price,days,target_ms,state,created_at,updated_at)
                  VALUES ('autorenew:3:1',42,3,90,10,?,'charged',?,0)""",
               (_ms("2025-04-20"), _ms("2025-04-01") / 1000))
    assert not db.execute("SELECT 1 FROM support_periods").fetchone()
    db.execute("""INSERT INTO key_extension_applied(payment_id,lock_key,state,target_ms,days,created_at)
                  VALUES ('autorenew:3:1','k','done',?,10,0)""", (_ms("2025-04-25 07:00:00.111"),))
    db.execute("UPDATE auto_renew_charges SET state='applied'")
    db.execute("DELETE FROM key_extension_applied")
    db.execute("INSERT INTO support_auto_renew_history(user_id,key_id,enabled,changed_at) VALUES(42,3,0,'2025-05-01')")
    support_periods.ensure_schema(db.cursor())
    assert db.execute("""
        SELECT payment_id,auto,paid_at,starts_at,ends_at,consent_at,disabled_at FROM support_periods
    """).fetchall() == [
        ("autorenew:3:1", 1, "2025-04-01 00:00:00.000", "2025-04-15 07:00:00.111",
         "2025-04-25 07:00:00.111", "2025-03-01", "2025-04-02"),
    ]


def test_recharge_preserves_new_debit_time_and_later_disable(db):
    db.execute("""INSERT INTO auto_renew_charges(charge_id,user_id,key_id,price,days,target_ms,state,created_at,updated_at)
                  VALUES ('retry',42,5,100,5,?,'refunded',1,2)""", (_ms("2025-04-20"),))
    db.execute("UPDATE auto_renew_charges SET state='charged',updated_at=?", (_ms("2025-04-09") / 1000,))
    db.execute("UPDATE auto_renew_charges SET state='applied',updated_at=?", (_ms("2025-04-10") / 1000,))
    db.execute("INSERT INTO support_auto_renew_history(user_id,key_id,enabled,changed_at) VALUES(42,5,0,'2025-04-11')")
    assert db.execute("SELECT paid_at,consent_at,disabled_at FROM support_periods").fetchone() == (
        "2025-04-09 00:00:00.000", None, "2025-04-11",
    )
