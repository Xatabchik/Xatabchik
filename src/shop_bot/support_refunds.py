"""Журнал возвратов. Ни одного вызова issue из фонового задания или webhook.

На одну версию решения можно создать только одну операцию. До обращения к
провайдеру резерв и UUID уже зафиксированы в SQLite; даже падение между
COMMIT и отправкой означает «нужна сверка», а не разрешение отправить снова.
Журнал намеренно не каскадирует при очистке переписки.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from decimal import Decimal

from shop_bot.data_manager import database
from shop_bot.support_refund_payment import API, INTERNAL, check_reference, exists, payment_case
from shop_bot.support_refund_policy import VERSION, RefundError, money, validate_decision

logger = logging.getLogger(__name__)
SANDBOX = "yookassa_test"
STATES = {
    "pending": "В обработке",
    "unknown": "Нужна сверка",
    "failed": "Ошибка",
    "succeeded": "Возвращено",
}


def ensure_schema(cursor):
    # Не использовать executescript: он неявно завершит внешнюю транзакцию миграции.
    cursor.execute("""CREATE TABLE IF NOT EXISTS support_refund_proofs (
        ticket_id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, payment_id TEXT NOT NULL,
        actor TEXT NOT NULL, reference TEXT NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    cursor.execute("""CREATE INDEX IF NOT EXISTS support_ticket_payment
        ON support_tickets(user_id,payment_id,ticket_id)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS support_refund_decisions (
        id INTEGER PRIMARY KEY, ticket_id INTEGER NOT NULL, payment_id TEXT,
        actor TEXT NOT NULL, choice TEXT NOT NULL, ground TEXT NOT NULL, reason TEXT NOT NULL,
        version TEXT NOT NULL, facts TEXT NOT NULL, snapshot TEXT NOT NULL, amount INTEGER,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    cursor.execute("""CREATE INDEX IF NOT EXISTS support_refund_ticket
        ON support_refund_decisions(ticket_id,id)""")
    cursor.execute("""CREATE INDEX IF NOT EXISTS support_refund_decision_payment
        ON support_refund_decisions(payment_id)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS support_refund_operations (
        id INTEGER PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL,
        decision_id INTEGER NOT NULL UNIQUE, ticket_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        payment_id TEXT NOT NULL, provider TEXT NOT NULL, provider_id TEXT NOT NULL,
        merchant TEXT NOT NULL, refund_id TEXT, manual_original TEXT, actor TEXT NOT NULL, mode TEXT NOT NULL,
        amount INTEGER NOT NULL CHECK(amount>0 AND amount<=total), currency TEXT NOT NULL,
        total INTEGER NOT NULL, returned INTEGER NOT NULL, fee TEXT, evidence TEXT,
        state TEXT NOT NULL CHECK(state IN ('pending','unknown','succeeded','failed')),
        retry_at INTEGER NOT NULL, contest_due INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(provider,refund_id)
    )""")
    cursor.execute("""CREATE UNIQUE INDEX IF NOT EXISTS support_refund_active
        ON support_refund_operations(payment_id) WHERE state IN ('pending','unknown')""")
    cursor.execute("""CREATE INDEX IF NOT EXISTS support_refund_payment
        ON support_refund_operations(payment_id,id)""")
    cursor.execute("""CREATE INDEX IF NOT EXISTS support_refund_retry
        ON support_refund_operations(state,retry_at)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS support_refund_events (
        id INTEGER PRIMARY KEY, operation_id TEXT NOT NULL, state TEXT NOT NULL,
        message TEXT NOT NULL, actor TEXT NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    cursor.execute("""CREATE INDEX IF NOT EXISTS support_refund_event
        ON support_refund_events(operation_id,id)""")


@contextmanager
def _db(*, write=False):
    with closing(sqlite3.connect(database.DB_FILE, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def has_refund(conn, payment_id):
    """Для взаимной блокировки с refund_payment_once в его транзакции."""
    return bool(
        exists(conn, "support_refund_operations")
        and conn.execute(
            "SELECT 1 FROM support_refund_operations WHERE payment_id=? AND state!='failed' LIMIT 1",
            (payment_id,),
        ).fetchone()
    )


def enabled():
    return os.getenv("SUPPORT_REFUNDS_ENABLED") == "1"


def sandbox():
    return os.getenv("SUPPORT_REFUNDS_ENABLED") == SANDBOX


def mode_allowed(mode):
    if sandbox():
        return mode == SANDBOX
    return mode == "manual" or (mode == "api" and enabled())


def authorized(actor):
    admins = {name.strip() for name in os.getenv("SUPPORT_REFUND_ADMINS", "").split(",")}
    return bool(actor and actor in admins and actor == database.get_setting("panel_login"))


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _case(db, ticket_id, *, draft=None):
    case = payment_case(db, ticket_id, draft=draft)
    # Включаем режим в снимок решения: одобрение в тестовом магазине нельзя
    # использовать для реального перевода или ручного подтверждения и наоборот.
    test_shop = case.get("provider") == "yookassa" and (
        database.get_setting("yookassa_secret_key") or ""
    ).startswith("test_")
    if sandbox():
        case["sandbox"] = True
        if case.get("provider") != "yookassa":
            case["api_block"] = "В тестовом режиме доступна только ЮKassa."
        elif not test_shop:
            case["api_block"] = "Требуется тестовый магазин ЮKassa."
    elif test_shop:
        case["api_block"] = "Для тестового магазина нужен режим SUPPORT_REFUNDS_ENABLED=yookassa_test."
    rows = db.execute(
        "SELECT * FROM support_refund_operations WHERE payment_id=? ORDER BY id DESC",
        (case["payment_id"],),
    ).fetchall()
    ops = [dict(row) for row in rows if row["user_id"] == case["user_id"]]
    returned = sum(op["amount"] for op in ops if op["state"] == "succeeded")
    reserved = sum(op["amount"] for op in ops if op["state"] in ("pending", "unknown"))
    case.update(returned=returned, reserved=reserved, available=max(0, case["total"] - returned - reserved))
    if case["compensated"]:
        case["blocked"] = "Есть компенсация на баланс или её резерв. Повторная выплата заблокирована."
    elif reserved:
        case["blocked"] = "Дождитесь сверки незавершённой операции по этому платежу."
    elif case["paid"] and not case["available"]:
        case["blocked"] = "Оплата уже возвращена."
    elif case["reversal"]:
        case["api_block"] = "Есть отметка об обратной операции. Сверьте в кабинете провайдера."
    if len(ops) != len(rows) or (
        case["paid"]
        and any(
            any(op[k] != case[k] for k in ("provider", "provider_id", "currency", "total", "merchant"))
            for op in ops
        )
    ):
        case["blocked"] = "Привязка платежа изменилась. Необходима сверка."
    if any((op["mode"] == SANDBOX) != sandbox() for op in ops):
        case["blocked"] = "По этому платежу уже есть операции в другом режиме. Проверьте журнал."
    decisions = [
        dict(row)
        for row in db.execute(
            "SELECT * FROM support_refund_decisions WHERE ticket_id=? ORDER BY id DESC",
            (ticket_id,),
        )
    ]
    last = decisions[0] if decisions else {}
    ready = last.get("choice") == "approve" and not any(op["decision_id"] == last["id"] for op in ops)
    # Снимок не содержит секретов, данных авторизации или произвольной metadata.
    snapshot = _json({k: v for k, v in case.items() if k not in ("api_block", "blocked")})
    if ready and last["snapshot"] != snapshot:
        ready = False
        case["changed"] = True
    case.update(
        operations=ops,
        decisions=decisions,
        decision=last,
        revision=last.get("id", 0),
        ready=ready and not case["blocked"],
        snapshot=snapshot,
    )
    if (case.get("sandbox") or test_shop) and case["api_block"]:
        case["blocked"] = case["blocked"] or case["api_block"]
        case["ready"] = False
    if reserved:
        case["status"] = STATES[next(o["state"] for o in ops if o["state"] in ("pending", "unknown"))]
    elif case["ready"]:
        case["status"] = "Ожидает исполнения"
    elif ops and ops[0]["state"] == "failed":
        case["status"] = "Ошибка"
    elif returned:
        case["status"] = "Возвращено полностью" if returned == case["total"] else "Возвращено частично"
    else:
        case["status"] = "Нет выплат"
    if ops and ops[0]["mode"] == SANDBOX:
        case["status"] = "Тест · " + case["status"]
    return case


def details(ticket_id, *, offset=0):
    with _db() as db:
        case = _case(db, ticket_id)
        if not case["payment_id"]:
            from shop_bot import support_payments

            case["choices"], case["more"] = support_payments.choices(db, case["user_id"], offset)
            case["offset"] = offset
        for decision in case["decisions"]:
            snapshot = json.loads(decision["snapshot"])
            decision["currency"] = snapshot["currency"]
            decision["sandbox"] = snapshot.get("sandbox", False)
        for op in case["operations"]:
            op["events"] = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM support_refund_events WHERE operation_id=? ORDER BY id",
                    (op["operation_id"],),
                )
            ]
        return case


def bind_payment(ticket_id, actor, payment_id):
    """Только пустая привязка, без подмены исходного срока и чужих платежей."""
    from shop_bot import support_payments

    if not payment_id or len(payment_id) > 256:
        raise RefundError("Выберите оплату из истории пользователя.")
    with _db(write=True) as db:
        case = payment_case(db, ticket_id)
        if case["payment_id"]:
            raise RefundError("Платёж уже привязан.")
        try:
            item = support_payments.snapshot(db, case["user_id"], payment_id)
        except ValueError:
            raise RefundError("Оплата не найдена в истории пользователя.") from None
        db.execute(
            """UPDATE support_tickets SET payment_id=?, provider_id=?, payment_snapshot=?,
                         key_id=coalesce(key_id,?) WHERE ticket_id=?""",
            (payment_id, item["provider_id"], _json(item), item["key_id"], ticket_id),
        )
        bound = payment_case(db, ticket_id)
        if not bound["paid"] or not bound["document"]:
            raise RefundError(bound["blocked"] or "Сверьте подтверждение прямой оплаты.")
        db.execute(
            """INSERT INTO support_refund_decisions
            (ticket_id,payment_id,actor,choice,ground,reason,version,facts,snapshot)
            VALUES(?,?,?,'review','4.4','Платёж привязан вручную',?,'{}',?)""",
            (ticket_id, payment_id, actor, VERSION, _json(bound)),
        )


def decide(ticket_id, actor, form):
    with _db(write=True) as db:
        return _decide(db, _case(db, ticket_id), actor, form)


def _decide(db, case, actor, form):
    if form.get("choice") == "approve" and not authorized(actor):
        raise RefundError("Нет права одобрять возврат.")
    if str(case["revision"]) != form.get("revision") or case["reserved"]:
        raise RefundError("Состояние изменилось. Обновите карточку и проверьте журнал.")
    decision = validate_decision(case, form)
    return db.execute(
        """INSERT INTO support_refund_decisions
        (ticket_id,payment_id,actor,choice,ground,reason,version,facts,snapshot,amount)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (case["ticket_id"], case["payment_id"], actor, decision["choice"], decision["ground"],
         decision["reason"], VERSION, _json(decision["facts"]), case["snapshot"], decision["amount"]),
    ).lastrowid


def _params(op):
    return dict(
        provider=op["provider"],
        payment_id=op["payment_id"],
        provider_id=op["provider_id"],
        amount=Decimal(op["amount"]).scaleb(-2),
        total=Decimal(op["total"]).scaleb(-2),
        operation_id=op["operation_id"],
        refund_id=op["refund_id"],
        merchant=op["merchant"],
        sandbox=op["mode"] == SANDBOX,
    )


def _proposal(case, actor, mode, operation_id, revision):
    if not authorized(actor) or not mode_allowed(mode):
        raise RefundError("Нет права распоряжаться средствами.")
    if not case["ready"] or str(case["revision"]) != str(revision):
        raise RefundError(case["blocked"] or "Требуется актуальное решение об одобрении.")
    op = {
        k: case[k]
        for k in (
            "ticket_id",
            "user_id",
            "payment_id",
            "merchant",
            "provider",
            "provider_id",
            "currency",
            "total",
            "returned",
        )
    }
    op.update(
        actor=actor,
        mode=mode,
        operation_id=operation_id,
        decision_id=case["revision"],
        amount=case["decision"]["amount"],
        refund_id=None,
    )
    if mode != "manual":
        if op["provider"] not in API or case["api_block"]:
            raise RefundError(case["api_block"] or "Отправка через API выключена.")
        if op["provider"] == "yookassa":
            rest = case["available"] - op["amount"]
            if (op["amount"] < op["total"] and op["amount"] < 100) or 0 < rest < 100:
                raise RefundError("ЮKassa: частичная сумма и ненулевой остаток должны быть не менее 1 ₽.")
    return op


def preview(ticket_id, actor, mode, revision, *, operation_id=None):
    with _db() as db:
        op = _proposal(_case(db, ticket_id), actor, mode, operation_id or str(uuid.uuid4()), revision)
    op["fee"] = None
    if mode != "manual":
        from shop_bot.modules import refund_providers

        try:
            result = refund_providers.preview(**_params(op))
        except Exception:
            raise RefundError("Проверка провайдера не удалась. Деньги не отправлены.") from None
        if result.get("state") != "ready":
            raise RefundError(result.get("message") or "Операция недоступна у провайдера.")
        if result.get("refunded") != Decimal(op["returned"]).scaleb(-2):
            raise RefundError("Итог возвратов у провайдера отличается. Сверьте предыдущие операции.")
        op["fee"] = result.get("fee")
    return op


def _event(db, op, state, message, actor):
    db.execute(
        """INSERT INTO support_refund_events(operation_id,state,message,actor)
                  VALUES(?,?,?,?)""",
        (op["operation_id"], state, message[:500], actor),
    )


def _confirmed(db, op):
    if op["mode"] != SANDBOX and op["returned"] + op["amount"] == op["total"]:
        db.execute(
            "UPDATE support_refund_operations SET contest_due=1 WHERE operation_id=?", (op["operation_id"],)
        )
    text = (
        f"Возврат подтверждён: {money(op['amount'], op['currency'])}, способ: {op['provider']}. "
        "Срок зачисления зависит от платёжной системы."
    )
    if op["mode"] == SANDBOX:
        text = f"ЮKassa подтвердила тестовый возврат: {money(op['amount'], op['currency'])}. Реальные деньги не переводились."
    # В той же транзакции, что и переход в конечное состояние. Не восстанавливаем
    # удалённую переписку и не переоткрываем закрытые обращения.
    db.execute(
        """INSERT INTO support_messages(ticket_id,sender,content)
                  SELECT ticket_id,'admin',? FROM support_tickets WHERE ticket_id=? AND user_id=?""",
        (text, op["ticket_id"], op["user_id"]),
    )
    db.execute(
        """UPDATE support_tickets SET updated_at=CURRENT_TIMESTAMP
                  WHERE ticket_id=? AND user_id=? AND status='open'""",
        (op["ticket_id"], op["user_id"]),
    )


def _finish(operation_id, result, actor):
    with _db(write=True) as db:
        op = dict(
            db.execute(
                "SELECT * FROM support_refund_operations WHERE operation_id=?", (operation_id,)
            ).fetchone()
        )
        if op["state"] in ("failed", "succeeded"):
            return op["state"]
        state = result.get("state")
        ref = result.get("refund_id") or op["refund_id"]
        message = str(result.get("message") or "")
        refunded = result.get("refunded")
        expected = op["returned"] + (op["amount"] if state == "succeeded" else 0)
        if (
            state not in STATES
            or (op["refund_id"] and ref != op["refund_id"])
            or (state == "succeeded" and not ref)
            or (refunded is not None and refunded != Decimal(expected).scaleb(-2))
            or (
                ref
                and db.execute(
                    """SELECT 1 FROM support_refund_operations
                   WHERE provider=? AND refund_id=? AND operation_id<>?""",
                    (op["provider"], ref, operation_id),
                ).fetchone()
            )
        ):
            state, ref, message = "unknown", op["refund_id"], "Проверьте ID, статус и сумму у провайдера."
        db.execute(
            """UPDATE support_refund_operations SET state=?,refund_id=?,retry_at=?
                      WHERE operation_id=?""",
            (state, ref, int(time.time()) + 300, operation_id),
        )
        if state != op["state"] or ref != op["refund_id"] or actor != "system":
            _event(db, op, state, message, actor)
        if state == "succeeded":
            _confirmed(db, op)
    return state


def _check_original(db, op, original, confirmed):
    if op["provider_id"] or op["provider"] in INTERNAL:
        return None
    original = original.strip()
    if (
        confirmed is not True
        or not 1 <= len(original) <= 255
        or original == op["payment_id"]
        or not original.isprintable()
    ):
        raise RefundError("Отдельно подтвердите ID первоначальной оплаты из выписки провайдера.")
    check_reference(db, op["provider"], op["payment_id"], original)
    return original


def execute(quote, actor, *, reference="", evidence="", original="", original_confirmed=False):
    """Вход — проверенная одноразовая котировка, а не поля HTTP-формы."""
    ticket_id, mode = quote["ticket_id"], quote["mode"]
    fresh = preview(ticket_id, actor, mode, quote["decision_id"], operation_id=quote["operation_id"])
    if fresh != quote:
        raise RefundError("Условия операции изменились. Повторите подтверждение.")
    manual = mode == "manual"
    if manual and not (1 <= len(reference.strip()) <= 255 and 8 <= len(evidence.strip()) <= 1000):
        raise RefundError("Укажите ID возврата и проверяемое подтверждение исполнения.")
    with _db(write=True) as db:
        op = _proposal(_case(db, ticket_id), actor, mode, quote["operation_id"], quote["decision_id"])
        if dict(op, fee=quote["fee"]) != quote:
            raise RefundError("Платёж изменился. Проверьте данные ещё раз.")
        op.update(
            fee=quote["fee"],
            state="succeeded" if manual else "unknown",
            refund_id=reference.strip() if manual else None,
            manual_original=_check_original(db, op, original, original_confirmed) if manual else None,
            evidence=evidence.strip() if manual else None,
            retry_at=int(time.time()) + 120,
        )
        try:
            db.execute(
                """INSERT INTO support_refund_operations
                (operation_id,decision_id,ticket_id,user_id,payment_id,provider,provider_id,merchant,
                 refund_id,manual_original,actor,mode,amount,currency,total,returned,fee,evidence,state,retry_at)
                VALUES(:operation_id,:decision_id,:ticket_id,:user_id,:payment_id,:provider,:provider_id,
                       :merchant,:refund_id,:manual_original,:actor,:mode,:amount,:currency,:total,:returned,:fee,
                       :evidence,:state,:retry_at)""",
                op,
            )
        except sqlite3.IntegrityError:
            raise RefundError("Решение, платёж или ID возврата уже использованы.") from None
        _event(db, op, op["state"], "Подтверждено вручную" if manual else "Сумма зарезервирована", actor)
        if manual:
            _confirmed(db, op)
    if manual:
        return "succeeded"
    from shop_bot.modules import refund_providers

    try:
        result = refund_providers.issue(
            **_params(op),
            expected_refunded=Decimal(op["returned"]).scaleb(-2),
            expected_fee=op["fee"],
        )
        if result.get("state") == "unavailable":
            # Контракт issue: только отказ в preflight до POST. После отправки
            # ни тайм-аут, ни неоднозначный ответ не дают такого результата.
            result = dict(result, state="failed", refunded=None)
    except Exception:
        result = {"state": "unknown", "message": "Ответ не получен, нужна сверка."}
    return _finish(op["operation_id"], result, actor)


def platega_event(payload):
    """Только после проверки обоих заголовков webhook; никогда не создаёт выплату."""
    if not isinstance(payload, dict) or payload.get("status") not in ("PARTIALLY_REFUNDED", "CHARGEBACKED"):
        return None
    return reconcile_provider("platega", payload.get("id"), platega_callback=payload)


def reconcile_provider(provider, provider_id, *, platega_callback=None):
    """Событие — лишь повод проверить операцию у провайдера, не команда на выплату."""
    if provider not in API or not isinstance(provider_id, str) or not provider_id:
        return None
    with _db() as db:
        rows = db.execute(
            """SELECT * FROM support_refund_operations WHERE
            provider=? AND provider_id=? AND state IN ('unknown','pending') AND mode IN ('api',?)""",
            (provider, provider_id, SANDBOX),
        ).fetchall()
    if len(rows) != 1:
        return None
    op = rows[0]
    if platega_callback is not None:
        event = platega_callback
        if (
            provider != "platega"
            or event.get("payload") != op["payment_id"]
            or event.get("currency") != "RUB"
            or event.get("amount") != Decimal(op["total"]).scaleb(-2)
            or any(event[k] != op["merchant"] for k in ("merchantId", "mechantId") if k in event)
            or ("refundId" in event and op["refund_id"] and event["refundId"] != op["refund_id"])
            or ("refundAmount" in event and event["refundAmount"] != Decimal(op["amount"]).scaleb(-2))
        ):
            return None
    return reconcile(op["operation_id"], platega_callback=platega_callback)


def reconcile(operation_id, *, ticket_id=None, actor="system", platega_callback=None):
    with _db() as db:
        row = db.execute(
            "SELECT * FROM support_refund_operations WHERE operation_id=?", (operation_id,)
        ).fetchone()
        if not row or (ticket_id is not None and ticket_id != row["ticket_id"]):
            raise RefundError("Операция не принадлежит этому обращению.")
        if row["state"] in ("failed", "succeeded"):
            return row["state"]
        if row["mode"] not in ("api", SANDBOX) or row["provider"] not in API:
            raise RefundError("Проверьте ручную операцию по документу.")
    from shop_bot.modules import refund_providers

    try:
        if row["merchant"] != (database.get_setting(API[row["provider"]]) or "").strip():
            raise RefundError("Магазин изменился.")
        result = refund_providers.reconcile(**_params(row), platega_callback=platega_callback)
    except Exception:
        result = {"state": "unknown", "message": "Не удалось подтвердить результат у провайдера."}
    return _finish(operation_id, result, actor)


def reconcile_pending(*, limit=20):
    """Запускается и с отключённым API. Только чтение у провайдера."""
    now = int(time.time())
    with _db(write=True) as db:
        rows = db.execute(
            """SELECT operation_id FROM support_refund_operations
            WHERE state IN ('pending','unknown') AND retry_at<=? ORDER BY retry_at,id LIMIT ?""",
            (now, limit),
        ).fetchall()
        db.executemany(
            "UPDATE support_refund_operations SET retry_at=? WHERE operation_id=?",
            [(now + 300, row[0]) for row in rows],
        )
    for row in rows:
        try:
            reconcile(row[0])
        except Exception:
            logger.exception("Ошибка сверки возврата %s", row[0])
    with _db() as db:
        due = db.execute(
            """SELECT operation_id,payment_id,actor FROM support_refund_operations
                            WHERE contest_due=1 ORDER BY id LIMIT ?""",
            (limit,),
        ).fetchall()
    for op in due:
        try:
            from shop_bot.contest_payments import record_refund

            record_refund(op["payment_id"], actor=op["actor"])
            with _db(write=True) as db:
                db.execute(
                    "UPDATE support_refund_operations SET contest_due=0 WHERE operation_id=?",
                    (op["operation_id"],),
                )
        except Exception:
            logger.exception("Не удалось пересчитать билеты по возврату %s", op["operation_id"])
