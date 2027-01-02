"""Все операции локальны: временная БД и имитация платёжной системы."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
import re
import sqlite3
from threading import Event
from unittest.mock import Mock

import bcrypt
import pytest

from shop_bot import support_refunds as refunds
from shop_bot.modules import refund_providers
from shop_bot.support_refund_policy import RefundError, minor_units, renewal_status, window

LOGIN = "finance"
START = "2026-01-15 11:30:00"
SUBMITTED = "2026-01-16 11:30:00"
PROVIDER_ID = "0d05e163-85bc-4607-b2ec-2e1bc92a1155"


@pytest.fixture
def shop(temp_db, monkeypatch):
    temp_db.update_setting("panel_login", LOGIN)
    temp_db.update_setting("panel_password", bcrypt.hashpw(b"test", bcrypt.gensalt(4)).decode())
    temp_db.update_setting("yookassa_shop_id", "2222")
    temp_db.update_setting("platega_merchant_id", "3333")
    temp_db.update_setting("receipt_email", "")
    monkeypatch.setenv("SUPPORT_REFUND_ADMINS", LOGIN)
    monkeypatch.setenv("SUPPORT_REFUNDS_ENABLED", "1")
    monkeypatch.setattr("shop_bot.npd_worker.npd_admin_status", lambda: {"connected": False})
    monkeypatch.setattr(
        refund_providers,
        "preview",
        Mock(
            return_value={
                "state": "ready",
                "refunded": Decimal(0),
                "fee": "0 ₽",
            }
        ),
    )
    monkeypatch.setattr(
        refund_providers,
        "issue",
        Mock(
            return_value={
                "state": "pending",
                "refund_id": "r1",
            }
        ),
    )
    monkeypatch.setattr(
        refund_providers,
        "reconcile",
        Mock(
            return_value={
                "state": "succeeded",
                "refund_id": "r1",
                "refunded": Decimal("500.00"),
            }
        ),
    )
    return temp_db


def _ticket(
    shop,
    *,
    pid="p1",
    method="YooKassa",
    status="paid",
    meta=None,
    owner=7,
    receipt="receipt",
    start=START,
    submitted=SUBMITTED,
):
    meta = (
        meta
        if meta is not None
        else {
            "yookassa_payment_id": PROVIDER_ID,
            "yookassa_shop_id": "2222",
        }
    )
    raw = json.dumps(dict(meta, payment_method=method, action="extend", user_id=owner))
    with sqlite3.connect(shop.DB_FILE) as db:
        if pid:
            db.execute(
                """INSERT INTO transactions
                (payment_id,user_id,status,amount_rub,payment_method,metadata) VALUES (?,?,?,500,?,?)""",
                (pid, owner, status, method, raw),
            )
            db.execute(
                """INSERT INTO pending_transactions(payment_id,user_id,status,amount_rub,metadata)
                          VALUES (?,?,'paid',500,?)""",
                (pid, owner, raw),
            )
            if start:
                db.execute(
                    """INSERT INTO support_periods(payment_id,user_id,starts_at,auto,paid_at)
                              VALUES (?,?,?,0,'2026-01-10 10:00:00')""",
                    (pid, owner, start),
                )
        tid = db.execute(
            """INSERT INTO support_tickets
            (category,user_id,payment_id,refund_requested_at,updated_at,payment_snapshot)
            VALUES('refund',7,?,?,'2020-01-01','{"amount":999999}')""",
            (pid, submitted),
        ).lastrowid
        if receipt:
            db.execute(
                """INSERT INTO support_messages(ticket_id,sender,content,media,attachment_kind)
                          VALUES(?,'user','Документ','path.jpg',?)""",
                (tid, receipt),
            )
    return tid


def _decision(amount="500", **extra):
    return {
        "revision": "0",
        "choice": "approve",
        "ground": "4.3",
        "reason": "Исключение сервиса",
        "proof": "yes",
        "access": "provided",
        "legal_checked": "yes",
        "period_checked": "yes",
        "amount": amount,
        **extra,
    }


def _approve(tid, amount="500", mode="api", **extra):
    refunds.decide(tid, LOGIN, _decision(amount, revision=str(refunds.details(tid)["revision"]), **extra))
    return refunds.preview(tid, LOGIN, mode, refunds.details(tid)["revision"])


@pytest.fixture
def finance(shop):
    from shop_bot.webhook_server import app

    panel = app.create_webhook_app(Mock(get_status=lambda: {"is_running": False}))
    panel.config.update(TESTING=True, WTF_CSRF_ENABLED=True)
    client = panel.test_client()
    with client.session_transaction() as session:
        session.update(logged_in=True, username=LOGIN)
    return client


def _quick(page, ground="4.2"):
    form = page.split('class="sp-stack sp-prepare"')[1].split("</form>")[0]
    data = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form))
    assert 'value="500.00"' in form
    return dict(data, amount="500.00", ground=ground, checked="yes")


def test_transaction_buttons_and_direct_refund_without_opening_another_ticket(shop, finance):
    tid = _ticket(shop)
    with sqlite3.connect(shop.DB_FILE) as db:
        db.execute("UPDATE support_tickets SET payment_id='other' WHERE ticket_id=?", (tid,))
        tx = db.execute("SELECT transaction_id FROM transactions").fetchone()[0]
        for pid, status, method in [("unpaid", "pending", "YooKassa"), ("withdraw", "paid", "Payout")]:
            db.execute("""INSERT INTO transactions(payment_id,user_id,status,amount_rub,payment_method)
                          VALUES (?,7,?,500,?)""", (pid, status, method))
    url = f"/support/transactions/{tx}/refund"
    for page in (finance.get("/analytics/transactions").text, finance.get("/dashboard/transactions.partial").text,
                 finance.get("/users/7/transactions.partial").json["html"]):
        assert url in page and page.count("/support/transactions/") == 1
    assert "/support/transactions/" not in finance.get("/analytics/transactions?reconcile=1").text
    assert finance.get(f"/support/transactions/{tx+1}/refund").status_code == 404
    page = finance.get(url)
    assert "no-store" in page.headers["Cache-Control"]
    form = _quick(page.text)
    assert finance.post(url, data={}).status_code == 400
    assert finance.post(url, data=form | {"user_id": 8}).status_code == 400
    assert finance.post(url, data=form).status_code == 303  # нет чека
    form["receipt_reference"] = "Выписка №123"
    for extra in ({"amount": "200"}, {"snapshot": "old"}, {"checked": ""}, {"mode": "manual"}):
        assert finance.post(url, data=form | extra).status_code == 303
    with sqlite3.connect(shop.DB_FILE) as db:
        assert db.execute("SELECT ticket_id,status FROM support_tickets").fetchall() == [(tid, "open")]
        assert not db.execute("SELECT * FROM support_refund_proofs").fetchall()
    refund_providers.preview.assert_not_called()
    result = finance.post(url, data=form)
    assert result.status_code == 303
    card = result.location.split("#")[0]
    assert card != f"/support/{tid}"
    assert "Шаг 2 из 2" in finance.get(card).text
    assert finance.get(url).location == result.location
    assert finance.post(url, data=form, follow_redirects=True).status_code == 200
    refund_providers.preview.assert_called_once()
    refund_providers.issue.assert_not_called()
    with sqlite3.connect(shop.DB_FILE) as db:
        assert db.execute("SELECT payment_id,status,created_by_admin FROM support_tickets ORDER BY ticket_id").fetchall() == [
            ("other", "open", 0), ("p1", "closed", 1)]
        assert db.execute("SELECT payment_id,actor,reference FROM support_refund_proofs").fetchall() == [
            ("p1", LOGIN, "Выписка №123")]
    with finance.session_transaction() as session:
        nonce = session["support_refund_quote"]["nonce"]
    confirm = dict(csrf_token=form["csrf_token"], nonce=nonce, confirm="yes", password="test")
    assert finance.post(card + "/refund/execute", data=confirm).status_code == 303
    assert finance.post(card + "/refund/execute", data=confirm).status_code == 403
    assert "В обработке · транзакция" in finance.get("/analytics/transactions").text
    refund_providers.issue.assert_called_once()


def test_existing_request_quick_approval_from_review_and_retry(shop, finance, monkeypatch):
    tid = _ticket(shop)
    refunds.decide(tid, LOGIN, _decision(choice="review"))
    monkeypatch.setenv("SUPPORT_REFUNDS_ENABLED", "yookassa_test")
    shop.update_setting("yookassa_secret_key", "test_example")
    card = f"/support/{tid}"
    assert finance.get("/support/transactions/1/refund").location == card + "#refund"
    page = finance.get(card).text
    assert "Шаг 1 из 2" in page and 'name="receipt_reference"' not in page
    form = _quick(page, "4.3")
    monkeypatch.delenv("SUPPORT_REFUND_ADMINS")
    assert finance.post(card + "/refund/prepare", data=form).status_code == 403
    monkeypatch.setenv("SUPPORT_REFUND_ADMINS", LOGIN)
    refund_providers.preview.return_value = {"state": "unavailable"}
    page = finance.post(card + "/refund/prepare", data=form, follow_redirects=True).text
    assert "Возврат одобрен" in page and 'name="nonce"' not in page
    assert refund_providers.preview.call_args.kwargs["sandbox"] is True
    assert finance.post(card + "/refund/prepare", data=form).status_code == 303
    refund_providers.preview.assert_called_once()
    assert len(refunds.details(tid)["decisions"]) == 2
    refund_providers.issue.assert_not_called()


def test_refund_from_related_open_ticket_uses_debit_and_rechecks_changes(shop, finance):
    tid = _ticket(shop, method="Balance", meta={}, receipt=None)
    with sqlite3.connect(shop.DB_FILE) as db:
        db.execute("UPDATE support_tickets SET category='renewal', refund_requested_at=NULL")
    url = "/support/transactions/1/refund"
    assert url in finance.get(f"/support/{tid}").text
    page = finance.get(url).text
    assert 'name="receipt_reference"' not in page
    form = _quick(page)
    assert form["mode"] == "manual"
    with sqlite3.connect(shop.DB_FILE) as db:
        db.execute("UPDATE support_periods SET starts_at=CURRENT_TIMESTAMP")
    finance.post(url, data=form)
    assert finance.get(url).status_code == 200
    form = _quick(finance.get(url).text)
    assert finance.post(url, data=form).location == f"/support/{tid}#refund"
    assert "Записать возврат 500.00 RUB" in finance.get(f"/support/{tid}").text
    refund_providers.preview.assert_not_called()
    refund_providers.issue.assert_not_called()


@pytest.mark.parametrize(
    ("submitted", "expected"),
    [
        ("2026-01-16T14:29:59+03:00", True),
        ("2026-01-16T14:30:00+03:00", True),
        ("2026-01-16T14:30:00.000001+03:00", False),
        ("2026-01-16T14:30:01+03:00", False),
        ("2026-01-10 11:00", True),
        (None, None),
    ],
)
def test_exact_window(submitted, expected):
    assert window(START, submitted, False)["eligible"] is expected
    assert window(START, submitted, True)["eligible"] is False
    assert window(None, submitted, False)["eligible"] is None


@pytest.mark.parametrize("value", ["0", "-1", "+3", "1e3", "0.001", "NaN", "Inf", "999999999999999999"])
def test_no_rounding_or_special_values(value):
    with pytest.raises(RefundError):
        minor_units(value, "RUB")
    assert minor_units("12,34", "RUB") == 1234
    assert minor_units("0.000000001", "TON") == 1
    with pytest.raises(RefundError):
        minor_units("1.5", "XTR")


def test_42_paid_but_not_delivered(shop):
    tid = _ticket(shop, status="pending", start=None, submitted="2026-06-01")
    facts = dict(ground="4.2", access="absent", service_fault="yes", impossible="yes")
    for changes in (
        {"amount": "499"},
        {"choice": "deny"},
        {"access": "unknown"},
        {"service_fault": "no"},
        {"impossible": "no"},
        {"ground": "law"},
    ):
        with pytest.raises(RefundError):
            refunds.decide(tid, LOGIN, _decision(**(facts | changes)))
    quote = _approve(tid, **facts)
    assert quote["total"] == quote["amount"] == 50000
    assert not refund_providers.issue.called
    assert shop.claim_processed_payment("p1")
    with pytest.raises(RefundError, match="Выдача"):
        refunds.execute(quote, LOGIN)


@pytest.mark.parametrize("variant", ["wrong_user", "not_receipt", "no_identification", "unpaid", "expired"])
def test_unsafe_approval_blocked(shop, variant):
    tid = _ticket(
        shop,
        owner=8 if variant == "wrong_user" else 7,
        receipt="ping" if variant == "not_receipt" else "receipt",
        pid=None if variant == "no_identification" else "p1",
        status="cancelled" if variant == "unpaid" else "paid",
        submitted="2026-01-16 11:30:01" if variant == "expired" else SUBMITTED,
    )
    with pytest.raises(RefundError):
        refunds.decide(tid, LOGIN, _decision())
    refunds.decide(tid, LOGIN, _decision(choice="request", ground="4.4"))
    assert not refunds.details(tid)["ready"]
    refund_providers.issue.assert_not_called()


def test_manual_binding_requires_owner_and_does_not_move_deadline(shop):
    tid = _ticket(shop, pid=None)
    with sqlite3.connect(shop.DB_FILE) as db:
        for uid, pid in [(8, "foreign"), (7, "mine")]:
            db.execute(
                """INSERT INTO transactions(payment_id,user_id,status,amount_rub,payment_method)
                          VALUES (?,?,'paid',100,'Balance')""",
                (pid, uid),
            )
    with pytest.raises(RefundError):
        refunds.bind_payment(tid, LOGIN, "foreign")
    refunds.bind_payment(tid, LOGIN, "mine")
    case = refunds.details(tid)
    assert (case["payment_id"], case["submitted"], case["total"]) == ("mine", SUBMITTED, 10000)
    with pytest.raises(RefundError):
        refunds.bind_payment(tid, LOGIN, "mine")


def test_window_uses_earliest_request_for_owner_even_after_rebinding(shop):
    first = _ticket(shop)
    refunds.decide(first, LOGIN, _decision(choice="review"))
    assert shop.set_ticket_status(first, "closed")
    with sqlite3.connect(shop.DB_FILE) as db:
        db.execute("""INSERT INTO support_tickets(user_id,payment_id,status,refund_requested_at)
                      VALUES (8,'p1','closed','2025-01-01')""")
    again = _ticket(shop, pid=None, submitted="2026-05-01")
    refunds.bind_payment(again, LOGIN, "p1")
    for _ in range(2):
        case = refunds.details(again)
        assert case["submitted"] == "2026-01-16 11:30:00+00:00"
        assert case["window"]["eligible"] is True
        if shop.get_ticket(first):
            assert shop.delete_ticket(first)


@pytest.mark.parametrize(
    ("method", "meta", "currency", "amount"),
    [
        ("CryptoBot", {"paid_asset": "USDT", "paid_amount": "2.000001"}, "USDT", 2000001),
        ("Heleket", {"paid_asset": "BTC", "paid_amount": "0.00000001"}, "BTC", 1),
        ("Telegram Stars", {"stars_bot_id": 887766, "stars_amount": 127}, "XTR", 127),
    ],
)
def test_original_amount_not_ruble_estimate(shop, method, meta, currency, amount):
    case = refunds.details(_ticket(shop, method=method, meta=meta))
    assert (case["currency"], case["total"]) == (currency, amount)
    if currency == "XTR":
        assert case["stars_bot_id"] == 887766


def test_auto_renewal_is_not_discretionary(shop):
    tid = _ticket(shop, pid=None, receipt=None)
    with sqlite3.connect(shop.DB_FILE) as db:
        db.execute("UPDATE support_tickets SET payment_id='autorenew:1:100' WHERE ticket_id=?", (tid,))
        db.execute("""INSERT INTO auto_renew_charges
            (charge_id, user_id,key_id,price,days,state,created_at,updated_at,target_ms)
            VALUES('autorenew:1:100',7,1,500,30,'applied',1768476600,1768476610,1771068600000)""")
    case = refunds.details(tid)
    assert case["automatic"] and case["document"] and case["total"] == 50000
    with pytest.raises(RefundError):
        refunds.decide(tid, LOGIN, _decision())
    with pytest.raises(RefundError):
        refunds.decide(tid, LOGIN, _decision(choice="deny", ground="4.8–4.10"))
    assert _approve(tid, mode="manual", ground="law")["amount"] == 50000
    assert renewal_status(START, SUBMITTED, "2026-01-17") == "Списание до отключения"
    for disabled in (START, SUBMITTED, None):
        assert "проверка" in renewal_status(START, SUBMITTED, disabled)


@pytest.mark.parametrize(
    ("method", "meta"),
    [
        ("Telegram Stars", {"stars_amount": 500}),
        ("TON Connect", {"ton_amount": "500"}),
        ("CryptoBot", {"paid_asset": "USDT", "paid_amount": "500"}),
        ("Heleket", {"paid_asset": "USDT", "paid_amount": "500"}),
        ("YooMoney", {}),
        ("RollyPay", {}),
    ],
)
def test_only_manual_and_extra_proof_for_legacy_charge(shop, method, meta):
    tid = _ticket(shop, method=method, meta=meta)
    quote = _approve(tid, mode="manual")
    with pytest.raises(RefundError):
        refunds.preview(tid, LOGIN, "api", quote["decision_id"])
    proof = dict(reference="rf123", evidence="Выписка 24/12, строка 1")
    with pytest.raises(RefundError):
        refunds.execute(quote, LOGIN, **proof)
    assert (
        refunds.execute(quote, LOGIN, **proof, original="verified-1", original_confirmed=True) == "succeeded"
    )
    with pytest.raises(RefundError):
        refunds.execute(quote, LOGIN, **proof, original="verified-1", original_confirmed=True)
    assert refunds.details(tid)["available"] == 0
    assert shop.get_ticket(tid)["updated_at"] != "2020-01-01"
    refund_providers.issue.assert_not_called()
    refund_providers.preview.assert_not_called()


@pytest.mark.parametrize(
    "condition", ["npd", "receipt", "merchant", "disabled", "admin", "total", "fee", "refund"]
)
def test_changed_conditions_invalidate_confirmation(shop, monkeypatch, condition):
    tid = _ticket(shop)
    quote = _approve(tid)
    if condition == "npd":
        monkeypatch.setattr("shop_bot.npd_worker.npd_admin_status", lambda: {"connected": True})
    if condition == "receipt":
        shop.update_setting("receipt_email", "test@example.com")
    if condition == "merchant":
        shop.update_setting("yookassa_shop_id", "555")
    if condition == "disabled":
        monkeypatch.delenv("SUPPORT_REFUNDS_ENABLED")
    if condition == "admin":
        monkeypatch.delenv("SUPPORT_REFUND_ADMINS")
    if condition == "fee":
        refund_providers.preview.return_value["fee"] = "10 ₽"
    if condition == "total":
        refund_providers.preview.return_value["refunded"] = Decimal(1)
    if condition == "refund":
        assert shop.claim_processed_payment("refund:p1")
    with pytest.raises(RefundError):
        refunds.execute(quote, LOGIN)
    refund_providers.issue.assert_not_called()


def test_timeout_reconcile_after_deletion_without_retry(shop, monkeypatch):
    tid = _ticket(shop)
    quote = _approve(tid)
    refund_providers.issue.side_effect = TimeoutError
    assert refunds.execute(quote, LOGIN) == "unknown"
    with pytest.raises(RefundError):
        refunds.execute(quote, LOGIN)
    assert refunds.details(tid)["reserved"] == 50000
    assert shop.delete_ticket(tid)
    monkeypatch.delenv("SUPPORT_REFUNDS_ENABLED")
    with sqlite3.connect(shop.DB_FILE) as db:
        db.execute("UPDATE support_refund_operations SET retry_at=0")
    contest = Mock(side_effect=[RuntimeError("сбой конкурса"), None])
    monkeypatch.setattr("shop_bot.contest_payments.record_refund", contest)
    refunds.reconcile_pending()
    refunds.reconcile_pending()
    assert contest.call_count == 2
    assert refunds.reconcile(quote["operation_id"]) == "succeeded"
    assert shop.get_ticket(tid) is None
    refund_providers.issue.assert_called_once()
    refund_providers.reconcile.assert_called_once()


def test_concurrent_confirmation_and_duplicate_notification(shop):
    tid = _ticket(shop)
    quote = _approve(tid)
    entered, release = Event(), Event()

    def issue(**params):
        entered.set()
        assert release.wait(5)
        assert params["expected_refunded"] == Decimal(0) and params["expected_fee"] == "0 ₽"
        return {"state": "pending", "refund_id": "r1"}

    refund_providers.issue.side_effect = issue
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(refunds.execute, quote, LOGIN)
        assert entered.wait(5)
        try:
            with sqlite3.connect(shop.DB_FILE) as db:
                assert refunds.has_refund(db, "p1")
            assert not shop.claim_processed_payment("p1")
            assert not shop.claim_processed_payment("refund:p1")
            with pytest.raises(RefundError):
                refunds.execute(quote, LOGIN)
        finally:
            release.set()
        assert first.result() == "pending"
    assert refunds.reconcile_provider("yookassa", PROVIDER_ID) == "succeeded"
    assert refunds.reconcile_provider("yookassa", PROVIDER_ID) is None
    assert refunds.reconcile(quote["operation_id"]) == "succeeded"
    assert len([m for m in shop.get_ticket_messages(tid) if m["sender"] == "admin"]) == 1
    refund_providers.issue.assert_called_once()


def test_confirmed_refund_replaces_paid_in_history_but_preserves_invoice(shop, finance, app_client, monkeypatch):
    from conftest import insert_user, issue_auth_token
    from shop_bot import support_payments

    insert_user(shop.DB_FILE, 7)
    monkeypatch.setenv("SUPPORT_REFUNDS_ENABLED", "yookassa_test")
    shop.update_setting("yookassa_secret_key", "test_example")
    tid = _ticket(shop)
    quote = _approve(tid, mode="yookassa_test")
    assert refunds.execute(quote, LOGIN) == "pending"
    assert shop.get_transactions_paginated(status="paid")[1] == 1
    assert shop.get_transactions_paginated(status="refunded")[1] == 0
    assert refunds.reconcile(quote["operation_id"]) == "succeeded"
    assert shop.get_transactions_paginated(status="paid")[1] == 0
    assert shop.get_transactions_paginated(status="refunded")[1] == 1
    assert shop.get_transactions_paginated(reconcile=True)[1] == 0
    assert shop.get_paginated_transactions()[0][0]["status"] == "refunded"
    assert list(shop.iter_transaction_export(status="refunded"))[0]["status"] == "refunded"
    assert shop.check_transaction_exists("p1")
    journal = finance.get("/analytics/transactions?status=refunded").text
    assert '<option value="refunded" selected>Возвращен</option>' in journal
    assert 'title="refunded">Возвращен</span>' in journal
    assert "Тест · Возвращен" in journal
    assert ">Возвращен</span>" in finance.get("/users/7/transactions.partial").json["html"]
    assert ">Возвращен</dd>" in finance.get(f"/support/{tid}").text
    response = app_client.get("/api/user/transactions", headers={"Authorization": f"Bearer {issue_auth_token(7)}"})
    tx = response.json()["transactions"][0]
    assert (tx["status"], tx["status_label"]) == ("refunded", "Возвращен")
    with sqlite3.connect(shop.DB_FILE) as db:
        db.row_factory = sqlite3.Row
        assert support_payments.snapshot(db, 7, "p1")["status"] == "Возвращен"
        db.execute("UPDATE transactions SET user_id=8 WHERE payment_id='p1'")
    assert shop.get_transactions_paginated(user_id=8)[0][0]["status"] == "paid"
    refund_providers.issue.assert_called_once()


def test_platega_partial_refund_decline_and_remaining_balance(shop):
    tid = _ticket(
        shop, method="Platega", meta={"platega_transaction_id": PROVIDER_ID, "platega_merchant_id": "3333"}
    )
    quote = _approve(tid, "200")
    refund_providers.issue.return_value = dict(state="succeeded", refund_id="first", refunded=Decimal("200"))
    refunds.execute(quote, LOGIN)
    refund_providers.preview.return_value.update(refunded=Decimal("200"), fee="1 USDT")
    quote = _approve(tid, "100")
    refund_providers.issue.return_value = dict(state="pending", refund_id="second")
    refunds.execute(quote, LOGIN)
    case = refunds.details(tid)
    assert (case["returned"], case["reserved"], case["available"]) == (20000, 10000, 20000)
    assert shop.get_transactions_paginated(status="partially_refunded")[1] == 1
    with pytest.raises(RefundError):
        _approve(tid, "200")
    refund_providers.reconcile.return_value = dict(state="failed", refund_id="other", refunded=Decimal(200))
    assert refunds.reconcile(quote["operation_id"]) == "unknown"
    refund_providers.reconcile.return_value.update(refund_id="second")
    assert refunds.reconcile(quote["operation_id"]) == "failed"
    assert refunds.details(tid)["available"] == 30000
    assert shop.get_transactions_paginated()[0][0]["status"] == "partially_refunded"
    with pytest.raises(RefundError):
        _approve(tid, "200", ground="4.2", access="absent", service_fault="yes", impossible="yes")
    quote = _approve(tid, "300", ground="4.2", access="absent", service_fault="yes", impossible="yes")
    refund_providers.issue.return_value = dict(state="succeeded", refund_id="third", refunded=Decimal(500))
    assert refunds.execute(quote, LOGIN) == "succeeded"
    assert refunds.details(tid)["returned"] == 50000
    assert shop.get_transactions_paginated()[0][0]["status"] == "refunded"


@pytest.mark.parametrize(("amount", "status"), [("500", "CHARGEBACKED"), ("150.01", "PARTIALLY_REFUNDED")])
def test_platega_callback_checks_reservation_and_never_issues(shop, amount, status):
    tid = _ticket(
        shop, method="Platega", meta={"platega_transaction_id": PROVIDER_ID, "platega_merchant_id": "3333"}
    )
    quote = _approve(tid, amount)
    assert refunds.execute(quote, LOGIN) == "pending"
    event = dict(
        id=PROVIDER_ID,
        payload="p1",
        amount=Decimal(500),
        currency="RUB",
        merchantId="3333",
        status=status,
        refundId="r1",
        refundStatus="Succeeded",
        refundAmount=Decimal(amount),
    )
    for k, v in (
        ("id", "foreign"),
        ("currency", "USD"),
        ("merchantId", "1"),
        ("payload", "other"),
        ("amount", 42),
        ("refundAmount", 1),
        ("refundId", "r2"),
        ("status", "CONFIRMED"),
    ):
        assert refunds.platega_event(event | {k: v}) is None
    refund_providers.reconcile.assert_not_called()
    refund_providers.reconcile.return_value.update(refunded=Decimal(amount))
    assert refunds.platega_event(event) == "succeeded"
    assert refunds.platega_event(event) is None
    refund_providers.reconcile.assert_called_once()
    params = refund_providers.reconcile.call_args.kwargs
    assert params["platega_callback"] == event
    assert params["merchant"] == "3333"
    assert params["amount"] == Decimal(amount)
    refund_providers.issue.assert_called_once()


def test_admin_must_confirm_updated_decision(shop):
    tid = _ticket(shop)
    stale = _approve(tid, "100")
    newer = _approve(tid, "50")
    with pytest.raises(RefundError):
        refunds.execute(stale, LOGIN)
    with pytest.raises(RefundError):
        refunds.execute(newer | {"amount": 10000}, LOGIN)
    refund_providers.issue.assert_not_called()
    assert refunds.execute(newer, LOGIN) == "pending"
    assert refund_providers.issue.call_args.kwargs["amount"] == Decimal("50")


@pytest.mark.parametrize("amount", ["0.99", "499.01"])
def test_yookassa_partial_minimum(shop, amount):
    tid = _ticket(shop)
    with pytest.raises(RefundError, match="остаток"):
        _approve(tid, amount)
    refund_providers.preview.assert_not_called()


def test_duplicate_manual_reference_cannot_be_recorded_twice(shop):
    tid = _ticket(shop)
    quote = _approve(tid, "100", mode="manual")
    proof = dict(reference="rf-1", evidence="Подтверждение из кабинета")
    assert refunds.execute(quote, LOGIN, **proof) == "succeeded"
    quote = _approve(tid, "100", mode="manual")
    with pytest.raises(RefundError):
        refunds.execute(quote, LOGIN, **proof)
    assert refunds.details(tid)["returned"] == 10000
    refund_providers.issue.assert_not_called()


def test_franchise_is_manual_only(shop):
    tid = _ticket(
        shop, meta={"yookassa_payment_id": PROVIDER_ID, "yookassa_shop_id": "2222", "factory_bot_id": 2}
    )
    with pytest.raises(RefundError, match="франшизу"):
        _approve(tid)
    assert refunds.preview(tid, LOGIN, "manual", refunds.details(tid)["revision"])
    refund_providers.preview.assert_not_called()


def test_unknown_legacy_payment_can_only_be_reviewed(shop):
    tid = _ticket(shop, method="Telegram Stars", meta={})
    with pytest.raises(RefundError):
        _approve(tid, mode="manual")
    refunds.decide(tid, LOGIN, _decision(choice="review"))
    assert refunds.details(tid)["decision"]["choice"] == "review"


def test_sandbox_cannot_approve_live_or_manual_or_reuse_a_decision(shop, monkeypatch):
    tid = _ticket(shop)
    live = _approve(tid)
    monkeypatch.setenv("SUPPORT_REFUNDS_ENABLED", "yookassa_test")
    with pytest.raises(RefundError, match="тестовый магазин"):
        _approve(tid, mode="yookassa_test")
    shop.update_setting("yookassa_secret_key", "test_example")
    assert not refunds.details(tid)["ready"]
    with pytest.raises(RefundError):
        refunds.execute(live, LOGIN)
    test_quote = _approve(tid, mode="yookassa_test")
    for mode in ("api", "manual"):
        with pytest.raises(RefundError):
            refunds.preview(tid, LOGIN, mode, test_quote["decision_id"])
    monkeypatch.setenv("SUPPORT_REFUNDS_ENABLED", "1")
    shop.update_setting("yookassa_secret_key", "live_example")
    assert not refunds.details(tid)["ready"]
    with pytest.raises(RefundError):
        refunds.execute(test_quote, LOGIN)
    refund_providers.issue.assert_not_called()


def test_sandbox_reconciles_in_original_mode_without_affecting_contests(shop, monkeypatch):
    from shop_bot import support_queue

    monkeypatch.setenv("SUPPORT_REFUNDS_ENABLED", "yookassa_test")
    shop.update_setting("yookassa_secret_key", "test_example")
    tid = _ticket(shop)
    quote = _approve(tid, mode="yookassa_test")
    assert refunds.execute(quote, LOGIN) == "pending"
    assert refund_providers.issue.call_args.kwargs["sandbox"] is True
    monkeypatch.delenv("SUPPORT_REFUNDS_ENABLED")
    assert refunds.reconcile_provider("yookassa", PROVIDER_ID) == "succeeded"
    assert refund_providers.reconcile.call_args.kwargs["sandbox"] is True
    case = refunds.details(tid)
    assert case["operations"][0]["contest_due"] == 0
    assert case["status"] == "Тест · Возвращено полностью"
    assert support_queue.page({"category": "refund"})[0][0]["refund_status"] == case["status"]
    assert "Реальные деньги не переводились" in shop.get_ticket_messages(tid)[-1]["content"]
    refund_providers.issue.assert_called_once()


def test_panel_privileges_csrf_confirmation_and_tampering(shop, monkeypatch):
    from shop_bot.webhook_server import app, support_refund_admin

    monkeypatch.setattr(support_refund_admin, "_attempts", support_refund_admin.deque())
    tid = _ticket(shop)
    panel = app.create_webhook_app(Mock(get_status=lambda: {"is_running": False}))
    panel.config.update(TESTING=True)
    client = panel.test_client()
    url = f"/support/{tid}/refund/"
    assert client.post(url + "decision", data=_decision()).status_code == 400
    panel.config["WTF_CSRF_ENABLED"] = False
    assert client.post(url + "decision", data=_decision()).status_code in (302, 401)
    with client.session_transaction() as sess:
        sess["logged_in"] = True
    assert client.post(url + "decision", data=_decision()).status_code == 403
    with client.session_transaction() as sess:
        sess["username"] = LOGIN
    assert client.post(url + "decision", data=_decision()).status_code == 303
    revision = refunds.details(tid)["revision"]
    data = {"mode": "api", "revision": revision}
    assert client.post(url + "preview", data=data | {"payment_id": "foreign"}).status_code == 400
    page = client.post(url + "preview", data=data, follow_redirects=True)
    assert "Вернуть 500.00 RUB" in page.get_data(as_text=True)
    with client.session_transaction() as sess:
        nonce = sess["support_refund_quote"]["nonce"]
    form = {"confirm": "yes", "password": "test", "nonce": nonce}
    assert client.post(url + "execute", data=form | {"amount": "42"}).status_code == 400
    assert client.post(url + "execute", data=form | {"nonce": ""}).status_code == 403
    assert client.post(url + "execute", data=form | {"password": "wrong"}).status_code == 403
    shop.update_setting("panel_totp_enabled", "1")
    secret = support_refund_admin.pyotp.random_base32()
    shop.update_setting("panel_totp_secret", shop.encrypt_managed_bot_token(secret))
    assert client.post(url + "execute", data=form).status_code == 403
    form["totp"] = support_refund_admin.pyotp.TOTP(secret).now()
    refund_providers.issue.assert_not_called()
    assert client.post(url + "execute", data=form).status_code == 303
    assert client.post(url + "execute", data=form).status_code == 403
    refund_providers.issue.assert_called_once()
