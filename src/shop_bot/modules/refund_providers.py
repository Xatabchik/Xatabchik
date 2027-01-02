"""Server-side RUB refunds. The caller owns authorization and durable reservations.

Call issue only once per reserved operation. Even after a timeout, only reconcile
may be called: YooKassa's key expires after 24h and Platega's full cancel has none.
Never take payment bindings, prices or operation identifiers from form fields.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.client import HTTPException
from urllib.parse import urlencode

from shop_bot.data_manager.database import add_months
from shop_bot.modules.refund_providers_http import Client, require, uuid_id

_ERRORS = (
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    ArithmeticError,
    HTTPException,
    OSError,
    RecursionError,
)
_UNKNOWN = "Статус возврата не подтверждён. Нужна сверка без повторной отправки."
_UNAVAILABLE = "Не удалось подтвердить данные платежа или доступность возврата."


def _result(state, message, *, refund_id=None, refunded=None, fee=None):
    return dict(state=state, message=message, refund_id=refund_id, refunded=refunded, fee=fee)


def _number(value, places=2) -> Decimal:
    # Don't round provider data, accept bool as int, or parse money through float.
    require(type(value) in (int, Decimal))
    value = Decimal(value)
    require(value.is_finite() and 0 <= value < 10**16 and value.as_tuple().exponent >= -places)
    return value


@dataclass(frozen=True)
class _Operation:
    provider: str
    payment_id: str
    provider_id: str
    amount: Decimal
    total: Decimal
    operation_id: str
    refund_id: str | None = None
    merchant: str | None = None
    sandbox: bool = False

    def __post_init__(self):
        require(self.provider in ("yookassa", "platega"))
        require(type(self.sandbox) is bool and (not self.sandbox or self.provider == "yookassa"))
        require(re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", self.payment_id) is not None)
        uuid_id(self.provider_id)
        uuid_id(self.operation_id)
        if self.refund_id is not None:
            require(uuid_id(self.refund_id) != self.provider_id)
        require(isinstance(self.amount, Decimal) and isinstance(self.total, Decimal))
        require(0 < _number(self.amount) <= _number(self.total))

    def client(self):
        client = Client(self.provider)
        require(self.merchant is None or self.merchant == client.merchant)
        if self.provider == "yookassa":
            require(client.test_shop is self.sandbox)
        return client


# https://yookassa.ru/developers/payment-acceptance/after-the-payment/refunds
_METHOD_MONTHS = {
    "bank_card": 36,
    "yoo_money": 36,
    "sbp": 36,
    "tinkoff_bank": 36,
    "mobile_balance": 36,
    "sberbank": 13,
    "sber_bnpl": 12,
}
_METHOD_DAYS = {"sber_loan": 180, "alfa_pay": 500}


def _yoo_amount(obj):
    require(obj["currency"] == "RUB" and re.fullmatch(r"[0-9]{1,16}\.[0-9]{2}", obj["value"]))
    return _number(Decimal(obj["value"]))


def _yoo_payment(client, op):
    payment = client.request("GET", f"/v3/payments/{op.provider_id}")
    require(payment["id"] == op.provider_id and payment["metadata"]["payment_id"] == op.payment_id)
    require(payment["recipient"]["account_id"] == client.merchant)
    require(payment["status"] == "succeeded" and payment["paid"] is True and payment["test"] is op.sandbox)
    require(_yoo_amount(payment["amount"]) == op.total)
    refunded = _yoo_amount(payment["refunded_amount"]) if "refunded_amount" in payment else Decimal(0)
    require(refunded <= op.total)
    return payment, refunded


def _yoo_history(client, op):
    # Search by the operation marker, never by date or by matching amount.
    params = {"payment_id": op.provider_id, "limit": 100}
    seen = set()
    for _ in range(5):
        page = client.request("GET", "/v3/refunds?" + urlencode(params))
        require(page["type"] == "list" and isinstance(page["items"], list))
        for item in page["items"]:
            rid = uuid_id(item["id"])
            require(rid not in seen and item["payment_id"] == op.provider_id)
            seen.add(rid)
            yield item
        if "next_cursor" not in page:
            return
        cursor = page["next_cursor"]
        require(isinstance(cursor, str) and 0 < len(cursor) <= 512)
        params["cursor"] = cursor
    raise ValueError("Incomplete refund history")


def _yoo_preview(client, op):
    payment, refunded = _yoo_payment(client, op)
    if payment["refundable"] is not True or payment.get("deal") or payment.get("transfers"):
        return _result("unavailable", "ЮKassa: возврат через API недоступен.", refunded=refunded)
    method = payment["payment_method"]["type"]
    created = datetime.fromisoformat(payment["created_at"].replace("Z", "+00:00"))
    require(created.utcoffset() is not None)
    created = created.astimezone(timezone.utc)
    if method in _METHOD_DAYS:
        deadline = created + timedelta(days=_METHOD_DAYS[method])
    elif method in _METHOD_MONTHS:
        deadline = add_months(created, _METHOD_MONTHS[method])
    else:
        return _result("unavailable", "ЮKassa: способ оплаты требует ручной проверки.", refunded=refunded)
    if not created <= datetime.now(timezone.utc) <= deadline:
        return _result("unavailable", "ЮKassa: проверьте срок возврата.", refunded=refunded)

    remainder = op.total - refunded - op.amount
    if remainder < 0 or (op.amount < op.total and (op.amount < 1 or 0 < remainder < 1)):
        return _result("unavailable", "ЮKassa: недопустимая сумма или остаток.", refunded=refunded)
    # Never invent customer or receipt data. YooKassa can reuse the original
    # receipt on full refunds; partial fiscal refunds require the item breakdown.
    if "receipt_registration" in payment and (
        op.amount != op.total or payment["receipt_registration"] != "succeeded"
    ):
        return _result("unavailable", "ЮKassa: требуется проверка чека возврата.", refunded=refunded)

    succeeded = Decimal(0)
    for item in _yoo_history(client, op):
        status = item["status"]
        require(status in ("succeeded", "pending", "canceled"))
        value = _yoo_amount(item["amount"])
        require(0 < value <= op.total)
        if status == "pending" or item.get("metadata", {}).get("operation_id") == op.operation_id:
            return _result("unavailable", "ЮKassa: сначала сверьте предыдущий возврат.", refunded=refunded)
        if status == "succeeded":
            succeeded += value
    require(succeeded == refunded)
    return _result("ready", "ЮKassa: возврат доступен.", refunded=refunded, fee="0 ₽")


def _yoo_status(op, item, refunded):
    rid = uuid_id(item["id"])
    require(rid != op.provider_id)
    require(item["payment_id"] == op.provider_id and _yoo_amount(item["amount"]) == op.amount)
    require(op.refund_id is None or rid == op.refund_id)
    marker = item.get("metadata", {}).get("operation_id")
    require(marker == op.operation_id or (op.refund_id == rid and marker is None))
    status = item["status"]
    if status == "succeeded":
        require(refunded is None or refunded >= op.amount)
        message = "ЮKassa подтвердила возврат."
        if item.get("receipt_registration") in ("pending", "canceled"):
            message += " Проверьте регистрацию чека."
        return _result("succeeded", message, refund_id=rid, refunded=refunded)
    if status == "canceled":
        return _result("failed", "ЮKassa отменила возврат.", refund_id=rid, refunded=refunded)
    require(status == "pending")
    return _result("pending", "ЮKassa обрабатывает возврат.", refund_id=rid, refunded=refunded)


def _yoo_issue(client, op):
    payload = {
        "payment_id": op.provider_id,
        "amount": {"value": f"{op.amount:.2f}", "currency": "RUB"},
        "metadata": {"operation_id": op.operation_id},
    }
    item = client.request(
        "POST", "/v3/refunds", body=json.dumps(payload).encode(), **{"Idempotence-Key": op.operation_id}
    )
    # A POST response only describes this operation, not the new payment total.
    return _yoo_status(op, item, None)


def _yoo_reconcile(client, op):
    _, refunded = _yoo_payment(client, op)
    if op.refund_id:
        item = client.request("GET", f"/v3/refunds/{op.refund_id}")
    else:
        matches = [
            r
            for r in _yoo_history(client, op)
            if r.get("metadata", {}).get("operation_id") == op.operation_id
        ]
        if len(matches) != 1:
            return _result("unknown", _UNKNOWN, refunded=refunded)
        item = matches[0]
    return _yoo_status(op, item, refunded)


# https://docs.platega.com/ — GET /transaction spells merchantId as "mechantId".
def _platega_payment(client, op):
    tx = client.request("GET", f"/transaction/{op.provider_id}")
    require(tx["id"] == op.provider_id and tx["payload"] == op.payment_id)
    merchants = [tx[key] for key in ("mechantId", "merchantId") if key in tx]
    require(merchants and all(mid == client.merchant for mid in merchants))
    details = tx["paymentDetails"]
    require(details["currency"] == "RUB" and _number(details["amount"]) == op.total)
    if "currency" in tx or "amount" in tx:
        require(tx["currency"] == "RUB" and _number(tx["amount"]) == op.total)
    return tx


def _platega_totals(op, tx):
    status = tx["status"]
    if "refundedAmount" not in tx and "refundableAmount" not in tx:
        if status == "CONFIRMED":
            return Decimal(0)
        if status == "CHARGEBACKED":
            return op.total
        return None
    refunded = _number(tx["refundedAmount"])
    require(refunded + _number(tx["refundableAmount"]) == op.total)
    require(
        (status == "CONFIRMED" and refunded == 0)
        or (
            status == "PARTIALLY_REFUNDED"
            and refunded < op.total
            and (refunded > 0 or tx.get("refundStatus") == "Declined")
        )
        or (status == "CHARGEBACKED" and refunded == op.total)
    )
    return refunded


def _platega_fee(quote):
    total = _number(quote["totalDeductUsdt"], 8)
    require(total > 0)
    native = quote.get("penaltyNativeAmount")
    usdt = quote.get("penaltyUsdt")
    currency = quote.get("penaltyNativeCurrency")
    if native is None and usdt is None and currency is None:
        fee = "0 ₽"
    else:
        require(currency == "RUB" and _number(usdt, 8) <= total)
        fee = f"{_number(native):.2f} ₽ ({usdt:f} USDT)"
    return f"Комиссия: {fee}; списание: {total:f} USDT"


def _platega_preview(client, op):
    tx = _platega_payment(client, op)
    require(tx["status"] in ("CONFIRMED", "PARTIALLY_REFUNDED"))
    refunded = _platega_totals(op, tx)
    require(refunded is not None and refunded + op.amount <= op.total)
    if any(key in tx for key in ("refundId", "refundAmount", "refundStatus")):
        require(uuid_id(tx["refundId"]) != op.provider_id)
        prior = _number(tx["refundAmount"])
        require(0 < prior <= op.total and tx["refundStatus"] in ("Succeeded", "Declined"))
        require(tx["refundStatus"] != "Succeeded" or refunded >= prior)
    partial = op.amount != op.total
    path = f"/transaction/{op.provider_id}/cancel-supported"
    quote = client.request("GET", path + (f"?amount={op.amount:.2f}" if partial else ""))
    if (
        quote["supported"] is not True
        or quote.get("blockReason") is not None
        or (partial and quote["partialSupported"] is not True)
    ):
        return _result("unavailable", "Platega: возврат недоступен.", refunded=refunded)
    return _result("ready", "Platega: возврат доступен.", refunded=refunded, fee=_platega_fee(quote))


def _platega_issue(client, op):
    path = f"/transaction/{op.provider_id}/cancel"
    if op.amount == op.total:
        response = client.request("POST", path)
    else:
        # Platega expects a JSON number (not a string or a converted float).
        body = ('{"amount":' + f"{op.amount:.2f}" + "}").encode()
        response = client.request(
            "POST", path + "-partial", body=body, **{"Idempotency-Key": op.operation_id}
        )
    require(response["transactionId"] == op.provider_id)
    rid = uuid_id(response["refundOperationId"])
    require(rid != op.provider_id)
    require(type(response["accepted"]) is bool and type(response["manualControlRequired"]) is bool)
    message = (
        "Platega: возврат на ручной проверке."
        if response["manualControlRequired"]
        else "Platega: ожидается результат возврата."
    )
    # accepted=false can mean that the same operation is already in progress.
    return _result("pending", message, refund_id=rid)


def _platega_reconcile(client, op, callback):
    tx = _platega_payment(client, op)
    refunded = _platega_totals(op, tx)
    if callback is not None:
        # A verified callback can supply the refund-specific fields that are
        # absent in the documented GET schema. Never override conflicting facts.
        require(callback["id"] == op.provider_id and callback["payload"] == op.payment_id)
        require(callback["currency"] == "RUB" and _number(callback["amount"]) == op.total)
        first_declined = (
            tx["status"] == "CONFIRMED"
            and callback["status"] == "PARTIALLY_REFUNDED"
            and callback["refundStatus"] == "Declined"
        )
        require(callback["status"] == tx["status"] or first_declined)
        for key in ("refundId", "refundStatus", "refundAmount"):
            require(key not in tx or tx[key] == callback[key])
        callback_total = _platega_totals(op, callback)
        require(callback_total is not None and (refunded is None or refunded == callback_total))
        tx, refunded = callback, callback_total
    rid = op.refund_id
    if any(key in tx for key in ("refundId", "refundAmount", "refundStatus")):
        if rid is None and tx["status"] == "CHARGEBACKED" and op.amount == op.total:
            rid = uuid_id(tx["refundId"])
        require(rid is not None and tx["refundId"] == rid and rid != op.provider_id)
        require(_number(tx["refundAmount"]) == op.amount)
        if tx["refundStatus"] == "Declined":
            require(tx["status"] in ("CONFIRMED", "PARTIALLY_REFUNDED") and refunded is not None)
            return _result("failed", "Platega отклонила возврат.", refund_id=rid, refunded=refunded)
        require(tx["refundStatus"] == "Succeeded" and refunded is not None and refunded >= op.amount)
    elif not (op.total == op.amount == refunded and tx["status"] == "CHARGEBACKED"):
        return _result("unknown", _UNKNOWN, refund_id=rid, refunded=refunded)
    return _result("succeeded", "Platega подтвердила возврат.", refund_id=rid, refunded=refunded)


def _preflight(client, op):
    require(op.refund_id is None)
    return _yoo_preview(client, op) if op.provider == "yookassa" else _platega_preview(client, op)


def preview(**params):
    """Read-only check; ready is not a reservation."""
    try:
        op = _Operation(**params)
        return _preflight(op.client(), op)
    except _ERRORS:
        return _result("unavailable", _UNAVAILABLE)


def issue(*, expected_refunded=None, expected_fee=None, **params):
    """Recheck on the same credentials immediately before the single POST."""
    try:
        op = _Operation(**params)
        client = op.client()
        check = _preflight(client, op)
        if check["state"] != "ready":
            return check
        if expected_refunded is not None:
            require(_number(expected_refunded) == check["refunded"])
        if expected_fee is not None:
            require(expected_fee == check["fee"])
    except _ERRORS:
        return _result("unavailable", _UNAVAILABLE)
    try:
        return _yoo_issue(client, op) if op.provider == "yookassa" else _platega_issue(client, op)
    except _ERRORS:
        return _result("unknown", _UNKNOWN)


def reconcile(*, platega_callback=None, **params):
    """Read only. An ambiguous response cannot release a reservation.

    Only pass a Platega event after checking both authentication headers for
    the original merchant. Decode the original JSON with parse_float=Decimal.
    """
    try:
        op = _Operation(**params)
        client = op.client()
        if op.provider == "yookassa":
            return _yoo_reconcile(client, op)
        return _platega_reconcile(client, op, platega_callback)
    except _ERRORS:
        return _result("unknown", _UNKNOWN)
