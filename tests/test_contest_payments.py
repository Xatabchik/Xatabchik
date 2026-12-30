"""Contest side effects use a temporary ledger and stubbed delivery only."""

import asyncio
import io
import json
import sqlite3
import time
import urllib.request
from unittest.mock import Mock

import pytest

from conftest import insert_user
from shop_bot import contest_payments


def _transaction(conn, pid, at, *, buyer=2, action="new", amount=100, status="paid", **extra):
    conn.execute(
        """INSERT INTO transactions
           (payment_id,user_id,status,amount_rub,payment_method,metadata,created_date)
           VALUES (?,?,?,?,'Balance',?,datetime(?,'unixepoch'))""",
        (pid, buyer, status, amount, json.dumps({"action": action, **extra}), at),
    )


@pytest.mark.parametrize("action", ["new", "extend"])
def test_first_subscription_uses_paid_history_not_just_raffle_history(temp_db, action):
    now = int(time.time())
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        _transaction(conn, "current", now)
        _transaction(conn, "later", now + 1)
        _transaction(conn, "other", now - 100, buyer=3)
        _transaction(conn, "free", now - 100, amount=0)
        _transaction(conn, "trial", now - 100, is_trial=True)
        _transaction(conn, "gift", now - 100, action="gift")
        _transaction(conn, "deposit", now - 100, action="top_up")
        _transaction(conn, "pending", now - 100, status="pending")
        _transaction(conn, "returned", now - 100, status="refunded")
        assert contest_payments.is_first_subscription(conn, 2, "current", now)
        _transaction(conn, "prior", now - 1, action=action, status="completed")
        assert not contest_payments.is_first_subscription(conn, 2, "current", now)


def test_old_invoice_paid_after_retry_does_not_steal_first_subscription(temp_db):
    now = int(time.time())
    assert temp_db.claim_processed_payment("older-invoice")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        _transaction(conn, "older-invoice", now - 90)
        assert contest_payments.is_first_subscription(conn, 2, "first", now - 10)
        assert not contest_payments.is_first_subscription(conn, 2, "next", now + 10)


def test_first_subscription_checks_applied_auto_renewals_only(temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("""INSERT INTO auto_renew_charges
            (charge_id,key_id,user_id,price,days,target_ms,state,created_at,updated_at)
            VALUES ('auto',2,2,200,30,86400000,'charged',100,100)""")
        assert contest_payments.is_first_subscription(conn, 2, "current", 120)
        conn.execute("UPDATE auto_renew_charges SET state='applied'")
        assert not contest_payments.is_first_subscription(conn, 2, "current", 120)


def _deliver(pid, *, buyer=2, action="new"):
    asyncio.run(
        contest_payments.award_after_payment(
            pid,
            buyer,
            action,
            100,
            subscription_days=30,
            host_name="A",
            plan_id=12,
        )
    )


def _job(temp_db, pid):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        return dict(conn.execute("SELECT * FROM raffle_payment_jobs WHERE payment_id=?", (pid,)).fetchone())


def test_retry_preserves_event_while_paused_and_uses_saved_delivery_details(temp_db, monkeypatch):
    from shop_bot import contests

    award = Mock(side_effect=[sqlite3.OperationalError("busy"), 0])
    monkeypatch.setattr(contests, "award", award)
    monkeypatch.setattr(time, "time", lambda: 1000)
    _deliver("original")
    job = _job(temp_db, "original")
    assert job["state"] == "pending" and job["last_error"] == "OperationalError"
    contest_payments.retry_pending()
    assert award.call_count == 1
    monkeypatch.setattr(time, "time", lambda: 2000)
    temp_db.update_setting("contests_enabled", "false")
    contest_payments.retry_pending()
    assert award.call_count == 1
    temp_db.update_setting("contests_enabled", "true")
    contest_payments.retry_pending()
    award.assert_called_with(
        "original",
        2,
        "new",
        100.0,
        subscription_days=30,
        host_name="A",
        plan_id=12,
        now=1000,
    )
    assert _job(temp_db, "original")["state"] == "done"
    _deliver("original", buyer=3, action="extend")
    assert award.call_count == 2  # zero tickets is a final decision


def test_unfulfilled_payment_never_awarded_and_pause_is_final(temp_db, monkeypatch):
    from shop_bot import contests

    award = Mock()
    monkeypatch.setattr(contests, "award", award)
    temp_db.update_setting("contests_enabled", "false")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        contest_payments.snapshot_payment(conn, "paused", {"action": "new", "price": 100})
    temp_db.update_setting("contests_enabled", "true")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        contest_payments.snapshot_payment(conn, "failed", {"action": "new", "price": 100})
    _deliver("paused")
    contest_payments.retry_pending()
    assert _job(temp_db, "paused")["state"] == "paused"
    assert _job(temp_db, "failed")["state"] == "awaiting"
    award.assert_not_called()
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert not contest_payments.is_first_subscription(conn, 2, "later", int(time.time()) + 2)


def test_refund_supersedes_pending_award_and_retries_only_refund(temp_db, monkeypatch):
    from shop_bot import contests

    award = Mock(side_effect=RuntimeError())
    refund = Mock(side_effect=[RuntimeError(), 0])
    monkeypatch.setattr(contests, "award", award)
    monkeypatch.setattr(contests, "refund_payment", refund)
    _deliver("reversed")
    contest_payments.record_refund("reversed", actor="provider")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert contest_payments.is_refunded(conn, "reversed")
    later = _job(temp_db, "reversed")["paid_at"] + 100
    monkeypatch.setattr(time, "time", lambda: later)
    contest_payments.retry_pending()
    contest_payments.record_refund("reversed")
    _deliver("reversed")
    assert _job(temp_db, "reversed")["state"] == "refunded"
    assert award.call_count == 1
    assert refund.call_count == 2
    refund.assert_called_with("reversed", actor="provider")


def test_same_second_later_decision_does_not_steal_retry(temp_db, monkeypatch):
    from shop_bot import contests

    monkeypatch.setattr(time, "time", lambda: 1000)
    checked = []

    def award(pid, buyer, action, amount, *, now, **kwargs):
        with contests._db(write=True) as conn:
            checked.append((pid, contest_payments.is_first_subscription(conn, buyer, pid, now)))
            if len(checked) == 1:
                raise sqlite3.OperationalError("transient error")
            conn.execute(
                "INSERT INTO raffle_processed VALUES (?,?,?,?,'ok','{}')", (pid, buyer, action, now)
            )
        return 1

    monkeypatch.setattr(contests, "award", award)
    _deliver("first")
    _deliver("second", action="extend")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        _transaction(conn, "second", 1000)
    monkeypatch.setattr(time, "time", lambda: 1020)
    contest_payments.retry_pending()
    assert checked == [("first", True), ("second", False), ("first", True)]


def _contest(now):
    from shop_bot import contests

    return contests.save(
        None,
        {
            "starts_at": now - 10,
            "ends_at": now + 10,
            "draw_at": now + 30,
        },
        True,
        now=now,
    )


def test_real_award_retry_after_end_not_duplicated_by_later_extension(temp_db, monkeypatch):
    from shop_bot import contests

    insert_user(temp_db.DB_FILE, 1)
    insert_user(temp_db.DB_FILE, 2, referred_by=1)
    _contest(1000)
    award = contests.award
    monkeypatch.setattr(time, "time", lambda: 1000)
    monkeypatch.setattr(contests, "award", Mock(side_effect=RuntimeError()))
    _deliver("first")
    monkeypatch.setattr(contests, "award", award)
    _deliver("second", action="extend")
    monkeypatch.setattr(time, "time", lambda: 1020)
    contest_payments.retry_pending()
    _deliver("first")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert (
            conn.execute("""SELECT payment_id,user_id,count(*) FROM raffle_tickets
            GROUP BY payment_id,user_id ORDER BY payment_id,user_id""").fetchall()
            == [
                ("first", 1, 2),
                ("first", 2, 1),
                ("second", 2, 1),
            ]
        )


def test_slow_delivery_does_not_repeat_an_already_issued_invitation(temp_db, monkeypatch):
    insert_user(temp_db.DB_FILE, 1)
    insert_user(temp_db.DB_FILE, 2, referred_by=1)
    _contest(1000)
    monkeypatch.setattr(time, "time", lambda: 1000)
    assert temp_db.claim_processed_payment("slow", metadata={"action": "new", "price": 100})
    monkeypatch.setattr(time, "time", lambda: 1002)
    _deliver("fast")
    _deliver("slow")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert conn.execute("SELECT count(*) FROM raffle_tickets WHERE reason='invite'").fetchone()[0] == 2


def test_contest_error_never_replays_key_or_financial_reward(temp_db, monkeypatch):
    from shop_bot import contests
    from test_referral_reward_idempotent import _setup, _meta, _run, _rewards, _paid_transactions

    plan, key = _setup(temp_db, monkeypatch)
    award = Mock(side_effect=[RuntimeError("unavailable"), 1])
    monkeypatch.setattr(contests, "award", award)
    meta = _meta(plan, key, "external")
    assert _run(meta)
    assert _run(meta)
    assert _rewards(temp_db, "external") == [("purchase", 50.0)]
    assert _paid_transactions(temp_db, "external") == 1
    job = _job(temp_db, "external")
    assert job["state"] == "pending"
    monkeypatch.setattr(time, "time", lambda: job["retry_at"])
    contest_payments.retry_pending()
    assert _job(temp_db, "external")["state"] == "done"
    assert _rewards(temp_db, "external") == [("purchase", 50.0)]
    assert award.call_count == 2


def test_delivery_queue_write_recovers_from_confirmed_ledger_only(temp_db, monkeypatch):
    from shop_bot import contests
    from shop_bot.bot.user_router import fulfillment
    from test_referral_reward_idempotent import _setup, _meta, _run, _rewards

    plan, key = _setup(temp_db, monkeypatch)
    meta = _meta(plan, key, "recovery")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        contest_payments.snapshot_payment(conn, "not-delivered", meta)
        _transaction(conn, "not-delivered", int(time.time()))
    award = Mock(return_value=1)
    monkeypatch.setattr(contests, "award", award)

    async def fail_to_enqueue(*args, **kwargs):
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(fulfillment, "award_after_payment", fail_to_enqueue)
    assert _run(meta)
    assert _rewards(temp_db, "recovery") == [("purchase", 50.0)]
    contest_payments.retry_pending()
    assert _job(temp_db, "recovery")["state"] == "done"
    assert _job(temp_db, "not-delivered")["state"] == "awaiting"
    award.assert_called_once()
    assert award.call_args.kwargs["plan_id"] == plan


@pytest.mark.parametrize("drawn", [False, True])
def test_confirmed_refund_applies_to_both_owners_but_preserves_winner(temp_db, monkeypatch, drawn):
    from shop_bot import contests

    insert_user(temp_db.DB_FILE, 1)
    insert_user(temp_db.DB_FILE, 2, referred_by=1)
    cid = _contest(1000)
    monkeypatch.setattr(time, "time", lambda: 1000)
    _deliver("paid")
    if drawn:
        contests.record_winner(cid, 1, 1, now=1020)
    contest_payments.record_refund("paid")
    contest_payments.record_refund("paid")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        rows = conn.execute(
            "SELECT user_id,status FROM raffle_tickets WHERE payment_id='paid' ORDER BY number"
        ).fetchall()
        assert rows == [(2, "won" if drawn else "refunded"), (1, "refunded"), (1, "refunded")]
        assert conn.execute("SELECT count(*) FROM raffle_winners").fetchone()[0] == int(drawn)
        if drawn:
            assert conn.execute("SELECT 1 FROM raffle_history WHERE action LIKE '%проверка%'").fetchone()


@pytest.mark.parametrize("method", ["Balance", "ReferralBalance", "YooKassa", "TON"])
def test_payment_snapshot_is_taken_before_dispatch_or_panel_call(temp_db, monkeypatch, method):
    pid = "snapshot"
    meta = {"action": "new", "user_id": 2, "price": 100, "payment_method": method}
    temp_db.update_setting("contests_enabled", "false")
    monkeypatch.setattr(time, "time", lambda: 1000)
    if method == "TON":
        assert temp_db.create_pending_transaction(pid, 2, 100, dict(meta, amount_ton=1))
        assert temp_db.find_and_complete_ton_transaction(pid, 1)
    elif method == "YooKassa":
        assert temp_db.create_payload_pending(pid, 2, 100, meta)
        assert temp_db.find_and_complete_pending_transaction(pid)
    else:
        assert temp_db.claim_processed_payment(pid, metadata=meta)
    assert _job(temp_db, pid)["paid_at"] == 1000
    temp_db.update_setting("contests_enabled", "true")
    monkeypatch.setattr(time, "time", lambda: 1200)
    if method in {"TON", "YooKassa"}:
        assert temp_db.claim_processed_payment(pid, metadata=meta)
    _deliver(pid)
    assert _job(temp_db, pid)["state"] == "paused"


def test_refund_requires_credit_and_does_not_mutate_money_twice(temp_db, monkeypatch):
    insert_user(temp_db.DB_FILE, 2)
    _contest(int(time.time()))
    _deliver("paid")
    with monkeypatch.context() as patch:
        patch.setattr(temp_db, "add_to_balance", lambda *args: False)
        assert not temp_db.refund_payment_once("paid", 2, 100, "Balance")
    assert _job(temp_db, "paid")["state"] == "done"
    assert temp_db.refund_payment_once("paid", 2, 100, "Balance")
    assert not temp_db.refund_payment_once("paid", 2, 100, "Balance")
    assert temp_db.get_balance(2) == 100
    assert _job(temp_db, "paid")["state"] == "refunded"
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert conn.execute("SELECT status FROM raffle_tickets").fetchone() == ("refunded",)


def _paid_invoice(db, method, key, provider_id):
    meta = {"action": "new", "user_id": 2, "price": 100, "payment_method": method, key: provider_id}
    db.create_payload_pending("paid", 2, 100, meta)
    assert db.find_and_complete_pending_transaction("paid")
    _deliver("paid")


def test_rollypay_verified_refund_of_paid_invoice_only(temp_db, monkeypatch):
    from test_rollypay import _flask_client, _sign
    from shop_bot.modules import rollypay_api

    temp_db.update_setting("rollypay_api_key", "api-key")
    temp_db.update_setting("rollypay_signing_secret", "secret")
    _paid_invoice(temp_db, "RollyPay", "rollypay_payment_id", "rp1")
    client = _flask_client(temp_db)
    remote = {"status": "paid", "order_id": "paid", "id": "rp1"}
    monkeypatch.setattr(rollypay_api, "get_payment_sync", lambda *args: remote)

    def webhook():
        body = json.dumps(
            {"event_type": "payment.refunded", "order_id": "paid", "payment_id": "rp1"}
        ).encode()
        assert client.post("/rollypay-webhook", data=body, headers=_sign(body, "secret")).status_code == 200

    webhook()
    assert _job(temp_db, "paid")["state"] == "done"
    remote["status"] = "refunded"
    webhook()
    assert _job(temp_db, "paid")["state"] == "refunded"
    assert temp_db.get_pending_status("paid") == "paid"


def test_platega_verified_chargeback_must_match_provider_id(temp_db, monkeypatch):
    from test_rollypay import _flask_client
    from shop_bot.modules import platega_api

    temp_db.update_setting("platega_merchant_id", "shop")
    temp_db.update_setting("platega_secret", "secret")
    _paid_invoice(temp_db, "Platega", "platega_transaction_id", "p1")
    client = _flask_client(temp_db)
    headers = {"X-MerchantId": "shop", "X-Secret": "secret"}
    remote = {"status": "CHARGEBACKED", "payload": "paid"}
    monkeypatch.setattr(platega_api, "get_transaction_sync", lambda *args: remote)
    for txid, state in [("other", "done"), ("p1", "refunded")]:
        response = client.post("/platega-webhook", json=dict(remote, id=txid), headers=headers)
        assert response.status_code == 200
        assert _job(temp_db, "paid")["state"] == state
        assert temp_db.get_pending_status("paid") == "paid"


def test_yookassa_refund_requires_full_api_confirmed_amount(temp_db, monkeypatch):
    from test_yookassa_webhook import _flask_client

    provider_id = "cafee123-1234-1234-1234-000000000123"
    _paid_invoice(temp_db, "YooKassa", "yookassa_payment_id", provider_id)
    client = _flask_client()
    payload = {"event": "refund.succeeded", "object": {"id": "refund-1", "payment_id": provider_id}}
    remote = {
        "status": "succeeded",
        "id": provider_id,
        "metadata": {"payment_id": "paid"},
        "amount": {"value": "100.00", "currency": "RUB"},
    }

    def verify(request, **kwargs):
        assert request.full_url.endswith("/payments/" + provider_id)
        return io.BytesIO(json.dumps(remote).encode())

    monkeypatch.setattr(urllib.request, "urlopen", verify)
    for amount, state in [("0.00", "done"), ("10.00", "done"), ("100.00", "refunded")]:
        remote["refunded_amount"] = {"value": amount, "currency": "RUB"}
        assert client.post("/yookassa-webhook", json=payload).status_code == 200
        assert _job(temp_db, "paid")["state"] == state
        assert temp_db.get_pending_status("paid") == "paid"
