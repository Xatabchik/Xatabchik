"""Короткая форма из тикета и журнала. Не вызывает API и не переводит деньги."""

import hashlib

from shop_bot import support_payments, support_refunds as refunds
from shop_bot.data_manager import database
from shop_bot.support_refund_payment import INTERNAL, PROVIDERS, _method
from shop_bot.support_refund_policy import RefundError


def can_refund(tx):
    return bool(
        tx.get("transaction_id") and tx.get("payment_id") and tx.get("user_id")
        and isinstance(tx.get("amount_rub"), (int, float)) and tx["amount_rub"] > 0
        and str(tx.get("original_status", tx.get("status"))).strip().lower() in database._PAID_TX_STATUSES
        and _method(tx.get("payment_method")) in (PROVIDERS.keys() | INTERNAL)
        and str(tx.get("action")).strip().lower() not in ("referral_transfer", "referral_payout", "transfer", "payout")
    )


def buttons(transactions):
    """Один запрос на страницу, без сверки с API для каждой строки."""
    eligible = {tx["payment_id"]: tx for tx in transactions if can_refund(tx)}
    if not eligible:
        return {}
    labels = {tx["transaction_id"]: "Возврат" for tx in eligible.values()}
    with refunds._db() as db:
        rows = db.execute(
            f"""SELECT user_id,payment_id,state,amount,returned,total,mode
                FROM support_refund_operations WHERE payment_id IN ({','.join('?' for _ in eligible)})
                AND state!='failed' ORDER BY id""", tuple(eligible),
        )
        for row in rows:
            tx = eligible[row["payment_id"]]
            if tx["user_id"] != row["user_id"]:
                continue
            label = refunds.STATES[row["state"]]
            if row["state"] == "succeeded":
                label = "Возвращен" if row["returned"] + row["amount"] == row["total"] else "Частично возвращен"
            labels[tx["transaction_id"]] = ("Тест · " if row["mode"] == refunds.SANDBOX else "") + label
    return labels


def fingerprint(case):
    # Не включаем текущее время черновика. Право на исключение проверяется повторно при записи.
    facts = {k: case.get(k) for k in (
        "ticket_id", "source_ticket", "transaction_id", "user_id", "payment_id", "provider_id",
        "provider", "merchant", "currency", "total", "available", "attachments", "document",
        "period", "automatic", "action", "revision", "window", "sandbox", "proof_reference",
    )}
    return hashlib.sha256(refunds._json(facts).encode()).hexdigest()


def _eligible_row(row):
    return row and can_refund({**row, "action": database._tx_meta_dict(row["metadata"]).get("action")})


def linked_transaction(ticket):
    """В тикете без запроса возврата показываем действие только для точной привязки."""
    with refunds._db() as db:
        row = db.execute(
            "SELECT * FROM transactions WHERE payment_id=? AND user_id=?",
            (ticket["payment_id"], ticket["user_id"]),
        ).fetchone()
        return row["transaction_id"] if _eligible_row(row) else None


def _transaction(db, transaction_id):
    row = db.execute("SELECT * FROM transactions WHERE transaction_id=?", (transaction_id,)).fetchone()
    if not _eligible_row(row):
        raise RefundError("Операция не найдена или не является оплаченной покупкой.")
    uid, pid = row["user_id"], row["payment_id"]
    ticket = db.execute(
        """SELECT * FROM support_tickets WHERE user_id=? AND payment_id=?
           AND coalesce(category,'') != 'idea' AND (refund_requested_at IS NOT NULL OR status='open')
           ORDER BY refund_requested_at IS NOT NULL DESC, status='open' DESC, ticket_id DESC LIMIT 1""",
        (uid, pid),
    ).fetchone()
    if ticket and ticket["refund_requested_at"]:
        return {"ticket_id": ticket["ticket_id"]}
    # Для показа ничего не создаём. Снимок берём из проводки, а не из полей формы.
    try:
        item = support_payments.snapshot(db, uid, pid)
    except ValueError:
        raise RefundError("Не удалось сопоставить операцию с оплатой пользователя.") from None
    draft = dict(ticket) if ticket else dict(user_id=uid, payment_id=pid, provider_id=item["provider_id"])
    draft["refund_requested_at"] = draft.get("refund_invited_at") or db.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
    case = refunds._case(db, None, draft=draft)
    case.update(transaction_id=transaction_id, payment=item, source_ticket=draft.get("ticket_id"))
    return case


def transaction_details(transaction_id):
    with refunds._db() as db:
        return _transaction(db, transaction_id)


def _register(db, case):
    if case["blocked"]:
        raise RefundError(case["blocked"])
    if case["source_ticket"]:
        db.execute(
            """UPDATE support_tickets SET refund_requested_at=coalesce(refund_invited_at,CURRENT_TIMESTAMP),
               refund_reason='По инициативе администратора', category='refund', updated_at=CURRENT_TIMESTAMP
               WHERE ticket_id=? AND refund_requested_at IS NULL""",
            (case["source_ticket"],),
        )
        return case["source_ticket"]
    # Закрытая карточка хранит историю операции, не занимает место открытого тикета.
    item = case["payment"]
    return db.execute(
        """INSERT INTO support_tickets(user_id,category,status,subject,payment_id,provider_id,
            payment_snapshot,key_id,refund_reason,refund_requested_at,created_by_admin)
           VALUES(?,'refund','closed','Возврат по оплате',?,?,?,?,'По инициативе администратора',CURRENT_TIMESTAMP,1)""",
        (case["user_id"], case["payment_id"], case["provider_id"], refunds._json(item), item["key_id"]),
    ).lastrowid


def mode(case):
    if refunds.sandbox():
        return refunds.SANDBOX
    if not case["api_block"] and refunds.enabled():
        return "api"
    return "manual"


def prepare(actor, form, *, ticket_id=None, transaction_id=None):
    """Запись решения и привязка к оплате атомарны. Исполнение — отдельное подтверждение."""
    if not refunds.authorized(actor):
        raise RefundError("Нет права одобрять возврат.")
    ground = form.get("ground")
    if ground not in ("4.2", "4.3", "law") or form.get("checked") != "yes":
        raise RefundError("Выберите основание и подтвердите проверку оплаты и условий возврата.")
    reason = (form.get("reason") or "").strip() if ground == "law" else ""
    if ground == "law" and not reason:
        raise RefundError("Укажите основание по закону.")
    decision = dict(
        choice="approve", ground=ground, amount=form.get("amount"), revision=form.get("revision"),
        reason=reason or ("Невозможно предоставить доступ по вине сервиса" if ground == "4.2"
                          else "Исключение в течение 24 часов с начала доступа"),
        proof="yes", period_checked="yes", legal_checked="yes",
    )
    if ground == "4.2":
        decision.update(access="absent", service_fault="yes", impossible="yes")
    elif ground == "4.3":
        decision.update(access="provided")

    with refunds._db(write=True) as db:
        case = _transaction(db, transaction_id) if transaction_id is not None else refunds._case(db, ticket_id)
        if transaction_id is not None and case["ticket_id"]:
            raise RefundError("По этой оплате уже есть заявка. Проверьте её состояние.")
        if form.get("snapshot") != fingerprint(case) or form.get("mode") != mode(case) or case["ready"]:
            raise RefundError("Условия изменились. Обновите страницу и проверьте решение.")
        if transaction_id is not None:
            ticket_id = _register(db, case)
            case = refunds._case(db, ticket_id)
        if not case["document"] and case["paid"]:
            reference = (form.get("receipt_reference") or "").strip()
            if not 4 <= len(reference) <= 255 or not reference.isprintable() or reference == case["payment_id"]:
                raise RefundError("Укажите номер чека или запись из выписки о платеже сервису.")
            db.execute(
                """INSERT INTO support_refund_proofs(ticket_id,user_id,payment_id,actor,reference)
                   VALUES(?,?,?,?,?)""",
                (ticket_id, case["user_id"], case["payment_id"], actor, reference),
            )
            case = refunds._case(db, ticket_id)
        revision = refunds._decide(db, case, actor, decision)
        return ticket_id, revision, mode(case)
