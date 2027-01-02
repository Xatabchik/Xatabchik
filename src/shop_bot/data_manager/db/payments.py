"""Платежи и транзакции: инвойсы, pending actions, пополнения и возвраты.

Модуль выделен из `database.py` без изменения кода функций; единый публичный
API по-прежнему предоставляет фасад `shop_bot.data_manager.database`.
"""
import sqlite3
from contextlib import closing
from datetime import datetime, timezone, timedelta
import logging
import json
import re
import secrets

__all__ = (
    "PENDING_ACTION_DEFAULT_TTL_HOURS",
    "create_pending_action",
    "get_pending_action",
    "claim_pending_action",
    "set_pending_action_result",
    "cleanup_expired_pending_actions",
    "get_payment_methods_analytics",
    "get_users_without_real_payment_with_keys",
    "get_pending_broadcast_recipients",
    "_connect_pending_db",
    "_PAID_TX_STATUSES",
    "_TERMINAL_TX_STATUSES",
    "_PROVIDER_TX_KEYS",
    "_tx_meta_dict",
    "_provider_transaction_id_from_meta",
    "_mirror_pending_to_ledger",
    "create_payload_pending",
    "patch_pending_metadata",
    "is_valid_yookassa_payment_id",
    "link_pending_yookassa_payment_id",
    "_get_pending_metadata",
    "get_pending_metadata",
    "get_pending_record",
    "revive_cancelled_invoice",
    "prepare_pending_for_fulfillment",
    "_complete_pending",
    "find_and_complete_pending_transaction",
    "get_latest_pending_for_user",
    "claim_processed_payment",
    "payment_fulfillment_claimed",
    "unclaim_processed_payment",
    "refund_payment_once",
    "cancel_pending_transaction",
    "reset_pending_transaction",
    "get_balance",
    "adjust_user_balance",
    "set_balance",
    "add_to_balance",
    "deduct_from_balance",
    "create_pending_transaction",
    "find_and_complete_ton_transaction",
    "_TX_ACTION_LABELS",
    "_describe_transaction_action",
    "_find_nearest_key_id",
    "log_transaction",
    "get_paginated_transactions",
    "get_transactions_paginated",
    "iter_transaction_export",
    "get_transaction_filter_options",
    "get_transaction_keys",
    "get_recent_transactions",
    "check_transaction_exists",
    "get_paid_transaction_for_user",
    "payment_owned_by_user",
    "set_pending_email",
    "clear_pending_email",
    "finalize_pending_email_change",
)


PENDING_ACTION_DEFAULT_TTL_HOURS = 24


def create_pending_action(
    action_type: str,
    *,
    gift_code: str | None = None,
    referrer_id: int | None = None,
    first_token: str | None = None,
    ttl_hours: int = PENDING_ACTION_DEFAULT_TTL_HOURS,
) -> str | None:
    """Создать pending action и вернуть одноразовый случайный токен.

    Токен — единственное, что уходит клиенту; сам контекст (какой именно
    подарок/реферер) остаётся только на сервере и не может быть подменён
    клиентом на этапе завершения (см. get_pending_action/claim_pending_action).
    """
    if action_type not in ("gift", "referral"):
        logging.error("create_pending_action: неизвестный action_type=%r", action_type)
        return None
    token = secrets.token_urlsafe(32)
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO auth_pending_actions
                    (token, action_type, gift_code, referrer_id, first_token, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, datetime('now', ?))
                """,
                (token, action_type, gift_code, referrer_id, first_token,
                 datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds"),
                 f"+{int(ttl_hours)} hours"),
            )
            conn.commit()
        return token
    except sqlite3.Error as e:
        logging.error("Failed to create pending action (%s): %s", action_type, e)
        return None


def get_pending_action(token: str) -> dict | None:
    """Вернуть запись pending action по токену как есть (включая уже
    истёкшие/использованные — вызывающий код сам решает, что показать
    пользователю). Не выполняет побочных эффектов."""
    if not token:
        return None
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM auth_pending_actions WHERE token = ?", (str(token),))
            row = cursor.fetchone()
            return dict(row) if row else None
    except sqlite3.Error as e:
        logging.error("Failed to get pending action: %s", e)
        return None


def claim_pending_action(token: str, user_id: int) -> bool:
    """Атомарно "забрать" pending action для указанного пользователя.

    Ключевой момент идемпотентности/защиты от гонки: UPDATE проверяет
    `consumed_at IS NULL AND expires_at > CURRENT_TIMESTAMP` прямо в WHERE,
    и именно `cursor.rowcount` (а не отдельный предварительный SELECT)
    определяет, успел ли именно этот вызов "выиграть" право применить действие.
    Если два параллельных запроса пришлют один и тот же pending_token —
    claim_pending_action вернёт True ровно для одного из них.
    """
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE auth_pending_actions
                SET consumed_at = CURRENT_TIMESTAMP, consumed_by_user_id = ?
                WHERE token = ? AND consumed_at IS NULL AND expires_at > CURRENT_TIMESTAMP
                """,
                (int(user_id), str(token)),
            )
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error("Failed to claim pending action: %s", e)
        return False


def set_pending_action_result(token: str, result_status: str) -> bool:
    """Сохранить итоговый статус применения действия — чтобы повторный вызов
    complete (тем же пользователем, для уже использованного токена) мог
    вернуть тот же самый структурированный результат без повторного выполнения
    бизнес-логики."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE auth_pending_actions SET result_status = ? WHERE token = ?",
                (result_status, str(token)),
            )
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error("Failed to set pending action result: %s", e)
        return False


def cleanup_expired_pending_actions(max_age_hours: int = 72) -> int:
    """Удалить давно истёкшие pending actions (профилактическая очистка,
    не обязательна для корректности — claim_pending_action и без этого не
    применит просроченный токен)."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM auth_pending_actions WHERE expires_at < datetime('now', ?)",
                (f"-{int(max_age_hours)} hours",),
            )
            count = cursor.rowcount
            cursor.execute("DELETE FROM referral_intents WHERE expires_at <= CURRENT_TIMESTAMP")
            conn.commit()
            return count
    except sqlite3.Error as e:
        logging.error("Failed to cleanup expired pending actions: %s", e)
        return 0


def get_payment_methods_analytics(days: int | None = None) -> list[dict]:
    """Положительные внешние попытки и доля успешных среди записей журнала."""
    result: list[dict] = []
    today = get_msk_time().date()
    start = (today - timedelta(days=days - 1)).isoformat() if days else None
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"""
                SELECT trim(payment_method) AS pm,
                       COUNT(*) FILTER (WHERE {_ANALYTICS_SUCCESS_SQL}) AS success_cnt,
                       TOTAL(amount_rub) FILTER (WHERE {_ANALYTICS_SUCCESS_SQL}) AS success_sum,
                       COUNT(*) AS total_cnt,
                       COUNT(*) FILTER (WHERE lower(trim(status)) = 'pending') AS pending_cnt
                FROM transactions
                WHERE {_EXTERNAL_TX_SQL}
                  AND (:start IS NULL OR {_MSK_DAY_SQL} BETWEEN :start AND :today)
                GROUP BY pm COLLATE NOCASE
                ORDER BY success_sum DESC, pm
                """,
                {"start": start, "today": today.isoformat()},
            )
            for pm, success_cnt, success_sum, total_cnt, pending_cnt in cursor:
                result.append({
                    "payment_method": pm,
                    "success_transactions": success_cnt,
                    "revenue": success_sum,
                    "total_attempts": total_cnt,
                    "pending": pending_cnt,
                    "success_rate_pct": success_cnt / total_cnt * 100,
                })
    except sqlite3.Error as e:
        logging.error(f"Failed to get payment methods analytics: {e}")
    return result


def get_users_without_real_payment_with_keys() -> dict:
    """Владельцы ключей без внешних поступлений за всё время, включая пополнения."""
    result = {"users_with_key_no_real_payment": 0}
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"""
                SELECT COUNT(DISTINCT k.user_id)
                FROM vpn_keys k
                WHERE k.user_id IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1
                      FROM transactions t
                      WHERE t.user_id = k.user_id
                        AND {_income_sql('t')}
                  )
                """
            )
            result["users_with_key_no_real_payment"] = int((cursor.fetchone() or [0])[0] or 0)
    except sqlite3.Error as e:
        logging.error(f"Failed to get users without real payment with keys: {e}")
    return result


def get_pending_broadcast_recipients(campaign_id: int, interval_hours: int) -> list[int]:
    """Users matching the campaign who have not received it yet in this send window."""
    campaign = get_broadcast_campaign(campaign_id)
    if not campaign:
        return []
    try:
        campaign["interval_hours"] = interval_hours
        return list(broadcast_preview(campaign)["recipients"])
    except sqlite3.Error as e:
        logging.error("Failed to get pending broadcast recipients: %s", e)
        return []

def _connect_pending_db() -> sqlite3.Connection:
    """Connection helper for high-contention tables (webhooks/bot)."""
    conn = sqlite3.connect(DB_FILE, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("PRAGMA busy_timeout=5000;")
    except Exception:
        pass
    return conn


_PAID_TX_STATUSES = frozenset({"paid", "success", "succeeded", "completed"})
_TERMINAL_TX_STATUSES = _PAID_TX_STATUSES | frozenset(
    {"cancelled", "canceled", "failed", "expired", "chargeback"}
)
_PROVIDER_TX_KEYS = (
    "platega_transaction_id",
    "cryptobot_invoice_id",
    "heleket_uuid",
    "yookassa_payment_id",
    "rollypay_payment_id",
    "telegram_payment_charge_id",
    "yoomoney_operation_id",
    "ton_tx_hash",
)


def _tx_meta_dict(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _provider_transaction_id_from_meta(metadata: dict | None) -> str | None:
    if not isinstance(metadata, dict):
        return None
    for key in _PROVIDER_TX_KEYS:
        value = metadata.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _mirror_pending_to_ledger(
    cursor: sqlite3.Cursor,
    payment_id: str,
    user_id: int,
    amount_rub,
    metadata,
    status: str = "pending",
) -> None:
    """Дублирует неоплаченный счёт в ``transactions``, чтобы он был виден в истории.

    Уже оплаченную строку не перезаписывает.
    """
    pid = (payment_id or "").strip()
    if not pid:
        return
    meta = _tx_meta_dict(metadata)
    meta_json = json.dumps(meta, ensure_ascii=False)
    payment_method = meta.get("payment_method")
    try:
        amount = float(amount_rub) if amount_rub is not None else float(meta.get("price") or 0)
    except (TypeError, ValueError):
        amount = 0.0
    username = None
    try:
        cursor.execute("SELECT username FROM users WHERE telegram_id = ?", (int(user_id),))
        row = cursor.fetchone()
        if row:
            username = row[0] if not isinstance(row, sqlite3.Row) else row["username"]
    except Exception:
        username = None

    cursor.execute("SELECT status, metadata FROM transactions WHERE payment_id = ?", (pid,))
    existing = cursor.fetchone()
    if existing:
        current_status = (existing[0] or "").strip().lower()
        if current_status in _TERMINAL_TX_STATUSES:
            return
        cursor.execute(
            """
            UPDATE transactions
               SET username = COALESCE(?, username),
                   user_id = ?,
                   amount_rub = ?,
                   payment_method = COALESCE(?, payment_method),
                   metadata = ?,
                   status = ?
             WHERE payment_id = ?
               AND LOWER(TRIM(COALESCE(status, ''))) NOT IN
                   ('paid', 'success', 'succeeded', 'completed', 'cancelled', 'canceled', 'failed', 'expired')
            """,
            (username, int(user_id), amount, payment_method, meta_json, status, pid),
        )
        return
    cursor.execute(
        """
        INSERT INTO transactions
            (username, payment_id, user_id, status, amount_rub, payment_method, metadata)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (username, pid, int(user_id), status, amount, payment_method, meta_json),
    )


def _invoice_snapshot(cursor, pid, metadata):
    """Bind the original merchant locally, never copy keys or infer a shop on a retry."""
    meta = _tx_meta_dict(metadata)
    field = {
        "yookassa": "yookassa_shop_id",
        "platega": "platega_merchant_id",
        "platega crypto": "platega_merchant_id",
    }.get(str(meta.get("payment_method") or "").strip().lower())
    if not field:
        return meta
    original = cursor.execute(
        "SELECT metadata FROM pending_transactions WHERE payment_id=?", (pid,)
    ).fetchone()
    previous = _tx_meta_dict(original[0]) if original else {}
    merchant = previous.get(field) if original else get_setting(field)
    meta.pop(field, None)
    if merchant:
        meta[field] = str(merchant).strip()
    if field == "yookassa_shop_id":
        if (previous.get("receipt") if original else get_setting("receipt_email")):
            meta["receipt"] = True
    return meta


def create_payload_pending(payment_id: str, user_id: int, amount_rub, metadata) -> bool:
    """Create/update pending payload metadata.

    Important: does NOT revive already paid rows (keeps status='paid' intact).
    Зеркалит неоплаченный счёт в ``transactions`` (status=pending) вместе с id провайдера.
    """
    pid = (payment_id or "").strip()
    if not pid:
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute("BEGIN IMMEDIATE")
            invoice = _invoice_snapshot(cursor, pid, metadata)
            cursor.execute(
                '''
                INSERT INTO pending_transactions (payment_id, user_id, amount_rub, metadata, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'pending', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT(payment_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    amount_rub = excluded.amount_rub,
                    metadata = excluded.metadata,
                    updated_at = CURRENT_TIMESTAMP
                WHERE pending_transactions.status = 'pending'
                ''',
                (
                    pid,
                    int(user_id),
                    float(amount_rub) if amount_rub is not None else None,
                    json.dumps(invoice, ensure_ascii=False),
                ),
            )
            cursor.execute(
                "SELECT status FROM pending_transactions WHERE payment_id = ?",
                (pid,),
            )
            pending_row = cursor.fetchone()
            pending_status = (pending_row[0] or "").strip().lower() if pending_row else ""
            if pending_status == "pending":
                _mirror_pending_to_ledger(cursor, pid, int(user_id), amount_rub, invoice, status="pending")
            return True

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to create payload pending {pid}: {e}")
        return False


def patch_pending_metadata(payment_id: str, extra: dict) -> bool:
    """Дописывает поля (id провайдера) в pending и в зеркало ``transactions``."""
    pid = (payment_id or "").strip()
    if not pid or not extra:
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute(
                "SELECT user_id, amount_rub, metadata FROM pending_transactions WHERE payment_id = ? AND status = 'pending'",
                (pid,),
            )
            row = cursor.fetchone()
            if not row:
                return False
            meta = _tx_meta_dict(row[2])
            for key, value in extra.items():
                if value not in (None, ""):
                    meta[key] = value
            cursor.execute(
                """
                UPDATE pending_transactions
                   SET metadata = ?, updated_at = CURRENT_TIMESTAMP
                 WHERE payment_id = ? AND status = 'pending'
                """,
                (json.dumps(meta, ensure_ascii=False), pid),
            )
            _mirror_pending_to_ledger(cursor, pid, int(row[0]), row[1], meta, status="pending")
            return True

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to patch pending metadata {pid}: {e}")
        return False


_YOOKASSA_PAYMENT_ID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_PENDING_META_EXPR = "COALESCE(NULLIF(metadata, ''), '{}')"


def is_valid_yookassa_payment_id(value) -> bool:
    """ID платежа ЮKassa: строго UUID (36 символов, hex и дефисы)."""
    return isinstance(value, str) and _YOOKASSA_PAYMENT_ID_RE.fullmatch(value) is not None


def link_pending_yookassa_payment_id(payment_id, provider_id) -> tuple[str, str | None]:
    """Однократно привязать ID платежа ЮKassa к локальному заказу.

    Один атомарный UPDATE дописывает `yookassa_payment_id` в metadata
    pending_transactions, только если ключа там ещё нет. status, updated_at,
    amount_rub и остальные ключи не меняются; статус заказа не проверяется.
    Уже сохранённый ID никогда не перезаписывается.

    Возвращает (исход, сохранённый ID): written | same | conflict | no_record |
    invalid | error. Исключения наружу не бросает, сетевых вызовов нет.
    """
    pid = payment_id.strip() if isinstance(payment_id, str) else ""
    if not pid or not is_valid_yookassa_payment_id(provider_id):
        return "invalid", None
    prov = provider_id

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            # json_type(...) = 'object': на массиве json_set молча ничего не меняет,
            # и UPDATE отчитался бы о записи, которой нет.
            cursor.execute(
                f"""
                UPDATE pending_transactions
                   SET metadata = json_set({_PENDING_META_EXPR}, '$.yookassa_payment_id', ?)
                 WHERE payment_id = ?
                   AND json_type({_PENDING_META_EXPR}) = 'object'
                   AND json_type({_PENDING_META_EXPR}, '$.yookassa_payment_id') IS NULL
                """,
                (prov, pid),
            )
            if cursor.rowcount == 1:
                return "written", prov
            cursor.execute("SELECT metadata FROM pending_transactions WHERE payment_id = ?", (pid,))
            row = cursor.fetchone()
            if not row:
                return "no_record", None
            try:
                meta = json.loads(row[0] or "{}")
            except ValueError:
                meta = None
            if not isinstance(meta, dict):
                return "error", None
            stored = meta.get("yookassa_payment_id")
            if stored == prov:
                return "same", prov
            return "conflict", None if stored is None else str(stored)

    try:
        result, stored = _retry_sqlite(_work)
    except Exception as exc:
        logging.warning("YooKassa id link failed payment_id=%r provider_id=%s: %s", pid, prov, type(exc).__name__)
        return "error", None
    if result == "written":
        logging.info("YooKassa id linked payment_id=%r provider_id=%s", pid, prov)
    elif result == "conflict":
        logging.warning("YooKassa id conflict payment_id=%r provider_id=%s", pid, prov)
    elif result == "error":
        logging.warning("YooKassa id link skipped: metadata is not an object payment_id=%r provider_id=%s", pid, prov)
    return result, stored


def _get_pending_metadata(payment_id: str) -> dict | None:
    pid = (payment_id or "").strip()
    if not pid:
        return None

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute(
                "SELECT metadata FROM pending_transactions WHERE payment_id = ? AND status = 'pending'",
                (pid,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            raw = row[0] if isinstance(row, (tuple, list)) else row["metadata"]
            try:
                meta = json.loads(raw or "{}")
            except Exception:
                meta = {}
            meta.setdefault("payment_id", pid)
            return meta

    try:
        return _retry_sqlite(_work)
    except sqlite3.Error as e:
        logging.error(f"Failed to read pending transaction {pid}: {e}")
        return None


def get_pending_metadata(payment_id: str) -> dict | None:
    """Public wrapper to fetch pending metadata by payment_id WITHOUT marking it paid."""
    return _get_pending_metadata(payment_id)


def get_pending_record(payment_id: str) -> dict | None:
    """Строка pending_transactions с любым статусом (pending/cancelled/paid)."""
    pid = (payment_id or "").strip()
    if not pid:
        return None

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute(
                "SELECT user_id, amount_rub, metadata, status FROM pending_transactions WHERE payment_id = ?",
                (pid,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            raw = row[2]
            try:
                meta = json.loads(raw or "{}")
            except Exception:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            meta.setdefault("payment_id", pid)
            return {
                "payment_id": pid,
                "user_id": row[0],
                "amount_rub": row[1],
                "metadata": meta,
                "status": (row[3] or "").strip(),
            }

    try:
        return _retry_sqlite(_work)
    except sqlite3.Error as e:
        logging.error(f"Failed to read pending record {pid}: {e}")
        return None


def revive_cancelled_invoice(payment_id: str) -> bool:
    """Вернуть отменённый счёт в pending, если позже пришла реальная оплата."""
    pid = (payment_id or "").strip()
    if not pid:
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute(
                """
                UPDATE pending_transactions
                   SET status = 'pending', updated_at = CURRENT_TIMESTAMP
                 WHERE payment_id = ?
                   AND LOWER(TRIM(COALESCE(status, ''))) IN ('cancelled', 'canceled')
                """,
                (pid,),
            )
            revived = cursor.rowcount == 1
            if revived:
                cursor.execute(
                    """
                    UPDATE transactions
                       SET status = 'pending'
                     WHERE payment_id = ?
                       AND LOWER(TRIM(COALESCE(status, ''))) IN ('cancelled', 'canceled')
                    """,
                    (pid,),
                )
            return revived

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to revive cancelled invoice {pid}: {e}")
        return False


def prepare_pending_for_fulfillment(payment_id: str) -> dict | None:
    """Metadata для выдачи: отменённый счёт поднимаем, paid не трогаем."""
    rec = get_pending_record(payment_id)
    if not rec:
        return None
    status = (rec.get("status") or "").strip().lower()
    if status == "paid":
        return None
    if status in ("cancelled", "canceled"):
        revive_cancelled_invoice(payment_id)
    return _get_pending_metadata(payment_id)


def _complete_pending(payment_id: str) -> bool:
    pid = (payment_id or "").strip()
    if not pid:
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute(
                "UPDATE pending_transactions SET status = 'paid', updated_at = CURRENT_TIMESTAMP WHERE payment_id = ? AND status = 'pending'",
                (pid,),
            )
            return cursor.rowcount == 1

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to complete pending transaction {pid}: {e}")
        return False


def _snapshot_contest_payment(conn, payment_id, metadata):
    # The payment lock and timestamp must survive even a broken contest module.
    try:
        from shop_bot.contest_payments import snapshot_payment
        snapshot_payment(conn, payment_id, metadata)
    except Exception:
        logging.exception("Contest snapshot failed for %s", payment_id)


def find_and_complete_pending_transaction(payment_id: str) -> dict | None:
    """Atomically mark pending transaction as paid and return its metadata.

    Returns None when payment_id is unknown OR already processed.
    """
    pid = (payment_id or "").strip()
    if not pid:
        return None

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)

            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute(
                "SELECT metadata FROM pending_transactions WHERE payment_id = ? AND status = 'pending'",
                (pid,),
            )
            row = cursor.fetchone()
            if not row:
                try:
                    conn.rollback()
                except Exception:
                    pass
                return None

            cursor.execute(
                "UPDATE pending_transactions SET status = 'paid', updated_at = CURRENT_TIMESTAMP WHERE payment_id = ? AND status = 'pending'",
                (pid,),
            )
            if cursor.rowcount != 1:
                try:
                    conn.rollback()
                except Exception:
                    pass
                return None

            meta = _tx_meta_dict(row[0])
            _snapshot_contest_payment(conn, pid, meta)
            conn.commit()
            meta.setdefault("payment_id", pid)
            return meta

    try:
        return _retry_sqlite(_work)
    except sqlite3.Error as e:
        logging.error(f"Failed to complete pending transaction {pid}: {e}")
        return None


def get_latest_pending_for_user(user_id: int) -> dict | None:
    """Return metadata of the most recent PENDING transaction for the user (without completing it)."""
    try:
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute(
                """
                SELECT payment_id, metadata
                FROM pending_transactions
                WHERE user_id = ? AND status = 'pending'
                ORDER BY updated_at DESC, created_at DESC
                LIMIT 1
                """,
                (int(user_id),),
            )
            row = cursor.fetchone()
            if not row:
                return None
            pid = row[0] if isinstance(row, (tuple, list)) else row["payment_id"]
            raw = row[1] if isinstance(row, (tuple, list)) else row["metadata"]
            try:
                meta = json.loads(raw or "{}")
            except Exception:
                meta = {}
            meta.setdefault("payment_id", pid)
            return meta
    except sqlite3.Error as e:
        logging.error(f"Failed to get latest pending for user {user_id}: {e}")
        return None


def claim_processed_payment(payment_id: str, *, metadata: dict | None = None) -> bool:
    """Idempotency guard: returns True only once per payment_id."""
    pid = (payment_id or "").strip()
    if not pid:
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_processed_payments_table(cursor)
            # Reserve delivery / fallback credit under the same write lock as
            # support refunds, including uncertain, not-yet-reconciled ones.
            from shop_bot.support_refunds import has_refund
            cursor.execute("BEGIN IMMEDIATE")
            if has_refund(conn, pid.removeprefix("refund:")):
                return False
            cursor.execute(
                "INSERT OR IGNORE INTO processed_payments (payment_id, processed_at) VALUES (?, CURRENT_TIMESTAMP)",
                (pid,),
            )
            claimed = cursor.rowcount == 1
            if claimed and metadata is not None:
                _snapshot_contest_payment(conn, pid, metadata)
            return claimed

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to claim processed payment {pid}: {e}")
        return False


def payment_fulfillment_claimed(payment_id: str) -> bool:
    """True, если по платежу взят idempotency-lock и он не снят компенсацией.

    Lock ставит `claim_processed_payment` в начале `process_successful_payment`,
    а компенсирующие ветви при сбое выдачи его снимают
    (`unclaim_processed_payment` в _abort_key_fulfillment / _abort_topup_fulfillment),
    чтобы ретрай вебхука мог выдать услугу заново.

    Только для чтения: в отличие от `claim_processed_payment` не вставляет
    строку, поэтому безопасна для поллинга из /api/check-payment.
    """
    pid = (payment_id or "").strip()
    if not pid:
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_processed_payments_table(cursor)
            cursor.execute(
                "SELECT 1 FROM processed_payments WHERE payment_id = ? LIMIT 1",
                (pid,),
            )
            return cursor.fetchone() is not None

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to check processed payment {pid}: {e}")
        return False


def unclaim_processed_payment(payment_id: str) -> bool:
    """Remove idempotency record so a failed payment can be retried."""
    pid = (payment_id or "").strip()
    if not pid:
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_processed_payments_table(cursor)
            cursor.execute("DELETE FROM processed_payments WHERE payment_id = ?", (pid,))
            return cursor.rowcount > 0

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to unclaim processed payment {pid}: {e}")
        return False


def refund_payment_once(
    payment_id: str,
    user_id: int,
    amount: float,
    payment_method: str | None = None,
) -> bool:
    """Вернуть средства за невыданную услугу не более одного раза на payment_id.

    Идемпотентность через ``processed_payments`` с ключом ``refund:{payment_id}`` —
    повторный вызов (retry сети / двойной except) не зачислит сумму дважды.
    Balance → add_to_balance; ReferralBalance → add_to_referral_balance;
    прочие методы (внешние платежи) → add_to_balance (как раньше при сбое выдачи ключа).
    """
    pid = (payment_id or "").strip()
    if not pid or amount is None:
        return False
    try:
        amount_f = float(amount)
    except (TypeError, ValueError):
        return False
    if amount_f <= 0:
        return False

    refund_key = f"refund:{pid}"
    if not claim_processed_payment(refund_key):
        logging.info(
            "refund_payment_once: skip duplicate refund for payment_id=%s user_id=%s",
            pid,
            user_id,
        )
        return False

    pm = (payment_method or "").strip().lower()
    try:
        if pm == "referralbalance":
            ok = bool(add_to_referral_balance(int(user_id), amount_f))
        else:
            ok = bool(add_to_balance(int(user_id), amount_f))
    except Exception as e:
        logging.error(
            "refund_payment_once: credit failed for payment_id=%s user_id=%s: %s",
            pid,
            user_id,
            e,
            exc_info=True,
        )
        ok = False

    if not ok:
        # позволить повторную попытку отката
        try:
            unclaim_processed_payment(refund_key)
        except Exception:
            pass
        return False
    logging.info(
        "refund_payment_once: refunded %.2f via %s for payment_id=%s user_id=%s",
        amount_f,
        pm or "balance",
        pid,
        user_id,
    )
    # A refund claim alone is not confirmation: credit may fail and release
    # it. Never undo a successful credit if contest reconciliation fails.
    try:
        from shop_bot.contest_payments import record_refund
        record_refund(pid)
    except Exception:
        logging.exception("Contest refund needs reconciliation for %s", pid)
    return True


def cancel_pending_transaction(payment_id: str, user_id: int | None = None) -> bool:
    """Пометить неоплаченный pending как cancelled, чтобы Stars/вебхук его не закрыли.

    Меняет только ``status='pending'``. Уже paid не трогает. Если передан user_id —
    только строка этого владельца.
    """
    pid = (payment_id or "").strip()
    if not pid:
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute(
                "SELECT user_id, status FROM pending_transactions WHERE payment_id = ?",
                (pid,),
            )
            pending_row = cursor.fetchone()
            if pending_row and user_id is not None and int(pending_row[0]) != int(user_id):
                return False
            pending_status = (pending_row[1] or "").strip().lower() if pending_row else ""
            if pending_status == "paid":
                return False

            pending_cancelled = False
            if pending_status == "pending":
                cursor.execute(
                    """
                    UPDATE pending_transactions
                    SET status = 'cancelled', updated_at = CURRENT_TIMESTAMP
                    WHERE payment_id = ? AND status = 'pending'
                    """,
                    (pid,),
                )
                pending_cancelled = cursor.rowcount == 1

            if user_id is not None:
                cursor.execute(
                    """
                    UPDATE transactions
                       SET status = 'cancelled'
                     WHERE payment_id = ?
                       AND user_id = ?
                       AND LOWER(TRIM(COALESCE(status, ''))) = 'pending'
                    """,
                    (pid, int(user_id)),
                )
            else:
                cursor.execute(
                    """
                    UPDATE transactions
                       SET status = 'cancelled'
                     WHERE payment_id = ?
                       AND LOWER(TRIM(COALESCE(status, ''))) = 'pending'
                    """,
                    (pid,),
                )
            ledger_cancelled = cursor.rowcount == 1
            return pending_cancelled or ledger_cancelled or pending_status == "cancelled"

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to cancel pending transaction {pid}: {e}")
        return False


def reset_pending_transaction(payment_id: str) -> bool:
    """Reset a completed pending transaction back to 'pending' to allow webhook retry."""
    pid = (payment_id or "").strip()
    if not pid:
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute(
                "UPDATE pending_transactions SET status = 'pending', updated_at = CURRENT_TIMESTAMP WHERE payment_id = ?",
                (pid,),
            )
            return cursor.rowcount > 0

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to reset pending transaction {pid}: {e}")
        return False

def get_balance(user_id: int) -> float:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT balance FROM users WHERE telegram_id = ?", (user_id,))
            result = cursor.fetchone()
            return result[0] if result else 0.0
    except sqlite3.Error as e:
        logging.error(f"Failed to get balance for user {user_id}: {e}")
        return 0.0

def adjust_user_balance(user_id: int, delta: float) -> bool:
    """Скорректировать баланс пользователя на указанную дельту (может быть отрицательной)."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE users SET balance = COALESCE(balance, 0) + ? WHERE telegram_id = ?", (float(delta), user_id))
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error(f"Failed to adjust balance for user {user_id}: {e}")
        return False

def set_balance(user_id: int, value: float) -> bool:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE users SET balance = ? WHERE telegram_id = ?", (value, user_id))
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error(f"Failed to set balance for user {user_id}: {e}")
        return False

def add_to_balance(user_id: int, amount: float) -> bool:
    try:
        logging.info(f"💳 Добавляем {amount:.2f} RUB к балансу пользователя {user_id}")
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()

            cursor.execute("SELECT telegram_id, balance FROM users WHERE telegram_id = ?", (int(user_id),))
            user_row = cursor.fetchone()
            if not user_row:
                logging.error(f"❌ Пользователь {user_id} не найден в базе данных")
                return False
            
            old_balance = user_row[1] or 0.0
            cursor.execute(
                "UPDATE users SET balance = COALESCE(balance, 0) + ? WHERE telegram_id = ?",
                (float(amount), int(user_id))
            )
            conn.commit()
            success = cursor.rowcount > 0
            if success:
                new_balance = old_balance + float(amount)
                logging.info(f"✅ Баланс обновлен: пользователь {user_id} | {old_balance:.2f} → {new_balance:.2f} RUB (+{amount:.2f})")
            else:
                logging.error(f"❌ Не удалось обновить баланс для пользователя {user_id}: строки не затронуты")
            return success
    except sqlite3.Error as e:
        logging.error(f"💥 Ошибка базы данных при пополнении баланса для пользователя {user_id}: {e}")
        return False

def deduct_from_balance(user_id: int, amount: float) -> bool:
    """Атомарное списание с основного баланса при достаточности средств."""
    if amount <= 0:
        return True
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("SELECT balance FROM users WHERE telegram_id = ?", (user_id,))
            row = cursor.fetchone()
            current = row[0] if row and row[0] is not None else 0.0
            if current < amount:
                conn.rollback()
                return False
            cursor.execute(
                "UPDATE users SET balance = COALESCE(balance, 0) - ? WHERE telegram_id = ?",
                (float(amount), int(user_id))
            )
            conn.commit()
            return True
    except sqlite3.Error as e:
        logging.error(f"Failed to deduct from balance for user {user_id}: {e}")
        return False

def create_pending_transaction(payment_id: str, user_id: int, amount_rub: float, metadata: dict) -> int:
    """Create a pending transaction row in `transactions`.

    Used for TON Connect flows.
    """
    pid = (payment_id or "").strip()
    if not pid:
        return 0
    try:
        with sqlite3.connect(DB_FILE, timeout=5.0) as conn:
            cursor = conn.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
                cursor.execute("PRAGMA busy_timeout=5000;")
            except Exception:
                pass

            _mirror_pending_to_ledger(cursor, pid, int(user_id), amount_rub, metadata, status="pending")
            conn.commit()
            cursor.execute("SELECT transaction_id FROM transactions WHERE payment_id = ?", (pid,))
            row = cursor.fetchone()
            return int(row[0]) if row and row[0] is not None else 0
    except sqlite3.Error as e:
        logging.error(f"Failed to create pending transaction: {e}")
        return 0


def find_and_complete_ton_transaction(payment_id: str, amount_ton: float, *, tx_hash=None) -> dict | None:
    """Atomically completes a TON transaction.

    - validates transaction exists and is still pending
    - enforces amount check against metadata (expected_amount_ton/ton_amount/amount_ton) when present
    - updates using `WHERE ... AND status='pending'` to ensure idempotency
    """
    pid = (payment_id or "").strip()
    if not pid:
        return None

    try:
        with sqlite3.connect(DB_FILE, timeout=5.0, isolation_level=None) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
                cursor.execute("PRAGMA busy_timeout=5000;")
            except Exception:
                pass

            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("SELECT metadata FROM transactions WHERE payment_id = ? AND status = 'pending'", (pid,))
            row = cursor.fetchone()
            if not row:
                try:
                    conn.rollback()
                except Exception:
                    pass
                logger.warning(f"TON Webhook: payment_id unknown or already processed: {pid}")
                return None

            raw_meta = row['metadata'] if isinstance(row, dict) or hasattr(row, '__getitem__') else None
            try:
                meta = json.loads(raw_meta or "{}")
            except Exception:
                meta = {}

            expected = meta.get('expected_amount_ton')
            if expected is None:
                expected = meta.get('ton_amount')
            if expected is None:
                expected = meta.get('amount_ton')

            exp_val = None
            try:
                if expected is not None:
                    exp_val = float(expected)
            except Exception:
                exp_val = None

            try:
                amt_val = float(amount_ton)
            except Exception:
                amt_val = None

            if exp_val is not None:
                if amt_val is None:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    logger.warning(f"TON Webhook: missing amount for payment_id={pid}; expected={exp_val}")
                    return None
                tol = max(0.001, exp_val * 0.01)
                if abs(amt_val - exp_val) > tol:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    logger.warning(f"TON Webhook: amount mismatch for payment_id={pid}; got={amt_val}, expected={exp_val}, tol={tol}")
                    return None

            if isinstance(tx_hash, str) and re.fullmatch(r"[0-9a-fA-F]{64}", tx_hash):
                meta["ton_tx_hash"] = tx_hash
            cursor.execute(
                """UPDATE transactions SET status = 'paid', amount_currency = ?, currency_name = 'TON',
                    payment_method = 'TON', metadata = ? WHERE payment_id = ? AND status = 'pending'""",
                (amt_val if amt_val is not None else amount_ton, json.dumps(meta, ensure_ascii=False), pid)
            )
            if cursor.rowcount != 1:
                try:
                    conn.rollback()
                except Exception:
                    pass
                return None

            _snapshot_contest_payment(conn, pid, meta)
            conn.commit()
            meta.setdefault('payment_id', pid)
            return meta

    except sqlite3.Error as e:
        logging.error(f"Failed to complete TON transaction {pid}: {e}")
        return None
_TX_ACTION_LABELS = {
    "new": "Новый ключ",
    "gift": "Подарок (новый ключ)",
    "extend": "Продление ключа",
    "top_up": "Пополнение баланса",
    "traffic_gb_topup": "Докупка трафика",
    "lte_gb_topup": "Докупка LTE-пула",
    "device_topup": "Докупка устройств",
    "main_traffic_reset": "Сброс основного трафика",
}

def _describe_transaction_action(metadata: dict) -> dict:
    """Формирует человекочитаемое описание действия транзакции по её metadata."""
    action = (metadata or {}).get("action")
    key_id = metadata.get("key_id") if isinstance(metadata, dict) else None
    try:
        key_id = int(key_id) if key_id not in (None, "", "None") else None
    except Exception:
        key_id = None
    label = _TX_ACTION_LABELS.get(action, "Оплата тарифа" if action is None else action)
    size_gb = metadata.get("size_gb") if isinstance(metadata, dict) else None
    provider_transaction_id = _provider_transaction_id_from_meta(metadata if isinstance(metadata, dict) else None)
    return {
        "action": action,
        "action_label": label,
        "key_id": key_id,
        "size_gb": size_gb,
        "provider_transaction_id": provider_transaction_id,
    }

def _find_nearest_key_id(cursor, user_id: int | None, host_name: str | None, created_date, window_minutes: int = 20) -> int | None:
    """Best-effort подбор ключа для старых транзакций, в metadata которых ещё не сохранялся key_id.
    Ищет ключ того же пользователя (и хоста, если известен), созданный ближе всего по времени
    к моменту транзакции (в пределах window_minutes)."""
    if not user_id or not created_date:
        return None
    try:
        if host_name:
            cursor.execute(
                """SELECT key_id, created_at FROM vpn_keys
                   WHERE user_id = ? AND host_name = ?
                   ORDER BY ABS(strftime('%s', created_at) - strftime('%s', ?)) ASC
                   LIMIT 1""",
                (int(user_id), host_name, str(created_date)),
            )
        else:
            cursor.execute(
                """SELECT key_id, created_at FROM vpn_keys
                   WHERE user_id = ?
                   ORDER BY ABS(strftime('%s', created_at) - strftime('%s', ?)) ASC
                   LIMIT 1""",
                (int(user_id), str(created_date)),
            )
        row = cursor.fetchone()
        if not row:
            return None
        key_id_val, created_at_val = row[0], row[1]
        try:
            diff = abs((datetime.fromisoformat(str(created_at_val).replace('Z', '')) - datetime.fromisoformat(str(created_date).replace('Z', ''))).total_seconds())
            if diff > window_minutes * 60:
                return None
        except Exception:
            pass
        return int(key_id_val) if key_id_val is not None else None
    except Exception:
        return None

def log_transaction(username: str, transaction_id: str | None, payment_id: str | None, user_id: int, status: str, amount_rub: float, amount_currency: float | None, currency_name: str | None, payment_method: str, metadata: str) -> bool:
    """Записывает транзакцию в таблицу `transactions`.

    ВАЖНО: используем устойчивое к блокировкам подключение (WAL + busy_timeout + retry),
    как и остальные высококонкурентные write-пути (см. _connect_pending_db/_retry_sqlite).
    Раньше здесь использовалось обычное sqlite3.connect() без retry: под конкурентной
    нагрузкой (несколько платежей одновременно) запись могла молча "потеряться" из-за
    'database is locked', при этом баланс пользователя уже был обновлён другой функцией —
    из-за этого доход в аналитике не менялся, хотя баланс пополнялся.

    Не бросает исключение наружу (некоторые вызовы в handlers.py не обёрнуты в try/except
    и не должны прерывать выдачу уже оплаченного ключа) — вместо этого возвращает False
    и подробно логирует ошибку, чтобы проблема не оставалась незамеченной.
    """
    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            pid = (str(payment_id).strip() if payment_id is not None else "")
            new_meta = metadata if isinstance(metadata, str) else json.dumps(metadata or {}, ensure_ascii=False)
            if pid:
                cursor.execute(
                    "SELECT metadata FROM transactions WHERE payment_id = ?",
                    (pid,),
                )
                existing = cursor.fetchone()
                if existing:
                    merged = _tx_meta_dict(existing[0])
                    merged.update(_tx_meta_dict(new_meta))
                    cursor.execute(
                        """
                        UPDATE transactions
                           SET username = COALESCE(?, username),
                               user_id = ?,
                               status = ?,
                               amount_rub = ?,
                               amount_currency = COALESCE(?, amount_currency),
                               currency_name = COALESCE(?, currency_name),
                               payment_method = COALESCE(?, payment_method),
                               metadata = ?
                         WHERE payment_id = ?
                        """,
                        (
                            username,
                            user_id,
                            status,
                            amount_rub,
                            amount_currency,
                            currency_name,
                            payment_method,
                            json.dumps(merged, ensure_ascii=False),
                            pid,
                        ),
                    )
                    return True
            cursor.execute(
                """INSERT INTO transactions
                   (username, transaction_id, payment_id, user_id, status, amount_rub, amount_currency, currency_name, payment_method, metadata, created_date)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (username, transaction_id, payment_id, user_id, status, amount_rub, amount_currency, currency_name, payment_method, new_meta, datetime.now())
            )
            return True

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logging.error(f"Failed to log transaction for user {user_id}: {e}", exc_info=True)
        return False

# Исходный статус нужен для сверки счёта, учёта поступлений и защиты от повторной
# выдачи. В истории учитываем последний подтверждённый возврат вместе с предыдущими.
REFUND_STATUS_SQL = """(
    SELECT CASE WHEN r.returned + r.amount = r.total THEN 'refunded'
                ELSE 'partially_refunded' END
    FROM support_refund_operations r
    WHERE r.payment_id={payment} AND r.user_id={owner} AND r.state='succeeded'
    ORDER BY r.id DESC LIMIT 1
)"""
_TRANSACTION_HISTORY = f"""(
    SELECT t.*, coalesce({REFUND_STATUS_SQL.format(payment='t.payment_id', owner='t.user_id')}, t.status) AS payment_status
    FROM transactions t
)"""


def _history_row(row):
    tx = dict(row)
    if "payment_status" in tx:
        tx["original_status"] = tx["status"]
        tx["status"] = tx.pop("payment_status")
    return tx


def get_paginated_transactions(page: int = 1, per_page: int = 15) -> tuple[list[dict], int]:

    offset = (page - 1) * per_page
    transactions = []
    total = 0
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            
            cursor.execute("SELECT COUNT(*) FROM transactions")
            total = cursor.fetchone()[0]

            query = f"SELECT * FROM {_TRANSACTION_HISTORY} ORDER BY created_date DESC LIMIT ? OFFSET ?"
            cursor.execute(query, (per_page, offset))
            
            for row in cursor.fetchall():
                transaction_dict = _history_row(row)
                
                metadata_str = transaction_dict.get('metadata')
                if metadata_str:
                    try:
                        metadata = json.loads(metadata_str)
                        transaction_dict['host_name'] = metadata.get('host_name', 'N/A')
                        transaction_dict['plan_name'] = metadata.get('plan_name', 'N/A')
                        transaction_dict.update(_describe_transaction_action(metadata))
                    except json.JSONDecodeError:
                        transaction_dict['host_name'] = 'Error'
                        transaction_dict['plan_name'] = 'Error'
                else:
                    transaction_dict['host_name'] = 'N/A'
                    transaction_dict['plan_name'] = 'N/A'
                    transaction_dict.update(_describe_transaction_action({}))

                # Legacy-транзакции (до появления action/key_id в metadata): пытаемся подобрать
                # ключ пользователя, максимально близкий по времени создания к транзакции.
                if not transaction_dict.get('key_id') and transaction_dict.get('action') in (None, 'new', 'extend', 'gift'):
                    host_hint = transaction_dict.get('host_name')
                    host_hint = host_hint if host_hint not in ('N/A', 'Error', None) else None
                    guessed = _find_nearest_key_id(cursor, transaction_dict.get('user_id'), host_hint, transaction_dict.get('created_date'))
                    if guessed:
                        transaction_dict['key_id'] = guessed
                        transaction_dict['key_id_guessed'] = True

                transactions.append(transaction_dict)

    except sqlite3.Error as e:
        logging.error(f"Failed to get paginated transactions: {e}")

    return transactions, total

_JOURNAL_PURPOSES = {
    **_TX_ACTION_LABELS,
    "referral_transfer": "Перевод на основной баланс",
    "referral_payout": "Реферальная выплата",
    "legacy": "Без назначения",
}
_JOURNAL_SORT = {
    "date": "julianday(created_date)",
    "amount": "amount_rub",
    "payment_method": "payment_method COLLATE NOCASE",
}
_BALANCE_SQL = "lower(trim(payment_method)) IN ('balance', 'referralbalance', 'referral_balance')"
_TRANSFER_SQL = "lower(trim(payment_method)) IN ('referraltransfer', 'referral_transfer', 'transfer')"
_PAYOUT_SQL = "lower(trim(payment_method)) IN ('referralpayout', 'referral_payout', 'payout')"
_PENDING_METHOD_SQL = "CASE WHEN json_valid(p.metadata) THEN json_extract(p.metadata, '$.payment_method') END"


def _comparable_status(column: str) -> str:
    # Разные написания успешной оплаты/отмены не требуют проверки.
    status = f"lower(trim(coalesce({column}, '')))"
    return (
        f"CASE WHEN {status} IN ('paid','success','succeeded','completed') THEN 'paid' "
        f"WHEN {status} = 'canceled' THEN 'cancelled' ELSE {status} END"
    )


# Две стороны по payment_id, включая старые SQLite без FULL OUTER JOIN.
# У операций с внутренним балансом и выплат счёт обычно не создаётся.
_RECONCILIATION_SQL = f"""
    SELECT t.transaction_id, t.payment_id, t.username, t.user_id, t.amount_rub,
           t.status, t.payment_method, t.metadata, t.created_date,
           p.user_id AS pending_user_id, p.amount_rub AS pending_amount_rub,
           p.status AS pending_status, p.metadata AS pending_metadata,
           {_comparable_status('t.status')} <> {_comparable_status('p.status')} AS status_diff,
           round(t.amount_rub, 2) IS NOT round(p.amount_rub, 2) AS amount_diff,
           t.user_id <> p.user_id AS user_diff
    FROM transactions t LEFT JOIN pending_transactions p ON p.payment_id = t.payment_id
    WHERE p.payment_id IS NOT NULL OR NOT coalesce(({_BALANCE_SQL} OR {_TRANSFER_SQL} OR {_PAYOUT_SQL}), 0)
    UNION ALL
    SELECT NULL, p.payment_id, u.username, p.user_id, p.amount_rub, p.status,
           {_PENDING_METHOD_SQL}, p.metadata, p.created_at,
           p.user_id, p.amount_rub, p.status, p.metadata, 0, 0, 0
    FROM pending_transactions p
    LEFT JOIN users u ON u.telegram_id = p.user_id
    WHERE NOT EXISTS (SELECT 1 FROM transactions t WHERE t.payment_id = p.payment_id)
"""


def _transaction_query(*, user_id=None, search=None, sort_by=None, sort_dir=None,
                       status=None, method=None, days=None, kind=None, purpose=None, reconcile=False):
    """Общая выборка журнала, количества строк и выгрузки без LIMIT."""
    source = _TRANSACTION_HISTORY
    status_column = "status" if reconcile else "payment_status"
    conditions = []
    params = []
    if reconcile:
        source = f"({_RECONCILIATION_SQL})"
        conditions.append("(transaction_id IS NULL OR pending_user_id IS NULL OR status_diff OR amount_diff OR user_diff)")
    if user_id is not None:
        conditions.append("user_id = ?")
        params.append(int(user_id))
    if search and search.strip():
        columns = ["user_id", "transaction_id", "username", "payment_id", "payment_method", status_column, "metadata"]
        if reconcile:
            columns.extend(["pending_user_id", "pending_status", "pending_metadata"])
        conditions.append("(" + " OR ".join(f"instr(lower({col}), lower(?))" for col in columns) + ")")
        params.extend([search.strip()] * len(columns))
    for column, value in ((status_column, status), ("payment_method", method)):
        if value:
            conditions.append(f"trim({column}) = ? COLLATE NOCASE")
            params.append(value.strip())
    if days in (7, 30, 90):
        conditions.append(f"{_MSK_DAY_SQL} BETWEEN date({_MSK_TODAY_SQL}, ?) AND {_MSK_TODAY_SQL}")
        params.append(f"-{days - 1} days")
    if kind:
        conditions.append({
            # Оплаченный счёт без проводки не увеличивает доход журнала.
            "income": f"transaction_id IS NOT NULL AND {_INCOME_SQL}",
            "balance": _BALANCE_SQL,
            "transfer": _TRANSFER_SQL,
            "payout": _PAYOUT_SQL,
        }.get(kind, "0"))
    if purpose:
        conditions.append("""
            coalesce(nullif(trim(CASE WHEN json_valid(metadata)
                THEN json_extract(metadata, '$.action') END), ''), 'legacy') = ? COLLATE NOCASE
        """)
        params.append(purpose.strip())
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    column = _JOURNAL_SORT.get(sort_by, _JOURNAL_SORT["date"])
    if sort_by == "status":
        column = f"{status_column} COLLATE NOCASE"
    direction = "ASC" if (sort_dir or "").lower() == "asc" else "DESC"
    order = f"ORDER BY {column} {direction}"
    if column != _JOURNAL_SORT["date"]:
        order += ", julianday(created_date) DESC"
    order += ", transaction_id DESC, payment_id DESC"
    return f"FROM {source}{where}", params, order


def _journal_row(row, key_cursor=None):
    tx = _history_row(row)
    meta = _tx_meta_dict(tx.get("metadata"))
    if not isinstance(meta.get("action"), str):
        meta.pop("action", None)
    else:
        meta["action"] = meta["action"].strip().lower() or None
    tx.update(_describe_transaction_action(meta))
    tx["host_name"] = meta.get("host_name", "N/A")
    tx["plan_name"] = meta.get("plan_name", "N/A")
    action = tx["action"]
    if action in _JOURNAL_PURPOSES:
        tx["action_label"] = _JOURNAL_PURPOSES[action]
    package = []
    if meta.get("package_id"):
        package.append(f"№{meta['package_id']}")
    if meta.get("size_gb"):
        package.append(f"{meta['size_gb']} ГБ")
    if meta.get("devices"):
        package.append(f"{meta['devices']} устр.")
    tx["package"] = " · ".join(package)
    if "pending_status" in tx:
        tx["ledger_status"] = tx["status"] if tx["transaction_id"] is not None else None
        pending = _tx_meta_dict(tx.pop("pending_metadata"))
        tx["pending_provider_id"] = _provider_transaction_id_from_meta(pending)
        if tx["transaction_id"] is None:
            tx["issue"] = "Нет записи в журнале"
        elif tx["pending_user_id"] is None:
            tx["issue"] = "Нет счёта"
        else:
            tx["issue"] = "Не совпадают: " + ", ".join(
                label for field, label in (("status_diff", "статус"), ("amount_diff", "сумма"), ("user_diff", "пользователь"))
                if tx[field]
            )
    # Только на экране: для старых записей без key_id показываем гипотезу.
    if key_cursor and not tx["key_id"] and action in (None, "new", "extend", "gift") and tx["transaction_id"] is not None:
        guessed = _find_nearest_key_id(key_cursor, tx["user_id"], meta.get("host_name"), tx["created_date"])
        if guessed:
            tx.update(key_id=guessed, key_id_guessed=True)
    return tx


def get_transaction_filter_options(reconcile=False):
    if reconcile:
        source = "SELECT trim(payment_method), lower(trim(status)) FROM transactions"
        source += f" UNION ALL SELECT trim({_PENDING_METHOD_SQL}), lower(trim(status)) FROM pending_transactions p"
    else:
        source = f"SELECT trim(payment_method), lower(trim(payment_status)) FROM {_TRANSACTION_HISTORY}"
    with closing(sqlite3.connect(DB_FILE)) as conn:
        rows = conn.execute(f"SELECT DISTINCT * FROM ({source})")
        methods, statuses = {}, set()
        for method, status in rows:
            if method:
                methods[method.lower()] = method
            if status:
                statuses.add(status)
    return {
        "methods": {method: method for method in sorted(methods.values(), key=str.lower)},
        "statuses": {status: status for status in sorted(statuses)},
        "purposes": _JOURNAL_PURPOSES,
    }


def get_transaction_keys(transactions: list[dict]) -> dict:
    """Карточки одной страницы: только локальные данные, без ссылок доступа."""
    ids = {t["key_id"] for t in transactions if t.get("key_id") and 0 < t["key_id"] < 2**63}
    if not ids:
        return {}
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(f"""
            SELECT k.key_id, k.user_id, u.username, k.host_name, coalesce(k.key_email, k.email) AS email,
                   datetime(k.created_at, '+3 hours') AS created_msk, datetime(k.expire_at, '+3 hours') AS expire_msk
            FROM vpn_keys k LEFT JOIN users u ON u.telegram_id = k.user_id
            WHERE k.key_id IN ({','.join('?' for _ in ids)})
        """, tuple(ids))
        return {row["key_id"]: dict(row) for row in rows}


def iter_transaction_export(**filters):
    """Один снимок SQLite, без постраничных сдвигов и лимита на число строк."""
    source, params, order = _transaction_query(**filters)
    with closing(sqlite3.connect(DB_FILE)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(f"SELECT *, datetime(created_date, '+3 hours') AS created_msk {source} {order}", params)
        for row in rows:
            yield _journal_row(row)


def get_transactions_paginated(
    page: int = 1,
    per_page: int = 10,
    user_id: int | None = None,
    search: str | None = None,
    sort_by: str | None = None,
    sort_dir: str | None = None,
    *,
    status: str | None = None,
    method: str | None = None,
    days: int | None = None,
    kind: str | None = None,
    purpose: str | None = None,
    reconcile: bool = False,
) -> tuple[list[dict], int]:
    """Универсальная выборка транзакций с фильтром по пользователю, поиском и сортировкой."""
    try:
        page_i = max(1, int(page))
    except Exception:
        page_i = 1
    try:
        per_i = max(1, int(per_page))
    except Exception:
        per_i = 10
    source, params, order = _transaction_query(
        user_id=user_id, search=search, sort_by=sort_by, sort_dir=sort_dir,
        status=status, method=method, days=days, kind=kind, purpose=purpose, reconcile=reconcile,
    )
    try:
        with closing(sqlite3.connect(DB_FILE)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            total = conn.execute(f"SELECT COUNT(*) {source}", params).fetchone()[0]
            offset = (page_i - 1) * per_i
            if offset >= total:
                return [], total
            rows = conn.execute(
                f"SELECT *, datetime(created_date, '+3 hours') AS created_msk {source} {order} LIMIT ? OFFSET ?",
                (*params, min(per_i, total), offset),
            )
            key_cursor = conn.cursor()
            return [_journal_row(row, key_cursor) for row in rows], total
    except sqlite3.Error:
        if user_id is None:
            raise  # В отчёте ошибка запроса не должна выглядеть как пустой журнал.
        logging.exception("Failed to get user transactions")
        return [], 0


def get_recent_transactions(limit: int = 15) -> list[dict]:
    transactions: list[dict] = []
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT
                    k.key_id,
                    k.host_name,
                    k.created_at,
                    u.telegram_id,
                    u.username
                FROM vpn_keys k
                JOIN users u ON k.user_id = u.telegram_id
                ORDER BY datetime(k.created_at) DESC, k.key_id DESC
                LIMIT ?
                """,
                (limit,),
            )
            for row in cursor.fetchall():
                transactions.append(
                    {
                        "key_id": row["key_id"],
                        "host_name": row["host_name"],
                        "created_at": row["created_at"],
                        "telegram_id": row["telegram_id"],
                        "username": row["username"],
                    }
                )
    except sqlite3.Error as e:
        logging.error("Failed to get recent transactions: %s", e)
    return transactions


def check_transaction_exists(payment_id: str) -> bool:
    """Проверить, существует ли уже завершённая транзакция с данным payment_id.

    TON Connect пишет в ``transactions`` строку со ``status='pending'`` ещё до
    подтверждения в блокчейне. Раньше этот SELECT не фильтровал статус — из-за
    этого ``/api/check-payment`` отвечал ``paid: true`` сразу после создания
    счёта. Финальный статус TON-вебхука — ``paid`` (см. find_and_complete_ton_transaction).
    """
    if not payment_id:
        return False
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT 1 FROM transactions
                WHERE payment_id = ?
                  AND LOWER(TRIM(COALESCE(status, ''))) = 'paid'
                LIMIT 1
                """,
                (str(payment_id),),
            )
            return cur.fetchone() is not None
    except Exception as e:
        logger.error(f"Failed to check transaction existence for {payment_id}: {e}")
        return False


def get_paid_transaction_for_user(payment_id: str, user_id: int) -> dict | None:
    """Финальная запись ledger со status='paid' по payment_id, но только владельца.

    Возвращает ``{"action": str, "key_id": int}`` из metadata, которое пишет
    ``process_successful_payment`` уже после выдачи услуги. Чужой или
    неоплаченный payment_id даёт None — без различия «нет» / «чужой».
    """
    pid = (payment_id or "").strip()
    if not pid:
        return None
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT metadata FROM transactions
                WHERE payment_id = ? AND user_id = ?
                  AND LOWER(TRIM(COALESCE(status, ''))) = 'paid'
                LIMIT 1
                """,
                (pid, uid),
            )
            row = cur.fetchone()
    except Exception as e:
        logger.error(f"Failed to read paid transaction {pid}: {e}")
        return None
    if not row:
        return None
    try:
        meta = json.loads(row[0] or "{}")
    except (TypeError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    try:
        key_id = int(meta.get("key_id") or 0)
    except (TypeError, ValueError):
        key_id = 0
    return {"action": str(meta.get("action") or "").strip().lower(), "key_id": key_id}


def payment_owned_by_user(payment_id: str, user_id: int) -> bool:
    """True, если payment_id есть в pending_transactions или transactions у этого user_id.

    Статус не фильтруем: владелец должен иметь возможность поллить и pending,
    и уже оплаченный счёт. Чужой payment_id даёт False (без различия «нет» / «чужой»).
    """
    pid = (payment_id or "").strip()
    if not pid:
        return False
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute(
                "SELECT 1 FROM pending_transactions WHERE payment_id = ? AND user_id = ? LIMIT 1",
                (pid, uid),
            )
            if cursor.fetchone() is not None:
                return True
            cursor.execute(
                "SELECT 1 FROM transactions WHERE payment_id = ? AND user_id = ? LIMIT 1",
                (pid, uid),
            )
            return cursor.fetchone() is not None

    try:
        return bool(_retry_sqlite(_work))
    except sqlite3.Error as e:
        logger.error(f"Failed to check payment ownership for {pid}: {e}")
        return False


def set_pending_email(user_id: int, new_email: str) -> bool:
    """Сохранить новый email, ожидающий подтверждения кодом (смена почты из профиля).
    Текущий auth_email остаётся действующим для входа, пока код не подтверждён."""
    norm = normalize_auth_email(new_email)
    if not norm:
        return False
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cur = conn.cursor()
            cur.execute("UPDATE users SET pending_email = ? WHERE telegram_id = ?", (norm, int(user_id)))
            conn.commit()
            return cur.rowcount > 0
    except Exception as e:
        logger.error(f"Failed to set pending email for user {user_id}: {e}")
        return False


def clear_pending_email(user_id: int) -> bool:
    """Отменить ожидающую смену email (например, пользователь передумал или запросил другой адрес)."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE users SET pending_email = NULL, email_code_hash = NULL, email_code_expires_at = NULL "
                "WHERE telegram_id = ?",
                (int(user_id),),
            )
            conn.commit()
            return cur.rowcount > 0
    except Exception as e:
        logger.error(f"Failed to clear pending email for user {user_id}: {e}")
        return False


def finalize_pending_email_change(user_id: int) -> tuple[bool, str | None]:
    """Подтвердить смену email кодом: перенести `pending_email` в `auth_email`.

    Атомарно перепроверяет, что новый адрес не был занят другим аккаунтом за время
    ожидания кода (защита от гонки, если два пользователя одновременно решили
    переключиться на один и тот же email). Возвращает (ok, new_email_или_текст_ошибки).
    """
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT pending_email FROM users WHERE telegram_id = ?", (int(user_id),))
            row = cur.fetchone()
            pending = row["pending_email"] if row else None
            if not pending:
                return False, "Нет ожидающей смены email"
            if not normalize_auth_email(pending):
                return False, "Некорректный формат email"

            cur.execute(
                "SELECT telegram_id FROM users WHERE auth_email = ? AND telegram_id != ?",
                (pending, int(user_id)),
            )
            if cur.fetchone():
                cur.execute(
                    "UPDATE users SET pending_email = NULL, email_code_hash = NULL, email_code_expires_at = NULL "
                    "WHERE telegram_id = ?",
                    (int(user_id),),
                )
                conn.commit()
                return False, "Этот email уже используется другим аккаунтом"

            cur.execute(
                """
                UPDATE users
                SET auth_email = ?, pending_email = NULL, email_verified = 1,
                    email_code_hash = NULL, email_code_expires_at = NULL
                WHERE telegram_id = ?
                """,
                (pending, int(user_id)),
            )
            conn.commit()
            return True, pending
    except sqlite3.IntegrityError:
        return False, "Этот email уже используется другим аккаунтом"
    except Exception as e:
        logger.error(f"Failed to finalize pending email change for user {user_id}: {e}")
        return False, "Ошибка базы данных"
