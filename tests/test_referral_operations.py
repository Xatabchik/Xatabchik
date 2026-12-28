"""История должна отражать реальные движения, не менять баланс и не дублировать выплату."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import insert_user
from shop_bot.data_manager import attribution, referral_operations, referral_tiers as tiers


@pytest.fixture
def wallet(temp_db):
    insert_user(temp_db.DB_FILE, 101, balance=20)
    insert_user(temp_db.DB_FILE, 102, referred_by=101)
    temp_db.update_setting("referral_withdraw_enabled", "true")
    temp_db.update_setting("referral_withdraw_sbp_enabled", "true")
    temp_db.update_setting("minimum_withdrawal", "100")
    ok, msg, method = temp_db.add_referral_payout_method(101, "sbp", "+79001234567", bank_name="Сбер")
    assert ok, msg
    assert temp_db.adjust_user_referral_balance(101, 1000)
    return temp_db, method


def test_paid_withdrawal_reuses_reservation_and_never_inflates_earnings(wallet):
    db, method = wallet
    ok, msg, wid = db.create_referral_withdrawal_request(101, 100, method)
    assert ok, msg
    for status in ("new", "processing", "paid"):
        if status != "new":
            assert db.update_referral_withdrawal_request_status(wid, status)[0]
        withdrawal, manual = tiers.history(101)["items"]
        assert withdrawal["title"] == f"Вывод · СБП · №{wid}"
        assert withdrawal["amount"] == -100 and withdrawal["status"] == status
        assert manual["amount"] == 1000 and manual["kind"] == "admin"
        assert db.get_referral_balance(101) == 900
    assert withdrawal["processed_at"] and withdrawal["status_label"] == "Выплачено"
    assert not db.update_referral_withdrawal_request_status(wid, "paid")[0]
    assert tiers.history(102)["items"] == []
    assert db.accrue_referral_reward_once("p", 101, 15) == "accrued"
    assert db.accrue_referral_reward_once("p", 101, 15) == "already"
    summary = tiers.summary(101)
    assert summary["withdrawn"] == 100 and summary["available"] == 915
    assert summary["earned"] == summary["earned_month"] == 15
    assert sum(r["amount"] for r in tiers.history(101)["items"]) == 915


def test_rejection_has_both_movements_and_stable_pages(wallet):
    db, method = wallet
    ok, msg, wid = db.create_referral_withdrawal_request(101, 200, method)
    assert ok, msg
    assert db.update_referral_withdrawal_request_status(wid, "rejected", reject_reason="причина")[0]
    assert not db.update_referral_withdrawal_request_status(wid, "rejected", reject_reason="повтор")[0]
    pages = [tiers.history(101, page=i, limit=1) for i in (1, 2, 3)]
    assert [p["has_more"] for p in pages] == [True, True, False]
    rows = [p["items"][0] for p in pages]
    assert [(r["kind"],r["amount"]) for r in rows] == [
        ("withdrawal_refund", 200), ("withdrawal", -200), ("admin", 1000)
    ]
    assert rows[0]["created_at"] == rows[1]["processed_at"]
    assert rows[1]["status"] == "rejected" and rows[0]["request_id"] == wid
    assert db.get_referral_balance(101) == 1000 and tiers.summary(101)["withdrawn"] == 0


def test_atomic_transfer_and_balance_changes(wallet):
    db, _ = wallet
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: referral_operations.transfer_to_main(101, 600, "test"), range(2)))
    assert sum(results) == 1
    assert db.get_balance(101) == 620
    assert db.adjust_user_referral_balance(101, -80)
    assert not db.adjust_user_referral_balance(101, float("nan"))
    assert db.deduct_from_referral_balance(101, 30)
    assert db.refund_payment_once("failed", 101, 30, "ReferralBalance")
    assert not db.refund_payment_once("failed", 101, 30, "ReferralBalance")
    rows = tiers.history(101)["items"]
    assert sorted((r["kind"],r["amount"]) for r in rows) == [
        ("admin", -80), ("admin", 1000), ("refund", 30), ("spend", -30), ("transfer", -600)
    ]
    assert db.get_referral_balance(101) == sum(r["amount"] for r in rows) == 320
    with sqlite3.connect(db.DB_FILE) as conn:
        for table in ("transactions", "referral_balance_changes"):
            conn.execute(f"""CREATE TRIGGER fail_{table} BEFORE INSERT ON {table}
                BEGIN SELECT RAISE(ABORT,'fail'); END""")
    assert not referral_operations.transfer_to_main(101, 100, "test")
    assert not db.adjust_user_referral_balance(101, 10)
    assert not db.deduct_from_referral_balance(101, 10)
    assert db.get_balance(101) == 620 and db.get_referral_balance(101) == 320
    assert tiers.history(101)["items"] == rows


def test_existing_history_survives_repeated_migrations(temp_db):
    insert_user(temp_db.DB_FILE, 101, referral_balance=900)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("DROP TABLE referral_balance_changes")
        conn.execute("""INSERT INTO referral_withdrawal_requests
            (id,user_id,amount,status,method_type,requisite_value,created_at,processed_at)
            VALUES (8,101,100,'paid','sbp','secret','2026-12-28 17:07:57','2026-12-28 17:09:00')""")
        conn.executemany("""INSERT INTO transactions
            (user_id,payment_id,amount_rub,status,payment_method,created_date)
            VALUES (101,?,?,?,?, '2026-01-01 10:00:00')""", [
                ("refpayout:8", -100, "paid", "referral_payout"),
                ("spend", 11, "paid", "ReferralBalance"),
                ("pending", 100, "pending", "ReferralBalance"),
                ("transfer", 23, "paid", "ReferralTransfer"),
            ])
    temp_db.run_migration()
    temp_db.run_migration()
    rows = tiers.history(101)["items"]
    assert [r["amount"] for r in rows] == [-100, -23, -11]
    assert rows[0]["request_id"] == 8 and "secret" not in str(rows)
    assert temp_db.get_referral_balance(101) == 900


def test_legacy_start_is_recorded_once(wallet):
    db, _ = wallet
    db.update_setting("referral_reward_type", "fixed_start_referrer")
    db.update_setting("referral_on_start_referrer_amount", "25")
    assert attribution.credit_start_bonus(102, 101)
    assert not attribution.credit_start_bonus(102, 101)
    assert [r["amount"] for r in tiers.history(101)["items"] if r["kind"] == "start"] == [25]
