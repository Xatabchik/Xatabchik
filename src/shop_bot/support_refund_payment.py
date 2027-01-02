"""Повторная привязка к исходному платежу под той же блокировкой, что и резерв.

payment_snapshot — подсказка интерфейса. Для денег используются только проводки,
сохранённые идентификаторы и события конкретного оплаченного периода.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from shop_bot.data_manager import database
from shop_bot.support_refund_policy import RefundError, instant, minor_units, renewal_status, window

API = {"yookassa": "yookassa_shop_id", "platega": "platega_merchant_id"}
INTERNAL = {"balance", "referralbalance"}
PROVIDERS = {
    "yookassa": "yookassa_payment_id",
    "platega": "platega_transaction_id",
    "rollypay": "rollypay_payment_id",
    "heleket": "heleket_uuid",
    "cryptobot": "cryptobot_invoice_id",
    "telegram stars": "telegram_payment_charge_id",
    "ton": "ton_tx_hash",
    "yoomoney": "yoomoney_operation_id",
}


def exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def _row(db, table, pid):
    # table — только константы этого модуля.
    row = db.execute(f"SELECT * FROM {table} WHERE payment_id=?", (pid,)).fetchone()
    return dict(row) if row else {}


def _method(value):
    key = str(value or "").strip().lower()
    return {
        "platega crypto": "platega",
        "stars": "telegram stars",
        "ton connect": "ton",
        "referral_balance": "referralbalance",
    }.get(key, key)


def _minor(value, currency):
    try:
        numeric = Decimal(str(value))
        if not numeric.is_finite() or not -18 <= numeric.adjusted() <= 18:
            raise ValueError
        return minor_units(format(numeric, "f"), currency)
    except (InvalidOperation, ValueError):
        raise RefundError("Не установлена точная сумма исходной операции.") from None


def _original(tx, meta, provider):
    currency = str(tx.get("currency_name") or "RUB").upper()
    amount = tx.get("amount_currency") if currency != "RUB" else tx.get("amount_rub")
    if provider == "telegram stars":
        amount = amount if currency == "XTR" else meta.get("stars_amount")
        currency = "XTR"
    elif provider == "ton" and currency != "TON":
        amount, currency = meta.get("ton_amount"), "TON"
    elif provider in ("cryptobot", "heleket"):
        asset = str(meta.get("paid_asset") or "").strip().upper()
        paid = meta.get("paid_amount")
        if currency == "RUB" or amount is None:
            amount, currency = paid, asset
        elif (asset and currency != asset) or (
            paid is not None and _minor(amount, currency) != _minor(paid, currency)
        ):
            raise RefundError("Актив или сумма по выписке не совпадает с проводкой.")
    return _minor(amount, currency), currency


def check_reference(db, provider, pid, ref):
    """Не связывать один внешний платёж с двумя внутренними счетами."""
    for table in ("pending_transactions", "transactions"):
        if db.execute(
            f"""SELECT 1 FROM {table} WHERE payment_id<>? AND
                CASE WHEN json_valid(metadata) THEN
                    CAST(json_extract(metadata, ?) AS TEXT)=? END LIMIT 1""",
            (pid, "$." + PROVIDERS[provider], ref),
        ).fetchone():
            raise RefundError("ID провайдера связан с разными счетами. Нужна сверка.")
    if db.execute(
        """SELECT 1 FROM support_refund_operations WHERE provider=? AND
           ((payment_id<>? AND (provider_id=? OR manual_original=?))
            OR (payment_id=? AND manual_original<>?)) LIMIT 1""",
        (provider, pid, ref, ref, pid, ref),
    ).fetchone():
        raise RefundError("ID не совпадает с журналом возвратов.")


def _api_block(db, case, invoice, meta):
    provider = case["provider"]
    if provider not in API:
        return "Для этого способа доступна только ручная фиксация."
    if not invoice or not case["provider_id"] or case["currency"] != "RUB":
        return "Нет точной привязки к счёту провайдера в RUB."
    if not case["merchant"] or case["merchant"] != (database.get_setting(API[provider]) or "").strip():
        return "Не подтверждено совпадение магазина."
    if meta.get("factory_bot_id") not in (0, None, "0") or (
        exists(db, "partner_commissions") and _row(db, "partner_commissions", case["payment_id"])
    ):
        return "Оплату через франшизу необходимо сверить вручную."
    if provider == "yookassa":
        if meta.get("receipt") or (database.get_setting("receipt_email") or "").strip():
            return "Необходима ручная коррекция чека."
        try:
            from shop_bot.npd_worker import npd_admin_status

            if npd_admin_status()["connected"]:
                return "Сначала вручную сверьте чек НПД."
        except Exception:
            return "Не удалось проверить настройки НПД."
    return ""


def _first_request(db, owner, pid):
    # Учитываем закрытые обращения и уже проверенные данные удалённой переписки.
    # Разбираем даты до сравнения, не теряя доли секунд и смещение UTC.
    rows = db.execute(
        """SELECT refund_requested_at FROM support_tickets
           WHERE user_id=? AND payment_id=? AND refund_requested_at IS NOT NULL
           UNION ALL
           SELECT json_extract(snapshot,'$.submitted') FROM support_refund_decisions
           WHERE payment_id=? AND json_extract(snapshot,'$.user_id')=?""",
        (owner, pid, pid, owner),
    )
    dates = [instant(row[0]) for row in rows]
    if not dates or None in dates:
        return None
    return min(dates).isoformat(sep=" ")


def _bind(db, ticket, case):
    pid, owner = case["payment_id"], case["user_id"]
    if not pid:
        raise RefundError("Платёж не идентифицирован. Сверьте документ и выберите оплату пользователя.")
    tx = _row(db, "transactions", pid)
    inv = _row(db, "pending_transactions", pid)
    period = _row(db, "support_periods", pid)
    charge = db.execute("SELECT * FROM auto_renew_charges WHERE charge_id=?", (pid,)).fetchone()
    if charge:
        if tx or inv or charge["user_id"] != owner:
            raise RefundError("Неоднозначная привязка автопродления.")
        if charge["state"] == "refunded":
            case["compensated"] = True
            raise RefundError("Списание за автопродление уже возвращено.")
        if charge["state"] not in ("charged", "applied"):
            raise RefundError("Требуется проверка состояния автопродления.")
        tx = dict(
            user_id=owner,
            amount_rub=charge["price"],
            payment_method="Balance",
            transaction_id=pid,
            status="paid",
            metadata=json.dumps(
                {
                    "action": "extend",
                    "duration_days": charge["days"],
                    "auto_renew": True,
                }
            ),
        )
        period.update(auto=1, key_id=charge["key_id"])
        period.setdefault("paid_at", charge["created_at"])
        if charge["state"] == "charged":
            case["blocked"] = "Автопродление ещё обрабатывается. Дождитесь сверки списания."
    if not (tx or inv) or any(row and row["user_id"] != owner for row in (tx, inv, period)):
        raise RefundError("Платёж не идентифицирован. Запросите сведения для ручной привязки.")
    paid = {"paid", "success", "succeeded", "completed"}
    awaiting = inv and (not tx or tx["status"].strip().lower() == "pending")
    if (inv and inv["status"].strip().lower() not in paid) or (
        tx and not awaiting and tx["status"].strip().lower() not in paid
    ):
        raise RefundError("Поступление денег по этой операции не подтверждено.")
    case["awaiting_delivery"] = bool(awaiting)
    tx = tx or inv
    try:
        invoice, delivery = [json.loads(r.get("metadata") or "{}", parse_float=str) for r in (inv, tx)]
        if not isinstance(invoice, dict) or not isinstance(delivery, dict):
            raise ValueError
    except (TypeError, ValueError):
        raise RefundError("Некорректная запись платежа, нужна ручная сверка.") from None
    methods = {_method(m.get("payment_method")) for m in (tx, invoice, delivery)} - {""}
    if len(methods) != 1:
        raise RefundError("Неоднозначный источник оплаты.")
    provider = methods.pop()
    if provider not in PROVIDERS and provider not in INTERNAL:
        raise RefundError("Установите источник оплаты вручную.")
    if inv and _minor(inv["amount_rub"], "RUB") != _minor(tx["amount_rub"], "RUB"):
        raise RefundError("Сумма счёта не совпадает с проводкой.")
    for data in (invoice, delivery):
        if str(data.get("user_id", owner)) != str(owner) or str(data.get("payment_id", pid)) != pid:
            raise RefundError("Не совпадает владелец или идентификатор счёта.")
    key = PROVIDERS.get(provider)
    refs = {str(d[key]).strip() for d in (invoice, delivery) if d.get(key)}
    ref = next(iter(refs), "")
    if len(refs) > 1 or (ticket.get("provider_id") and ticket["provider_id"] != ref):
        raise RefundError("Не совпадает ID провайдера. Проверьте исходную операцию.")
    if ref:
        check_reference(db, provider, pid, ref)
    meta = {**invoice, **delivery}
    merchants = {
        str(d[API[provider]]).strip() for d in (invoice, delivery) if provider in API and d.get(API[provider])
    }
    if len(merchants) > 1:
        raise RefundError("У счёта и проводки разные магазины.")
    if invoice.get("factory_bot_id"):
        meta["factory_bot_id"] = invoice["factory_bot_id"]
    if invoice.get("receipt"):
        meta["receipt"] = True
    if provider == "telegram stars":
        case["stars_bot_id"] = meta.get("stars_bot_id")
    total, currency = _original(tx, meta, provider)
    auto = bool(period.get("auto") or pid.startswith("autorenew:") or meta.get("auto_renew"))
    if period.get("key_id") and ticket.get("key_id") and ticket["key_id"] != period["key_id"]:
        raise RefundError("Подписка не совпадает с оплаченным периодом.")
    first = _first_request(db, owner, pid)
    if not case["ticket_id"] and not first:
        # Оценка до подачи из журнала. При записи заново проверим срок по времени БД.
        first = case["submitted"]
    if first and instant(case["submitted"]) != instant(first):
        case["submitted"] = first
    case.update(
        paid=True,
        total=total,
        currency=currency,
        provider=provider,
        provider_id=ref,
        method=tx.get("payment_method") or meta.get("payment_method"),
        document=case["document"] or (provider in INTERNAL and bool(tx.get("transaction_id"))),
        merchant=next(iter(merchants), ""),
        subscription=meta.get("action") in ("new", "extend", "gift") or auto,
        automatic=auto,
        action=meta.get("action"),
        plan=meta.get("plan_name"),
        days=meta.get("duration_days"),
        period=period,
        disputed=bool(period.get("disputed")),
        window=window(period.get("starts_at"), first, auto),
        renewal_status=renewal_status(
            period.get("consent_at"), period.get("paid_at"), period.get("disabled_at")
        ),
    )
    case["api_block"] = _api_block(db, case, inv, meta)
    case["compensated"] = bool(
        exists(db, "processed_payments") and _row(db, "processed_payments", "refund:" + pid)
    )
    if awaiting and exists(db, "processed_payments") and _row(db, "processed_payments", pid):
        case["blocked"] = "Выдача уже запущена. Необходима сверка до возврата."
    case["reversal"] = bool(
        (
            exists(db, "raffle_payment_jobs")
            and _row(db, "raffle_payment_jobs", pid).get("state") in ("refund", "refunded")
        )
        or (exists(db, "raffle_refunds") and _row(db, "raffle_refunds", pid))
    )


def payment_case(db, ticket_id, *, draft=None):
    if draft is None:
        row = db.execute("SELECT * FROM support_tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
        ticket = dict(row) if row else {}
    else:
        ticket = draft
    if not ticket.get("refund_requested_at") or not ticket.get("user_id"):
        raise RefundError("В обращении нет зарегистрированного запроса на возврат.")
    proof = db.execute(
        """SELECT message_id FROM support_messages WHERE ticket_id=? AND sender='user'
           AND attachment_kind='receipt' AND trim(coalesce(media,''))<>'' ORDER BY message_id""",
        (ticket.get("ticket_id"),),
    ).fetchall()
    case = dict(
        ticket_id=ticket_id,
        user_id=ticket["user_id"],
        payment_id=ticket.get("payment_id"),
        submitted=ticket["refund_requested_at"],
        reason=ticket.get("refund_reason"),
        paid=False,
        document=bool(proof),
        attachments=[m[0] for m in proof],
        blocked="",
        api_block="",
        total=0,
        currency="RUB",
        window=window(None, None, False),
        compensated=False,
        reversal=False,
        period={},
    )
    document = db.execute(
        """SELECT reference FROM support_refund_proofs
           WHERE ticket_id=? AND user_id=? AND payment_id=?""",
        (ticket_id, ticket["user_id"], ticket.get("payment_id")),
    ).fetchone()
    if document:
        case.update(document=True, proof_reference=document["reference"])
    try:
        _bind(db, ticket, case)
    except RefundError as exc:
        case["blocked"] = str(exc)
    return case
