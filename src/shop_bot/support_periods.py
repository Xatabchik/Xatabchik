"""Неизменяемые оплаченные интервалы [starts_at, ends_at) и события согласия, UTC."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

from shop_bot.data_manager import database, referral_periods


_METHODS = referral_periods.PAID_METHODS | {"referralbalance", "referral_balance"}


def _window(target_ms, days):
    """Панель прибавляет дни к max(предыдущий срок, момент выдачи)."""
    target_ms = referral_periods._positive_int(target_ms)
    days = referral_periods._positive_int(days)
    if not target_ms or not days:
        return None
    try:
        end = datetime.fromtimestamp(target_ms / 1000, timezone.utc).replace(tzinfo=None)
        start = end - timedelta(days=days)
    except (ValueError, OverflowError, OSError):
        return None
    return str(start), str(end)


def record(payment_id, user_id, key_id, method, days, delivered_until_ms, paid_at=None):
    """Только после выдачи. Не перечитывать изменяемый срок ключа даже при повторе."""
    window = _window(delivered_until_ms, days)
    if not window or (method or "").strip().lower() not in _METHODS or payment_id.startswith("autorenew:"):
        return

    def write():
        with closing(database._connect_pending_db()) as conn:
            conn.execute("""
                INSERT INTO support_periods(payment_id,user_id,key_id,starts_at,ends_at,auto,paid_at)
                SELECT ?,?,?,?,?,0,coalesce(datetime(?),
                    (SELECT datetime(updated_at) FROM pending_transactions
                     WHERE payment_id=? AND user_id=? AND status='paid'),
                    (SELECT datetime(processed_at) FROM processed_payments WHERE payment_id=?))
                WHERE EXISTS (SELECT 1 FROM vpn_keys WHERE key_id=? AND user_id=?)
                ON CONFLICT(payment_id) DO NOTHING
            """, (payment_id, user_id, key_id, *window, paid_at, payment_id, user_id, payment_id, key_id, user_id))

    database._retry_sqlite(write)


def _backfill(cursor):
    # created_date может быть датой выставления счёта, не датой оплаты.
    # В referral_paid_periods есть и оценочные строки старой миграции;
    # только живые выдачи одновременно писались в referral_settlements.
    rows = cursor.connection.execute("""
        SELECT t.payment_id,t.user_id,lower(trim(t.payment_method)),t.metadata,
               e.state,e.target_ms,e.days,p.key_id,p.starts_at,p.ends_at,
               coalesce(CASE WHEN json_valid(t.metadata) THEN datetime(json_extract(t.metadata,'$.stars_paid_at')) END,
                        datetime(i.updated_at),datetime(c.processed_at))
        FROM transactions t
        LEFT JOIN pending_transactions i ON i.payment_id=t.payment_id AND i.user_id=t.user_id AND i.status='paid'
        LEFT JOIN processed_payments c ON c.payment_id=t.payment_id
        LEFT JOIN key_extension_applied e ON e.payment_id=t.payment_id
        LEFT JOIN referral_paid_periods p ON p.payment_id=t.payment_id AND p.user_id=t.user_id
            AND EXISTS (SELECT 1 FROM referral_settlements r WHERE r.payment_id=t.payment_id)
        WHERE lower(trim(t.status)) IN ('paid','success','succeeded','completed')
          AND typeof(t.amount_rub) IN ('integer','real') AND t.amount_rub>0
          AND NOT EXISTS (SELECT 1 FROM support_periods s WHERE s.payment_id=t.payment_id)
          AND NOT EXISTS (SELECT 1 FROM processed_payments WHERE payment_id='refund:'||t.payment_id)
          AND (e.state='done' OR p.payment_id IS NOT NULL OR instr(t.metadata,'"extension"')
               OR instr(t.metadata,'"delivered_until_ms"'))
    """)
    for pid, uid, method, raw, state, target, days, ref_key, start, end, paid_at in rows:
        if not isinstance(pid, str) or not pid.strip() or method not in _METHODS or pid.startswith("autorenew:"):
            continue
        meta = referral_periods._metadata(raw)
        if meta.get("action") not in ("new", "extend") or any(
            meta.get(k) for k in ("key_id_guessed", "is_gift", "is_trial")
        ):
            continue
        key_id = referral_periods._positive_int(meta.get("key_id"))
        if not key_id:
            continue
        window = _window(meta.get("delivered_until_ms"), meta.get("duration_days"))
        if not window and meta["action"] == "extend":
            # Копия в metadata переживает очистку журнала.
            ext = meta.get("extension")
            if state == "done":
                window = _window(target, days)
            elif isinstance(ext, dict) and ext.get("state") == "done":
                window = _window(ext.get("target_ms"), ext.get("days"))
        if not window and key_id == ref_key:
            window = start, end
        if window:
            cursor.execute("""
                INSERT INTO support_periods(payment_id,user_id,key_id,starts_at,ends_at,auto,paid_at)
                VALUES (?,?,?,?,?,0,?) ON CONFLICT(payment_id) DO NOTHING
            """, (pid, uid, key_id, *window, paid_at))


# Цель списания может отличаться от фактического срока при параллельном
# продлении. Пока доступна дельта панели, берём её, а не плановую цель.
_AUTO = """
    INSERT INTO support_periods(payment_id,user_id,key_id,starts_at,ends_at,auto,paid_at)
    SELECT charge_id,user_id,key_id,
           strftime('%Y-%m-%d %H:%M:%f',target/1000.0,'unixepoch','-'||duration||' days'),
           strftime('%Y-%m-%d %H:%M:%f',target/1000.0,'unixepoch'),1,
           CASE WHEN charged>0 THEN strftime('%Y-%m-%d %H:%M:%f',charged,'unixepoch') END
    FROM (
        SELECT a.charge_id,a.user_id,a.key_id,coalesce(e.target_ms,a.target_ms) target,
               coalesce(e.days,a.days) duration,coalesce(r.charged_at,a.created_at) charged
        FROM auto_renew_charges a
        LEFT JOIN key_extension_applied e ON e.payment_id=a.charge_id AND e.state='done'
        LEFT JOIN support_auto_recharges r ON r.charge_id=a.charge_id
        WHERE a.state='applied' AND a.price>0 AND typeof(a.price) IN ('integer','real') {scope}
    )
    WHERE typeof(duration)='integer' AND duration>0 AND typeof(target)='integer'
      AND target>duration*86400000 AND datetime(target/1000.0,'unixepoch') IS NOT NULL
    ON CONFLICT(payment_id) DO NOTHING
"""


def ensure_schema(cursor: sqlite3.Cursor):
    """Вызывается после основной миграции. Транзакцией управляет вызывающий."""
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS support_periods (
            payment_id TEXT PRIMARY KEY, user_id INTEGER, key_id INTEGER,
            starts_at TIMESTAMP, ends_at TIMESTAMP, auto INTEGER, paid_at TIMESTAMP,
            consent_at TIMESTAMP, disabled_at TIMESTAMP
        )
    """)
    cursor.execute("""CREATE INDEX IF NOT EXISTS idx_support_auto_period
                      ON support_periods(user_id,key_id,paid_at) WHERE auto=1 AND disabled_at IS NULL""")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS support_auto_renew_history (
            id INTEGER PRIMARY KEY, user_id INTEGER, key_id INTEGER,
            enabled INTEGER, changed_at TIMESTAMP
        )
    """)
    cursor.execute("""CREATE INDEX IF NOT EXISTS idx_support_renew_history
                      ON support_auto_renew_history(user_id,key_id,changed_at,id)""")
    # Платёж могли подтвердить уже после отключения. Важны последнее
    # включение до списания и первое выключение после ЭТОГО включения.
    cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS support_renew_snapshot AFTER INSERT ON support_periods
        WHEN NEW.auto=1 AND NEW.paid_at IS NOT NULL AND NEW.consent_at IS NULL AND NEW.disabled_at IS NULL
        BEGIN
            UPDATE support_periods SET (consent_at,disabled_at) = (
                SELECT h.changed_at, (
                    SELECT d.changed_at FROM support_auto_renew_history d
                    WHERE d.user_id=NEW.user_id AND d.key_id=NEW.key_id AND d.enabled=0
                      AND d.id>coalesce(h.id,0) ORDER BY d.id LIMIT 1
                )
                FROM (SELECT 1) LEFT JOIN support_auto_renew_history h
                  ON h.user_id=NEW.user_id AND h.key_id=NEW.key_id AND h.enabled=1
                  AND h.changed_at<=NEW.paid_at
                ORDER BY h.changed_at DESC,h.id DESC LIMIT 1
            ) WHERE payment_id=NEW.payment_id;
        END
    """)
    cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS support_renew_disabled AFTER INSERT ON support_auto_renew_history
        WHEN NEW.enabled=0
        BEGIN
            UPDATE support_periods SET disabled_at=NEW.changed_at
            WHERE user_id=NEW.user_id AND key_id=NEW.key_id AND auto=1
              AND paid_at<=NEW.changed_at AND disabled_at IS NULL;
        END
    """)
    cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS support_renew_toggle AFTER UPDATE OF auto_renew ON vpn_keys
        WHEN coalesce(OLD.auto_renew,0) != coalesce(NEW.auto_renew,0)
        BEGIN
            INSERT INTO support_auto_renew_history(user_id,key_id,enabled,changed_at)
            VALUES(NEW.user_id, NEW.key_id, coalesce(NEW.auto_renew,0), strftime('%Y-%m-%d %H:%M:%f','now'));
        END
    """)
    # Повторное списание по тому же charge_id сохраняет старый created_at,
    # а updated_at будет перезаписан при переходе charged → applied.
    cursor.execute("CREATE TABLE IF NOT EXISTS support_auto_recharges(charge_id TEXT PRIMARY KEY, charged_at REAL)")
    cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS support_recharge AFTER UPDATE OF state ON auto_renew_charges
        WHEN NEW.state='charged' AND OLD.state='refunded'
        BEGIN
            INSERT INTO support_auto_recharges VALUES (NEW.charge_id,NEW.updated_at)
            ON CONFLICT(charge_id) DO UPDATE SET charged_at=excluded.charged_at;
        END
    """)
    for event, operation in (("insert", "INSERT"), ("apply", "UPDATE OF state")):
        cursor.execute(f"""
            CREATE TRIGGER IF NOT EXISTS support_renew_{event} AFTER {operation} ON auto_renew_charges
            WHEN NEW.state='applied'
            BEGIN
                {_AUTO.format(scope="AND a.charge_id=NEW.charge_id")};
            END
        """)
    cursor.execute(_AUTO.format(scope=""))
    _backfill(cursor)
