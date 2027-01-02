"""Exercise the actual refund wire format without credentials or a network."""

import base64
import io
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import Mock

import bcrypt
import pytest

from shop_bot.modules import refund_providers as refunds
from shop_bot.modules import refund_providers_http as transport

TX = "21740069-000f-50be-b000-0486ffbf45b0"
OP = "9f1c2b7e-4d3a-4b5c-8e7f-1a2b3c4d5e6f"
RID = "b7cd73dd-bab2-4e20-b463-824d3f8bbff4"
MID = "29ef6fa6-0d2b-466c-9604-0363a30436cc"
ORDER = "order-123"
SECRET = "not-a-real-key"
YOO = dict(
    provider="yookassa",
    payment_id=ORDER,
    provider_id=TX,
    amount=D("30.01"),
    total=D("100.00"),
    operation_id=OP,
)
PLATEGA = dict(YOO, provider="platega")
EMPTY = {"type": "list", "items": []}
QUOTE = {
    "supported": True,
    "partialSupported": True,
    "blockReason": None,
    "totalDeductUsdt": 1.08889999,
    "penaltyNativeAmount": 20,
    "penaltyUsdt": 0.21,
    "penaltyNativeCurrency": "RUB",
}
ACCEPTED = {
    "transactionId": TX,
    "refundOperationId": RID,
    "accepted": True,
    "manualControlRequired": False,
    "message": SECRET,
}


@pytest.fixture(autouse=True)
def api(monkeypatch):
    settings = dict(
        yookassa_shop_id="12345",
        yookassa_secret_key=SECRET,
        platega_base_url="https://api.payplatform.cc/",
        platega_merchant_id=MID,
        platega_secret=SECRET,
    )
    calls, responses = [], []

    class Connection:
        def __init__(self, host, *, timeout):
            assert timeout > 0
            self.host = host

        def set_debuglevel(self, level):
            assert level == 0

        def request(self, method, path, *, body, headers):
            calls.append(
                SimpleNamespace(host=self.host, method=method, path=path, body=body, headers=headers)
            )

        def getresponse(self):
            assert responses, "unexpected network call or retry"
            reply = responses.pop(0)
            if isinstance(reply, Exception):
                raise reply
            status, value = reply if isinstance(reply, tuple) else (200, reply)
            response = io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
            response.status = status
            response.headers = {"Location": "https://example.invalid/"}
            return response

        def close(self):
            pass

    monkeypatch.setattr(transport, "HTTPSConnection", Connection)
    monkeypatch.setattr(transport, "get_setting", settings.get)
    return SimpleNamespace(settings=settings, calls=calls, replies=responses)


def rub(value):
    return {"value": value, "currency": "RUB"}


def payment(**patch):
    return dict(
        {
            "id": TX,
            "metadata": {"payment_id": ORDER},
            "amount": rub("100.00"),
            "recipient": {"account_id": "12345"},
            "status": "succeeded",
            "paid": True,
            "test": False,
            "refundable": True,
            "payment_method": {"type": "sbp"},
            "created_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
        },
        **patch,
    )


def refund(**patch):
    return dict(
        {
            "id": RID,
            "payment_id": TX,
            "amount": rub("30.01"),
            "metadata": {"operation_id": OP},
            "status": "succeeded",
        },
        **patch,
    )


def transaction(**patch):
    return dict(
        {
            "id": TX,
            "payload": ORDER,
            "mechantId": MID,
            "status": "CONFIRMED",
            "paymentDetails": {"currency": "RUB", "amount": 100},
        },
        **patch,
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"provider": "stars"},
        {"provider_id": "../another"},
        {"operation_id": OP + "\r\nX: x"},
        {"payment_id": ""},
        {"refund_id": "bad"},
        {"refund_id": RID},
        {"total": D("NaN")},
        {"amount": D("0")},
        {"amount": D("1.009")},
        {"amount": D("Infinity")},
        {"amount": D("100.01")},
        {"amount": 30.01},
        {"amount": True},
    ],
)
def test_invalid_input_never_posts(api, patch):
    assert refunds.issue(**dict(YOO, **patch))["state"] == "unavailable"
    assert not api.calls


@pytest.mark.parametrize(
    "url",
    [
        None,
        "https://app.platega.io",
        "https://api.payplatform.cc.evil.example",
        "https://api.payplatform.cc@example.org",
        "http://api.payplatform.cc",
        "https://api.payplatform.cc:443/path",
        "https://api.payplatform.cc?foo=bar",
    ],
)
def test_platega_must_explicitly_use_a_documented_host(api, url):
    api.settings["platega_base_url"] = url
    assert refunds.preview(**PLATEGA)["state"] == "unavailable"
    assert not api.calls


@pytest.mark.parametrize(
    "reply",
    [
        (307, {}),
        (401, {"message": SECRET}),
        (500, {}),
        TimeoutError(SECRET),
        b"null",
        b'{"id":1,"id":2}',
        b'{"amount":NaN}',
        b"x" * 530000,
    ],
)
def test_ambiguous_post_never_retries_redirects_or_exposes_errors(api, caplog, reply):
    api.replies.extend([payment(), EMPTY, reply])
    result = refunds.issue(**YOO)
    assert result["state"] == "unknown" and not result["refund_id"]
    assert [call.method for call in api.calls] == ["GET", "GET", "POST"]
    assert SECRET not in repr(result) + caplog.text


@pytest.mark.parametrize(
    "patch",
    [
        {"id": RID},
        {"metadata": {"payment_id": "other"}},
        {"recipient": {"account_id": "54321"}},
        {"amount": rub("100.01")},
        {"amount": rub("100.001")},
        {"amount": dict(rub("100.00"), currency="USD")},
        {"status": "pending"},
        {"test": True},
        {"paid": False},
        {"refundable": False},
        {"refunded_amount": rub("70.00")},
        {"receipt_registration": "succeeded"},
        {"payment_method": {"type": "cash"}},
        {"created_at": "2025-01-01T00:00:00"},
    ],
)
def test_yoo_rechecks_payment_before_post(api, patch):
    api.replies.append(payment(**patch))
    assert refunds.issue(**YOO)["state"] == "unavailable"
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    "method,days",
    [("sber_loan", 181), ("alfa_pay", 501), ("sber_bnpl", 367), ("sberbank", 400), ("bank_card", 1097)],
)
def test_yoo_expiry_depends_on_method(api, method, days):
    created = datetime.now(timezone.utc) - timedelta(days=days)
    api.replies.append(payment(payment_method={"type": method}, created_at=created.isoformat()))
    assert refunds.preview(**YOO)["state"] == "unavailable"


@pytest.mark.parametrize("amount", ["0.99", "99.01"])
def test_yoo_minimum_and_remaining_balance(api, amount):
    api.replies.append(payment())
    assert refunds.preview(**dict(YOO, amount=D(amount)))["state"] == "unavailable"


@pytest.mark.parametrize("status", ["pending", "succeeded", "canceled"])
def test_existing_yoo_operation_blocks_even_an_expired_idempotency_key(api, status):
    api.replies.extend([payment(), dict(EMPTY, items=[refund(status=status)])])
    assert refunds.issue(**YOO)["state"] == "unavailable"
    assert all(c.method == "GET" for c in api.calls)


def test_yoo_external_pending_on_later_page_blocks_post(api):
    api.replies.extend(
        [
            payment(),
            dict(EMPTY, next_cursor="next&x=1"),
            dict(EMPTY, items=[refund(metadata={}, status="pending")]),
        ]
    )
    assert refunds.issue(**YOO)["state"] == "unavailable"
    assert api.calls[-1].path == f"/v3/refunds?payment_id={TX}&limit=100&cursor=next%26x%3D1"


@pytest.mark.parametrize(
    "status,expected",
    [
        ("pending", "pending"),
        ("succeeded", "succeeded"),
        ("canceled", "failed"),
        ("other", "unknown"),
    ],
)
def test_yoo_issue_wire_and_result(api, status, expected):
    api.replies.extend([payment(), EMPTY, refund(status=status, receipt_registration="canceled")])
    result = refunds.issue(**YOO)
    assert result["state"] == expected
    if expected != "unknown":
        assert result["refund_id"] == RID
    assert all(call.host == "api.yookassa.ru" for call in api.calls)
    post = api.calls[-1]
    assert (post.method, post.path) == ("POST", "/v3/refunds")
    assert post.headers["Idempotence-Key"] == OP
    assert post.headers["Authorization"] == "Basic " + base64.b64encode(f"12345:{SECRET}".encode()).decode()
    assert json.loads(post.body) == {
        "payment_id": TX,
        "amount": rub("30.01"),
        "metadata": {"operation_id": OP},
    }


def test_sandbox_requires_both_test_key_and_test_payment_before_post(api):
    assert refunds.issue(**YOO, sandbox=True)["state"] == "unavailable"
    assert refunds.issue(**PLATEGA, sandbox=True)["state"] == "unavailable"
    api.settings["yookassa_secret_key"] = "test_" + SECRET
    assert refunds.issue(**YOO)["state"] == "unavailable"
    assert not api.calls
    api.replies.extend([payment(), payment(test=1), payment(test=True), EMPTY, refund()])
    for _ in range(2):
        assert refunds.issue(**YOO, sandbox=True)["state"] == "unavailable"
    assert all(call.method == "GET" for call in api.calls)
    assert refunds.issue(**YOO, sandbox=True)["state"] == "succeeded"
    assert [(c.method, c.path) for c in api.calls if c.method == "POST"] == [("POST", "/v3/refunds")]
    assert api.calls[-1].headers["Idempotence-Key"] == OP


def test_panel_test_shop_from_review_to_provider_confirmation(api, temp_db, monkeypatch):
    from shop_bot import support_refunds
    from shop_bot.webhook_server import app

    monkeypatch.delenv("SUPPORT_REFUND_ADMINS", raising=False)
    monkeypatch.delenv("SUPPORT_REFUNDS_ENABLED", raising=False)
    monkeypatch.setattr("shop_bot.npd_worker.npd_admin_status", lambda: {"connected": False})
    api.settings["yookassa_secret_key"] = "test_example"
    for key in ("yookassa_shop_id", "yookassa_secret_key"):
        temp_db.update_setting(key, api.settings[key])
    temp_db.update_setting("panel_login", "finance")
    temp_db.update_setting("panel_password", bcrypt.hashpw(b"demo", bcrypt.gensalt(4)).decode())
    temp_db.update_setting("receipt_email", "")
    meta = json.dumps(dict(action="extend", payment_method="YooKassa", yookassa_payment_id=TX, yookassa_shop_id="12345"))
    with sqlite3.connect(temp_db.DB_FILE) as db:
        db.execute("""INSERT INTO transactions(payment_id,user_id,status,amount_rub,payment_method,metadata)
                      VALUES (?,7,'paid',100,'YooKassa',?)""", (ORDER, meta))
        db.execute("""INSERT INTO pending_transactions(payment_id,user_id,status,amount_rub,metadata)
                      VALUES (?,7,'paid',100,?)""", (ORDER, meta))
        db.execute("""INSERT INTO support_periods(payment_id,user_id,starts_at,auto)
                      VALUES (?,7,CURRENT_TIMESTAMP,0)""", (ORDER,))
        tid = db.execute("""INSERT INTO support_tickets(category,user_id,payment_id,refund_requested_at)
                            VALUES ('renewal',7,?,CURRENT_TIMESTAMP)""", (ORDER,)).lastrowid
        db.execute("""INSERT INTO support_messages(ticket_id,sender,content,media,attachment_kind)
                      VALUES (?,'user','Чек','test.jpg','receipt')""", (tid,))
    panel = app.create_webhook_app(Mock(get_status=lambda: {"is_running": False}))
    panel.config.update(TESTING=True, WTF_CSRF_ENABLED=True)
    client = panel.test_client()
    with client.session_transaction() as session:
        session.update(logged_in=True, username="finance")
    card = f"/support/{tid}"
    url = card + "/refund/"
    page = client.get(card).text
    assert 'href="#refund"' in page and "SUPPORT_REFUND_ADMINS" in page
    assert "SUPPORT_REFUNDS_ENABLED=yookassa_test" in page and 'value="approve"' not in page
    csrf = re.search('name="csrf_token" value="([^"]+)"', page).group(1)
    form = dict(csrf_token=csrf, revision="0", choice="review", ground="4.2", reason="На проверке")
    assert client.post(url + "decision", data=form).status_code == 303
    monkeypatch.setenv("SUPPORT_REFUNDS_ENABLED", "yookassa_test")
    form.update(choice="approve", ground="4.3", access="provided", amount="30.01", proof="yes",
                legal_checked="yes", period_checked="yes", revision=str(support_refunds.details(tid)["revision"]))
    assert client.post(url + "decision", data=form).status_code == 403
    monkeypatch.setenv("SUPPORT_REFUND_ADMINS", "finance")
    page = client.post(url + "decision", data=form, follow_redirects=True).text
    assert "Возврат одобрен" in page and 'value="yookassa_test"' in page
    assert 'value="manual"' not in page and 'value="api"' not in page
    assert not api.calls
    api.replies.extend([payment(test=True), EMPTY])
    args = dict(csrf_token=csrf, revision=support_refunds.details(tid)["revision"], mode="yookassa_test")
    page = client.post(url + "preview", data=args, follow_redirects=True).text
    assert "Шаг 2 из 2" in page and "Тестовый возврат 30.01 RUB" in page
    assert all(c.method == "GET" for c in api.calls)
    with client.session_transaction() as session:
        operation_id = session["support_refund_quote"]["quote"]["operation_id"]
    nonce = re.search('name="nonce" value="([^"]+)"', page).group(1)
    confirm = dict(csrf_token=csrf, password="demo", confirm="yes", nonce=nonce)
    api.replies.extend([payment(test=True), EMPTY, payment(test=True), EMPTY, refund(metadata={"operation_id": operation_id})])
    page = client.post(url + "execute", data=confirm, follow_redirects=True).text
    assert "Тест · Возвращено частично" in page and "Реальные деньги не переводились" in page
    assert client.post(url + "execute", data=confirm).status_code == 403
    post, = [call for call in api.calls if call.method == "POST"]
    assert post.path == "/v3/refunds" and post.headers["Idempotence-Key"] == operation_id
    assert json.loads(post.body)["payment_id"] == TX


def test_yoo_full_refund_can_reuse_registered_receipt(api):
    api.replies.extend([payment(receipt_registration="succeeded"), EMPTY])
    assert refunds.preview(**dict(YOO, amount=YOO["total"]))["state"] == "ready"


@pytest.mark.parametrize("returned,state", [("30.01", "ready"), ("30.02", "unavailable")])
def test_yoo_history_and_aggregate_must_agree(api, returned, state):
    api.replies.extend([payment(refunded_amount=rub(returned)), dict(EMPTY, items=[refund(metadata={})])])
    assert refunds.preview(**YOO)["state"] == state


def test_yoo_recover_lost_response_by_operation_not_amount(api):
    api.replies.extend(
        [
            payment(refunded_amount=rub("60.02"), refundable=False),
            dict(EMPTY, items=[refund(id=MID, metadata={}), refund()]),
        ]
    )
    result = refunds.reconcile(**YOO)
    assert (result["state"], result["refund_id"], result["refunded"]) == ("succeeded", RID, D("60.02"))
    assert all(call.method == "GET" for call in api.calls)


@pytest.mark.parametrize("items", [[refund(metadata={})], [refund(), refund(id=MID)]])
def test_yoo_never_guess_lost_operation(api, items):
    api.replies.extend([payment(refunded_amount=rub("60.02")), dict(EMPTY, items=items)])
    assert refunds.reconcile(**YOO)["state"] == "unknown"


@pytest.mark.parametrize(
    "patch",
    [
        {"id": MID},
        {"payment_id": RID},
        {"metadata": {"operation_id": MID}},
        {"amount": rub("30.00")},
        {"amount": dict(rub("30.01"), currency="USD")},
    ],
)
def test_yoo_mismatched_refund_evidence(api, patch):
    api.replies.extend([payment(refunded_amount=rub("30.01")), refund(**patch)])
    assert refunds.reconcile(**YOO, refund_id=RID)["state"] == "unknown"
    assert api.calls[-1].path == f"/v3/refunds/{RID}"


@pytest.mark.parametrize(
    "patch",
    [
        {"id": RID},
        {"payload": "other"},
        {"mechantId": TX},
        {"merchantId": TX},
        {"paymentDetails": {"amount": 100, "currency": "USD"}},
        {"paymentDetails": {"amount": 100.001, "currency": "RUB"}},
        {"currency": "USD", "amount": 100},
        {"refundStatus": "Succeeded", "refundId": RID, "refundAmount": 1},
        {"refundStatus": "Pending", "refundId": RID, "refundAmount": 1},
        {"status": "DISPUTED"},
        {"status": "PARTIALLY_REFUNDED"},
        {"status": "PARTIALLY_REFUNDED", "refundedAmount": 20, "refundableAmount": 70},
        {"status": "PARTIALLY_REFUNDED", "refundedAmount": 70, "refundableAmount": 30},
    ],
)
def test_platega_rechecks_binding_and_exact_balance(api, patch):
    api.replies.append(transaction(**patch))
    assert refunds.issue(**PLATEGA)["state"] == "unavailable"
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"supported": False},
        {"supported": "true"},
        {"partialSupported": False},
        {"blockReason": SECRET},
        {"penaltyNativeCurrency": "EUR"},
        {"totalDeductUsdt": 0},
    ],
)
def test_platega_quote_must_allow_operation(api, patch):
    api.replies.extend([transaction(), dict(QUOTE, **patch)])
    result = refunds.issue(**PLATEGA)
    assert result["state"] == "unavailable" and SECRET not in repr(result)
    assert len(api.calls) == 2


def test_platega_quote_and_last_partial_use_exact_numbers(api):
    tx = transaction(status="PARTIALLY_REFUNDED", refundedAmount=69.99, refundableAmount=30.01)
    api.replies.extend([tx, QUOTE, tx, QUOTE, ACCEPTED])
    preview = refunds.preview(**PLATEGA)
    assert preview["state"] == "ready" and preview["refunded"] == D("69.99")
    assert "20.00 ₽" in preview["fee"] and "1.08889999 USDT" in preview["fee"]
    result = refunds.issue(**PLATEGA)
    assert result["state"] == "pending" and result["refund_id"] == RID
    assert SECRET not in repr(result)
    assert all(c.host == "api.payplatform.cc" for c in api.calls)
    assert api.calls[-2].path == f"/transaction/{TX}/cancel-supported?amount=30.01"
    post = api.calls[-1]
    assert (post.method, post.path) == ("POST", f"/transaction/{TX}/cancel-partial")
    assert post.body == b'{"amount":30.01}' and post.headers["Idempotency-Key"] == OP
    assert post.headers["X-MerchantId"] == MID and post.headers["X-Secret"] == SECRET


@pytest.mark.parametrize(
    "patch,state",
    [
        ({"accepted": False}, "pending"),
        ({"manualControlRequired": True}, "pending"),
        ({"transactionId": MID}, "unknown"),
        ({"refundOperationId": None}, "unknown"),
        ({"refundOperationId": TX}, "unknown"),
    ],
)
def test_platega_full_cancel_never_implies_success(api, patch, state):
    api.settings["platega_base_url"] = "https://api.eu.payplatform.cc"
    api.replies.extend([transaction(), dict(QUOTE, partialSupported=False), dict(ACCEPTED, **patch)])
    result = refunds.issue(**dict(PLATEGA, amount=D("100")))
    assert result["state"] == state
    assert api.calls[1].path == f"/transaction/{TX}/cancel-supported"
    assert api.calls[2].path == f"/transaction/{TX}/cancel" and api.calls[2].body is None
    assert all(call.host == "api.eu.payplatform.cc" for call in api.calls)


@pytest.mark.parametrize(
    "patch,state",
    [
        ({"refundStatus": "Declined"}, "failed"),
        ({"refundStatus": "Succeeded"}, "succeeded"),
        ({"refundStatus": None}, "unknown"),
        ({"refundId": MID}, "unknown"),
        ({"refundAmount": 30}, "unknown"),
    ],
)
def test_platega_exact_operation_over_transaction_status(api, patch, state):
    tx = transaction(
        status="PARTIALLY_REFUNDED",
        refundedAmount=60,
        refundableAmount=40,
        refundId=RID,
        refundAmount=30.01,
        refundStatus="Succeeded",
    )
    api.replies.append(dict(tx, **patch))
    result = refunds.reconcile(**PLATEGA, refund_id=RID)
    assert result["state"] == state
    if state != "unknown":
        assert result["refunded"] == D("60")


def test_platega_only_full_chargeback_is_unambiguous_without_operation_details(api):
    tx = transaction(status="CHARGEBACKED")
    api.replies.extend([tx, tx])
    assert refunds.reconcile(**PLATEGA, refund_id=RID)["state"] == "unknown"
    assert refunds.reconcile(**dict(PLATEGA, amount=D(100)))["state"] == "succeeded"
    assert all(call.method == "GET" for call in api.calls)


def test_binding_to_reserved_merchant_before_network(api):
    assert refunds.issue(**PLATEGA, merchant=TX)["state"] == "unavailable"
    assert refunds.reconcile(**YOO, merchant="other")["state"] == "unknown"
    assert not api.calls


@pytest.mark.parametrize("params", [{"expected_fee": "0 ₽"}, {"expected_refunded": D("30.00")}])
def test_reject_changed_quote_immediately_before_post(api, params):
    api.replies.extend([transaction(), QUOTE])
    assert refunds.issue(**PLATEGA, merchant=MID, **params)["state"] == "unavailable"
    assert all(call.method == "GET" for call in api.calls)


@pytest.mark.parametrize(
    "patch,state",
    [
        ({}, "succeeded"),
        ({"refundStatus": "Declined"}, "failed"),
        ({"refundId": MID}, "unknown"),
        ({"id": MID}, "unknown"),
        ({"payload": "other"}, "unknown"),
        ({"currency": "EUR"}, "unknown"),
        ({"amount": 99}, "unknown"),
        ({"refundAmount": 30.01}, "unknown"),
        ({"refundedAmount": 90}, "unknown"),
        ({"status": "CHARGEBACKED"}, "unknown"),
    ],
)
def test_verified_callback_supplies_missing_fields_only_after_get(api, patch, state):
    event = {
        "status": "PARTIALLY_REFUNDED",
        "id": TX,
        "payload": ORDER,
        "amount": 100,
        "currency": "RUB",
        "refundId": RID,
        "refundStatus": "Succeeded",
        "refundAmount": D("30.01"),
        "refundedAmount": 50,
        "refundableAmount": 50,
    }
    api.replies.append(transaction(status="PARTIALLY_REFUNDED"))
    result = refunds.reconcile(**PLATEGA, refund_id=RID, merchant=MID, platega_callback=dict(event, **patch))
    assert result["state"] == state
    assert [c.method for c in api.calls] == ["GET"]


def test_callback_cannot_override_conflicting_get(api):
    event = {
        "status": "PARTIALLY_REFUNDED",
        "id": TX,
        "payload": ORDER,
        "amount": 100,
        "currency": "RUB",
        "refundId": RID,
        "refundStatus": "Succeeded",
        "refundAmount": D("30.01"),
        "refundedAmount": 50,
        "refundableAmount": 50,
    }
    api.replies.append(transaction(status="PARTIALLY_REFUNDED", refundedAmount=60, refundableAmount=40))
    assert refunds.reconcile(**PLATEGA, refund_id=RID, platega_callback=event)["state"] == "unknown"


def test_declined_first_partial_can_leave_payment_confirmed(api):
    event = {
        "status": "PARTIALLY_REFUNDED",
        "id": TX,
        "payload": ORDER,
        "amount": 100,
        "currency": "RUB",
        "refundId": RID,
        "refundStatus": "Declined",
        "refundAmount": D("30.01"),
        "refundedAmount": 0,
        "refundableAmount": 100,
    }
    api.replies.append(transaction())
    result = refunds.reconcile(**PLATEGA, refund_id=RID, platega_callback=event)
    assert result["state"] == "failed" and result["refunded"] == 0
