"""Delivered subscription time, not money movements. All windows are [start, end) UTC.

The caller owns the transaction. Neither migration nor live recording awards a
commission. Auto-renewals already have a durable, idempotent delivery ledger.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from shop_bot.data_manager import auto_renew_ledger


_CURRENT_KEY = """
    JOIN vpn_keys k ON k.key_id = p.key_id AND k.user_id = p.user_id
    WHERE k.missing_from_server_at IS NULL AND datetime(k.expire_at) > CURRENT_TIMESTAMP
      AND lower(trim(coalesce(k.tag, ''))) NOT IN ('trial','gift','user_gift','free')
"""
_PAID = f"""
    SELECT p.user_id FROM referral_paid_periods p {_CURRENT_KEY}
      AND p.ends_at > CURRENT_TIMESTAMP AND p.starts_at <= CURRENT_TIMESTAMP
"""
_AUTO = f"""
    SELECT p.user_id FROM auto_renew_charges p {_CURRENT_KEY}
      AND p.state = 'applied' AND p.price > 0 AND typeof(p.price) IN ('integer','real')
      AND p.days > 0 AND typeof(p.days) = 'integer' AND typeof(p.target_ms) = 'integer'
      AND p.target_ms > strftime('%s', CURRENT_TIMESTAMP) * 1000
      AND p.target_ms - p.days * 86400000 <= strftime('%s', CURRENT_TIMESTAMP) * 1000
"""

ACTIVE_SQL = f"SELECT DISTINCT user_id FROM ({_PAID} UNION ALL {_AUTO})"
# One referrer: start with their referrals, not every active customer.
ACTIVE_FOR_REFERRER_SQL = f"""
    SELECT u.telegram_id AS user_id FROM users u
    WHERE u.referred_by = ? AND u.telegram_id != u.referred_by AND (
        EXISTS ({_PAID} AND p.user_id = u.telegram_id)
        OR EXISTS ({_AUTO} AND p.user_id = u.telegram_id)
    )
"""


def initialize(conn: sqlite3.Connection) -> None:
    """Run after the core schema, inside the caller's migration transaction."""
    auto_renew_ledger.ensure_tables(conn.cursor())
    conn.execute("""
        CREATE TABLE IF NOT EXISTS referral_paid_periods (
            payment_id TEXT PRIMARY KEY NOT NULL,
            user_id INTEGER NOT NULL,
            key_id INTEGER NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_ref ON users(referred_by, telegram_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_paid_period_end ON referral_paid_periods(ends_at, starts_at, user_id, key_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_paid_period_user ON referral_paid_periods(user_id, ends_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_auto_applied_end ON auto_renew_charges(state, target_ms) WHERE state = 'applied'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_auto_applied_user ON auto_renew_charges(user_id, target_ms) WHERE state = 'applied'")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS referral_period_migration (
            version INTEGER PRIMARY KEY, unverified INTEGER NOT NULL
        )
    """)
    if not conn.execute("SELECT 1 FROM referral_period_migration WHERE version = 1").fetchone():
        skipped = _backfill(conn)
        conn.execute("INSERT INTO referral_period_migration(version, unverified) VALUES (1, ?)", (skipped,))


def unverified_count(conn: sqlite3.Connection) -> int:
    """Positive, successful legacy payment candidates without a provable window."""
    return conn.execute("SELECT unverified FROM referral_period_migration WHERE version = 1").fetchone()[0]


def _positive_int(value) -> int:
    if isinstance(value, str) and value.isdecimal() and len(value) <= 19:
        value = int(value)
    return value if type(value) is int and 0 < value < 2**63 else 0


def _insert(conn, payment_id, user_id, key_id, start, end) -> bool:
    if start >= end:
        return False
    return conn.execute("""
        INSERT INTO referral_paid_periods(payment_id, user_id, key_id, starts_at, ends_at)
        VALUES (?, ?, ?, ?, ?) ON CONFLICT(payment_id) DO NOTHING
    """, (payment_id, user_id, key_id, str(start), str(end))).rowcount == 1


def record(
    conn: sqlite3.Connection, *, payment_id: str, user_id: int, key_id: int, days: int, now: str,
    delivered_until_ms: int | None = None,
) -> bool:
    """Call only for a delivered, positive paid new/extend (including main Balance).

    The panel appends days to max(old expiry, now). An unexpired trial or
    manual bonus before this purchase is not part of the new paid interval.
    Never recompute a payment's window on retry after a later key update.
    """
    pid = (payment_id or "").strip()
    days = _positive_int(days)
    if not pid or pid.startswith(("autorenew:", "referral_balance:")) or not days:
        return False
    row = conn.execute("""
        SELECT datetime(expire_at) FROM vpn_keys
        WHERE key_id = ? AND user_id = ? AND datetime(expire_at) > ?
    """, (key_id, user_id, now)).fetchone()
    if not row:
        return False
    try:
        # Another renewal may already have changed the local key. Bind this
        # payment to the panel response; the active query still checks the key.
        if delivered_until_ms is not None:
            end = datetime.fromtimestamp(int(delivered_until_ms) // 1000, timezone.utc).replace(tzinfo=None)
        else:
            end = datetime.fromisoformat(row[0])
        start = max(datetime.fromisoformat(now), end - timedelta(days=days))
    except (ValueError, TypeError, OverflowError, OSError):
        return False
    return _insert(conn, pid, user_id, key_id, start, end)


# Bot/webapp providers and the legacy Card/USDT labels in fulfillment.
# Main Balance buys time but must not trigger a second monetary reward.
PAID_METHODS = frozenset({
    "balance", "yookassa", "yoomoney", "platega", "platega crypto", "rollypay",
    "cryptobot", "heleket", "ton", "ton connect", "telegram stars", "card", "usdt",
})


def _metadata(raw) -> dict:
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _days(meta: dict) -> int:
    if meta.get("duration_days") not in (None, 0, "0", ""):
        return _positive_int(meta["duration_days"])
    return _positive_int(meta.get("months")) * 30


def _legacy_window(meta, key, paid_at, previous_end, journal):
    created, expires, description = key
    expiry = datetime.fromisoformat(expires)
    origin = _metadata(description)
    if origin.get("is_trial") or origin.get("source") in ("trial", "gift"):
        return None
    if meta["action"] == "extend" and (journal or "extension" in meta):
        # A completed panel delta is authoritative even after a later manual
        # extension. Its metadata copy survives journal pruning.
        ext = journal or meta["extension"]
        if not isinstance(ext, dict) or ext.get("state") != "done":
            return None
        target = _positive_int(ext.get("target_ms"))
        days = _positive_int(ext.get("days"))
        if not target or not days:
            return None
        end = datetime.fromtimestamp(target // 1000, timezone.utc).replace(tzinfo=None)
        return max(paid_at, end - timedelta(days=days)), min(end, expiry)

    # Direct Balance purchases may have only a plan ID in the ledger. Use
    # the snapshot written at delivery only if the action and plan match.
    duration = _days(meta)
    plan = _positive_int(meta.get("plan_id"))
    source = "purchase" if meta["action"] == "new" else "extend"
    if not duration and plan and plan == _positive_int(origin.get("plan_id")) and origin.get("source") == source:
        duration = _days(origin)
    if not duration:
        return None
    delta = timedelta(days=duration)
    if meta["action"] == "new":
        issued = datetime.fromisoformat(created)
        return max(issued, paid_at), min(expiry, min(issued, paid_at) + delta)

    # Without a saved target, accept only a key expiry explained by the
    # purchase time or a verified paid tail. Never add processing latency.
    base = max(paid_at, previous_end or paid_at)
    if abs(expiry - (base + delta)) > timedelta(minutes=5):
        return None
    return max(base, expiry - delta), min(expiry, base + delta)


def _backfill(conn: sqlite3.Connection) -> int:
    # processed_payments is lazy; the extension journal may not exist on
    # older installations. Never use pending invoices or editable plan rows.
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    claim = "processed_payments" in tables
    journal = "key_extension_applied" in tables
    rows = conn.execute(f"""
        SELECT t.payment_id, t.user_id, lower(trim(t.payment_method)), t.metadata,
               datetime(t.created_date), {"datetime(c.processed_at)" if claim else "NULL"},
               {"e.state, e.target_ms, e.days" if journal else "NULL, NULL, NULL"}
        FROM transactions t
        {"LEFT JOIN processed_payments c ON c.payment_id = t.payment_id" if claim else ""}
        {"LEFT JOIN key_extension_applied e ON e.payment_id = t.payment_id" if journal else ""}
        WHERE lower(trim(t.status)) IN ('paid','success','succeeded','completed')
          AND typeof(t.amount_rub) IN ('real','integer') AND t.amount_rub > 0
          {"AND NOT EXISTS (SELECT 1 FROM processed_payments WHERE payment_id = 'refund:' || t.payment_id)" if claim else ""}
        ORDER BY {"coalesce(c.processed_at, t.created_date)" if claim else "t.created_date"}, t.rowid
    """)
    previous_end = {}
    skipped = 0
    for pid, uid, method, raw, created, claimed, state, target_ms, days in rows:
        meta = _metadata(raw)
        action = meta.get("action")
        if method not in PAID_METHODS or action not in (None, "new", "extend"):
            continue
        if meta.get("is_trial") or meta.get("is_gift"):
            continue
        pid = str(pid or "").strip()
        if pid.startswith(("autorenew:", "referral_balance:")):
            continue
        skipped += 1
        key_id = _positive_int(meta.get("key_id"))
        if not pid or not key_id or not action or meta.get("key_id_guessed"):
            continue
        # TON marks transactions paid before fulfillment, unlike the other providers.
        if method in ("ton", "ton connect") and not claimed:
            continue
        key = conn.execute("""
            SELECT datetime(created_at), datetime(expire_at), description
            FROM vpn_keys WHERE key_id = ? AND user_id = ?
              AND lower(trim(coalesce(tag, ''))) NOT IN ('trial','gift','user_gift','free')
        """, (key_id, uid)).fetchone()
        if not key or not key[1] or not (claimed or created):
            continue
        delta = {"state": state, "target_ms": target_ms, "days": days} if state else None
        try:
            paid_at = datetime.fromisoformat(claimed or created)
            window = _legacy_window(meta, key, paid_at, previous_end.get(key_id), delta)
        except (ValueError, TypeError, OverflowError, OSError):
            continue
        if window and _insert(conn, pid, uid, key_id, *window):
            end = window[1]
            previous_end[key_id] = max(end, previous_end.get(key_id, end))
            skipped -= 1
    return skipped
