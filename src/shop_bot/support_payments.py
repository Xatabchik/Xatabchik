"""Owner-scoped payment choices for support. Never expose provider metadata to clients."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from shop_bot.data_manager import database
from shop_bot.data_manager.db.payments import REFUND_STATUS_SQL

_MSK = timezone(timedelta(hours=3))
_PAID = database._PAID_TX_STATUSES
_INTERNAL = {"balance", "referralbalance", "referral_balance"}
_LABELS = {
    "balance": "Баланс",
    "referralbalance": "Реферальный баланс",
    "referral_balance": "Реферальный баланс",
    "ton": "TON Connect",
}

# A pending invoice can already be paid while fulfilment has not yet written
# the final ledger row. Auto renewals have their own debit ledger.
_PAYMENTS = """
    SELECT t.payment_id, t.payment_method, t.amount_rub, t.status, t.metadata,
           p.metadata AS invoice, p.status AS invoice_status, p.updated_at AS invoice_time,
           t.created_date AS created, NULL AS auto_key, t.transaction_id AS ledger_id
      FROM transactions t
      LEFT JOIN pending_transactions p ON p.payment_id=t.payment_id AND p.user_id=t.user_id
     WHERE t.user_id=:uid AND t.amount_rub>0
    UNION ALL
    SELECT p.payment_id, NULL, p.amount_rub, p.status, NULL, p.metadata,
           p.status, p.updated_at, p.created_at, NULL, NULL
      FROM pending_transactions p
     WHERE p.user_id=:uid AND p.amount_rub>0
       AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.payment_id=p.payment_id)
    UNION ALL
    SELECT a.charge_id, 'Balance', a.price, a.state, NULL, NULL, NULL, NULL,
           datetime(a.created_at,'unixepoch'), a.key_id, NULL
      FROM auto_renew_charges a
     WHERE a.user_id=:uid AND a.price>0
       AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.payment_id=a.charge_id)
"""


def _date(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError):
        return None


def display_status(status: str) -> str:
    if status in _PAID:
        return "Оплачен"
    return {
        "refunded": "Возвращен", "partially_refunded": "Частично возвращен",
        "canceled": "Отменён", "cancelled": "Отменён", "expired": "Срок истёк",
        "failed": "Ошибка", "pending": "Ожидает оплаты", "processing": "В обработке",
        "chargeback": "Оспорено",
    }.get(status, "Требует проверки")


def display_method(method: str) -> str:
    return _LABELS.get(method.casefold(), method)


def _payment(conn, uid, row):
    meta = database._tx_meta_dict(row["invoice"])
    meta.update(database._tx_meta_dict(row["metadata"]))
    if not isinstance(meta.get("action"), str):
        meta.pop("action", None)
    action = database._describe_transaction_action(meta)
    method = str(row["payment_method"] or meta.get("payment_method") or "Не указан").strip()
    internal = method.casefold() in _INTERNAL
    auto = row["auto_key"] is not None
    status = str(row["status"]).lower()
    verified_debit = internal and (auto or bool(row["ledger_id"] and status in _PAID))
    invoice_status = str(row["invoice_status"]).lower()
    if status == "pending" and invoice_status in _PAID | {"canceled", "cancelled", "expired"}:
        status = invoice_status
    if auto and status in ("charged", "applied"):
        status = "paid"
    paid = status in _PAID
    pid = row["payment_id"]
    record = conn.execute(f"""
        SELECT (SELECT paid_at FROM support_periods WHERE payment_id=? AND user_id=?) AS paid_at,
               (SELECT key_id FROM support_periods WHERE payment_id=? AND user_id=?) AS period_key,
               (SELECT processed_at FROM processed_payments WHERE payment_id=?) AS processed_at,
               EXISTS(SELECT 1 FROM processed_payments WHERE payment_id='refund:'||?) AS compensated,
               {REFUND_STATUS_SQL.format(payment='?', owner='?')} AS refund_status
    """, (pid, uid, pid, uid, pid, pid, pid, uid)).fetchone()
    if record["compensated"] or record["refund_status"] == "refunded":
        status = "refunded"
        paid = False
    when = record["paid_at"] or (row["invoice_time"] if invoice_status in _PAID else record["processed_at"])
    if not when and (internal or not row["invoice_status"]):
        when = row["created"]
    stamp = _date(when) if paid else None
    recent = bool(stamp and timedelta() <= datetime.now(timezone.utc) - stamp < timedelta(minutes=5))
    stamp = stamp or _date(row["created"])
    key_id = row["auto_key"] or record["period_key"] or action["key_id"]
    if key_id and (not 0 < key_id < 2**63 or not conn.execute(
        "SELECT 1 FROM vpn_keys WHERE key_id=? AND user_id=?", (key_id, uid)
    ).fetchone()):
        key_id = None
    label = display_status(record["refund_status"] if paid and record["refund_status"] else status)
    return {
        "payment_id": row["payment_id"],
        "provider_id": action["provider_transaction_id"],
        "amount": f"{row['amount_rub']:.2f} ₽",
        "method": display_method(method),
        "date": stamp.astimezone(_MSK).strftime("%d.%m.%Y %H:%M МСК") if stamp else "Дата неизвестна",
        "status": label,
        "action": "Автопродление" if auto else str(action["action_label"] or "Платёж"),
        "key_id": key_id,
        "recent": recent,
        "internal": internal,
        "verified_debit": verified_debit,
    }


def choices(conn: sqlite3.Connection, uid: int, offset: int) -> tuple[list[dict], bool]:
    rows = conn.execute(
        f"SELECT * FROM ({_PAYMENTS}) ORDER BY created DESC, ledger_id DESC, payment_id DESC LIMIT 3 OFFSET :offset",
        {"uid": uid, "offset": offset},
    ).fetchall()
    result = []
    for row in rows[:2]:
        item = _payment(conn, uid, row)
        item.pop("provider_id")
        result.append(item)
    return result, len(rows) > 2


def snapshot(conn: sqlite3.Connection, uid: int, payment_id: str) -> dict:
    rows = conn.execute(
        f"SELECT * FROM ({_PAYMENTS}) WHERE payment_id=:pid",
        {"uid": uid, "pid": payment_id},
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("Платёж не найден. Выберите оплату заново.")
    return _payment(conn, uid, rows[0])
