"""Краткая сводка для сотрудников. Не сохраняется в переписке тикета."""
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from shop_bot import support_payments
from shop_bot.data_manager import database
from shop_bot.support_refund_policy import MSK, instant


def _date(value):
    stamp = instant(value)
    return stamp.astimezone(MSK).strftime("%d.%m.%Y %H:%M МСК") if stamp else "Дата неизвестна"


def _label(value):
    text = " ".join(str(value or "").split())
    return text if len(text) <= 48 else text[:47] + "…"


def _latest_key(user_id):
    with closing(sqlite3.connect(database.DB_FILE)) as conn:
        conn.row_factory = sqlite3.Row
        key = conn.execute("""
            SELECT key_id, user_key_name, host_name, expire_at, missing_from_server_at
            FROM vpn_keys WHERE user_id=?
            ORDER BY julianday(created_at) DESC, key_id DESC LIMIT 1
        """, (user_id,)).fetchone()
    if not key:
        return None
    labels = [f"#{key['key_id']}"]
    for field in ("user_key_name", "host_name"):
        label = _label(key[field])
        if label and label not in labels:
            labels.append(label)
    expires = instant(key["expire_at"])
    period = "Срок не указан"
    if expires:
        prefix = "Истёк" if expires <= datetime.now(timezone.utc) else "До"
        period = f"{prefix} {_date(expires)}"
    if key["missing_from_server_at"]:
        period = "Не найден на сервере · " + period
    return {"label": " · ".join(labels), "period": period}


def recent(user_id: int):
    """Тот же порядок и статусы возврата, что в журнале. Не передаём метаданные и ссылки."""
    # None в журнале означает «все пользователи», а не пустую выборку.
    if type(user_id) is not int:
        return None
    try:
        rows, _ = database.get_transactions_paginated(user_id=user_id, per_page=3)
        transactions = [{
            "id": row["transaction_id"],
            "amount": f"{float(row['amount_rub'] or 0):.2f} ₽",
            "status": support_payments.display_status(str(row["status"]).strip().lower()),
            "status_code": str(row["status"]).strip().lower(),
            "date": _date(row["created_date"]),
            "method": support_payments.display_method(_label(row["payment_method"]) or "Не указан"),
            "action": _label(row["action_label"]) or "Платёж",
        } for row in rows]
        return {"key": _latest_key(user_id), "transactions": transactions}
    except (sqlite3.Error, TypeError, ValueError, OverflowError):
        logging.exception("Не удалось загрузить сводку для карточки тикета")
        return None
