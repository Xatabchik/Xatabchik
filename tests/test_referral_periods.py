"""Subscription time is attached to the delivered payment, not the last key edit."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from shop_bot.data_manager import auto_renew_ledger, referral_periods as periods


@pytest.fixture
def db():
    # Start before the one-time migration; no optional journals by default.
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript("""
            CREATE TABLE users (telegram_id INTEGER PRIMARY KEY, referred_by INTEGER);
            INSERT INTO users VALUES (1, 100), (2, 100), (3, 200), (100, 100);
            CREATE TABLE vpn_keys (
                key_id INTEGER PRIMARY KEY, user_id INTEGER, tag TEXT, description TEXT,
                created_at TIMESTAMP, expire_at TIMESTAMP, missing_from_server_at TIMESTAMP
            );
            CREATE TABLE transactions (
                payment_id TEXT UNIQUE, user_id INTEGER, payment_method TEXT, status TEXT,
                amount_rub REAL, metadata TEXT, created_date TIMESTAMP
            );
            BEGIN IMMEDIATE;
        """)
        yield conn


@pytest.fixture
def now(db):
    return datetime.fromisoformat(db.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0])


def _key(db, uid, start, end, *, tag="paid", origin=None):
    return db.execute("""
        INSERT INTO vpn_keys(user_id, created_at, expire_at, tag, description) VALUES (?,?,?,?,?)
    """, (uid, str(start), str(end), tag, json.dumps(origin))).lastrowid


def _payment(db, pid, paid, meta, *, uid=1, method="YooKassa", status="paid", amount=100):
    db.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?,?)", (
        pid, uid, method, status, amount, meta if isinstance(meta, str) else json.dumps(meta), str(paid)
    ))


def _ms(dt):
    return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)


def _auto(db, pid, uid, key, end, *, state="applied", price=100, days=30):
    db.execute("""
        INSERT INTO auto_renew_charges(charge_id, user_id, key_id, price, days, target_ms,
                                       state, created_at, updated_at)
        VALUES (?,?,?,?,?,?,?,0,0)
    """, (pid, uid, key, price, days, _ms(end), state))


def _active(db, referrer=None):
    if referrer is None:
        rows = db.execute(f"SELECT user_id FROM ({periods.ACTIVE_SQL}) ORDER BY user_id")
    else:
        rows = db.execute(periods.ACTIVE_FOR_REFERRER_SQL + " ORDER BY user_id", (referrer,))
    return [row[0] for row in rows]


def test_paid_tail_excludes_trial_and_retry_does_not_reassign_or_move_it(db, now):
    periods.initialize(db)
    expiry = now + timedelta(days=35)
    key = _key(db, 1, now, expiry)
    other = _key(db, 2, now, expiry)
    args = dict(payment_id="p", days=30, now=str(now))
    assert not periods.record(db, user_id=2, key_id=key, **args)
    assert periods.record(db, user_id=1, key_id=key, **args)
    assert not periods.record(db, user_id=2, key_id=other, **args)
    db.execute("UPDATE vpn_keys SET expire_at = datetime(expire_at, '+90 days')")
    assert not periods.record(db, user_id=1, key_id=key, **args)
    assert db.execute("SELECT * FROM referral_paid_periods").fetchall() == [
        ("p", 1, key, str(now + timedelta(days=5)), str(expiry))
    ]
    assert _active(db) == []


def test_expired_paid_time_stays_expired_after_free_extension_until_paid_renewal(db, now):
    periods.initialize(db)
    old = now - timedelta(days=45)
    key = _key(db, 1, old, old + timedelta(days=30))
    args = dict(user_id=1, key_id=key, days=30)
    assert periods.record(db, payment_id="old", now=str(old), **args)
    db.execute("UPDATE vpn_keys SET expire_at = datetime('now', '+5 days')")
    assert _active(db) == []
    db.execute("UPDATE vpn_keys SET expire_at = ?", (str(now + timedelta(days=29)),))
    assert periods.record(db, payment_id="renewed", now=str(now), **args)
    assert db.execute("SELECT starts_at FROM referral_paid_periods WHERE payment_id='renewed'").fetchone()[0] == str(now)
    assert _active(db, 100) == [1]
    db.execute("UPDATE vpn_keys SET missing_from_server_at = CURRENT_TIMESTAMP")
    assert _active(db) == []
    db.execute("UPDATE vpn_keys SET missing_from_server_at = NULL, user_id = 2")
    assert _active(db) == []
    db.execute("UPDATE vpn_keys SET user_id = 1, expire_at = CURRENT_TIMESTAMP")
    assert _active(db) == []
    db.execute("DELETE FROM vpn_keys")
    assert _active(db) == []


def test_invalid_or_reserved_payments_and_non_subscription_keys(db, now):
    periods.initialize(db)
    key = _key(db, 1, now, now + timedelta(days=30))
    for pid, days in (("", 30), ("autorenew:1:2", 30), ("referral_balance:1:2", 30),
                      ("zero", 0), ("negative", -1), ("corrupt", 10**18)):
        assert not periods.record(db, payment_id=pid, user_id=1, key_id=key, days=days, now=str(now))
    assert _active(db) == []
    assert periods.record(db, payment_id="legit", user_id=1, key_id=key, days=30, now=str(now))
    assert _active(db) == [1]
    for tag in ("trial", "user_gift", "gift", "free"):
        db.execute("UPDATE vpn_keys SET tag=?", (tag,))
        assert _active(db) == []


def test_existing_and_new_auto_charges_are_live_and_deduplicated_per_user(db, now):
    auto_renew_ledger.ensure_tables(db.cursor())
    end = now + timedelta(days=20)
    one = _key(db, 1, now, end)
    two = _key(db, 2, now, end)
    three = _key(db, 3, now, end)
    _auto(db, "a", 1, one, end)
    periods.initialize(db)
    assert _active(db) == [1]
    _auto(db, "b", 2, two, end, state="charged")
    _auto(db, "zero", 2, two, end, price=0)
    _auto(db, "wrong-owner", 2, one, end)
    _auto(db, "future", 2, two, end, days=10)
    _auto(db, "expired", 2, two, now - timedelta(days=1))
    _auto(db, "other", 3, three, end)
    periods.record(db, payment_id="paid", user_id=1, key_id=one, days=30, now=str(now))
    assert _active(db) == [1, 3]
    assert _active(db, 100) == [1]
    db.execute("UPDATE auto_renew_charges SET state='applied' WHERE charge_id='b'")
    assert _active(db, 100) == [1, 2]
    db.execute("UPDATE auto_renew_charges SET state='refunded' WHERE charge_id='b'")
    assert _active(db, 100) == [1]
    assert _active(db, 200) == [3]


def test_backfill_uses_duration_at_sale_not_current_plan_or_free_tail(db, now):
    old = now - timedelta(days=40)
    key = _key(db, 1, old, now + timedelta(days=60))
    _payment(db, "old", old, {"action": "new", "key_id": key, "months": 1})
    start = now - timedelta(days=3)
    key2 = _key(db, 2, start, now + timedelta(days=27), origin={
        "source": "purchase", "plan_id": 5, "months": 1,
    })
    _payment(db, "balance", start, {"action": "new", "key_id": key2, "plan_id": 5},
             uid=2, method=" Balance ")
    periods.initialize(db)
    assert _active(db) == [2]
    assert periods.unverified_count(db) == 0
    assert not periods.record(db, payment_id="old", user_id=1, key_id=key, days=60, now=str(now))
    _payment(db, "later", now, {"action": "extend", "key_id": key, "duration_days": 60})
    periods.initialize(db)
    assert _active(db) == [2]
    assert db.in_transaction
    db.rollback()
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='referral_paid_periods'").fetchone()


def test_backfill_renewal_evidence_and_manual_extension(db, now):
    old = now - timedelta(days=40)
    end = now + timedelta(days=20)
    key = _key(db, 1, old, end)
    _payment(db, "new", old, {"action": "new", "key_id": key, "months": "1"})
    _payment(db, "early", old + timedelta(days=20), {
        "action": "extend", "key_id": key, "duration_days": "30",
    })
    other = _key(db, 2, old, end + timedelta(days=45))
    _payment(db, "ambiguous", now, {"action": "extend", "key_id": other, "months": 1}, uid=2)
    _payment(db, "explicit", old, {
        "action": "extend", "key_id": other,
        "extension": {"state": "done", "target_ms": _ms(old + timedelta(days=30)), "days": 30},
    }, uid=2)
    periods.initialize(db)
    assert periods.unverified_count(db) == 1
    assert _active(db) == [1]
    assert db.execute("SELECT starts_at FROM referral_paid_periods WHERE payment_id='early'").fetchone()[0] == str(
        old + timedelta(days=30)
    )


def test_balance_extension_requires_matching_snapshot_and_expiry(db, now):
    start = now - timedelta(days=5)
    for uid, plan, days in ((1, 8, 30), (2, 9, 30), (3, 8, 40)):
        key = _key(db, uid, start - timedelta(days=60), start + timedelta(days=days), origin={
            "source": "extend", "plan_id": plan, "duration_days": 30,
        })
        _payment(db, f"balance:{uid}", start, {"action": "extend", "key_id": key, "plan_id": 8},
                 uid=uid, method="Balance")
    periods.initialize(db)
    assert _active(db) == [1]
    assert periods.unverified_count(db) == 2


def test_exclusions_and_malformed_evidence_do_not_abort_or_guess(db, now):
    key = _key(db, 1, now, now + timedelta(days=30))
    valid = {"action": "new", "key_id": key, "duration_days": 30}
    for method in ("ReferralBalance", "Free", "Trial", "Gift", "Admin", "Unknown"):
        _payment(db, method, now, valid, method=method)
    for action in ("top_up", "gift", "trial", "lte_gb_topup", "main_traffic_reset"):
        _payment(db, "action:" + action, now, {**valid, "action": action})
    _payment(db, "pending", now, valid, status="pending")
    _payment(db, "free", now, valid, amount=0)
    _payment(db, "wrong", now, valid, uid=2)
    _payment(db, "not-delivered", now, valid, method="TON")
    _payment(db, "broken", now, "{")
    _payment(db, "missing-key", now, {"action": "new", "months": 1})
    _payment(db, "bad-key", now, {**valid, "key_id": True})
    _payment(db, "bad-days", now, {**valid, "duration_days": 10**18})
    periods.initialize(db)
    assert periods.unverified_count(db) == 6
    assert _active(db) == []
    assert db.execute("SELECT COUNT(*) FROM referral_paid_periods").fetchone()[0] == 0


def test_real_schema_honors_extension_journal_claims_and_refunds(temp_db):
    with closing(sqlite3.connect(temp_db.DB_FILE)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        periods.initialize(conn)
        conn.execute("DELETE FROM referral_period_migration")
        temp_db._ensure_processed_payments_table(conn.cursor())
        now = datetime.fromisoformat(conn.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0])
        for uid, pid in enumerate(("renew", "refund"), 1):
            key = _key(conn, uid, now - timedelta(days=40), now + timedelta(days=40))
            conn.execute("""
                INSERT INTO transactions(payment_id,user_id,payment_method,status,amount_rub,metadata)
                VALUES (?,?,'Balance','paid',100,?)
            """, (pid, uid, json.dumps({"action": "extend", "key_id": key})))
            conn.execute("INSERT INTO processed_payments(payment_id) VALUES (?)", (pid,))
            conn.execute("""
                INSERT INTO key_extension_applied(payment_id,lock_key,state,target_ms,created_at,days)
                VALUES (?,?,'done',?,0,30)
            """, (pid, f"host|{uid}", _ms(now + timedelta(days=29))))
        conn.execute("INSERT INTO processed_payments(payment_id) VALUES ('refund:refund')")
        periods.initialize(conn)
        assert _active(conn) == [1]
        assert conn.execute("SELECT COUNT(*) FROM referral_rewards").fetchone()[0] == 0
