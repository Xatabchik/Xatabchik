"""Local NPD receipt outbox. No provider calls or front-end notifications.

Only a caller holding verified payment evidence may enqueue an entry. Callers
own the SQLite transaction so a future payment hook can commit both together.
"""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID


def ensure_np_receipt_outbox(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS npd_receipt_outbox (
        provider TEXT NOT NULL CHECK(provider='yookassa'),
        provider_payment_id TEXT NOT NULL,
        payment_id TEXT NOT NULL UNIQUE,
        action TEXT NOT NULL,
        amount_kopecks INTEGER NOT NULL CHECK(amount_kopecks > 0),
        paid_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'awaiting_connector'
            CHECK(status IN ('awaiting_connector', 'sending', 'review', 'registered')),
        receipt_id TEXT UNIQUE,
        PRIMARY KEY(provider, provider_payment_id)
    )''')


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('NPD timestamps must include an explicit timezone')
    return value.astimezone(timezone.utc)


def _canonical_uuid(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError('Invalid payment identifier')
    return value


def stage_confirmed_yookassa_receipt(
    conn,
    *,
    payment_id,
    provider_payment_id,
    amount_rub,
    action,
    paid_at,
    invoice_created_at,
    enabled_from
):
    """Store a verified, post-activation payment, without registering income.

    `enabled_from=None` is the off switch. A historical invoice is excluded even
    if paid after activation. Amount and timestamps must originate from the
    verified payment and the immutable local order, not a notification payload.
    """
    if enabled_from is None:
        return False
    activated, created, paid = map(_utc, (enabled_from, invoice_created_at, paid_at))
    if created < activated or paid < created:
        return False
    payment_id = _canonical_uuid(payment_id)
    provider_payment_id = _canonical_uuid(provider_payment_id)
    if not isinstance(action, str) or not action.strip():
        raise ValueError('Missing fiscal payment classification')
    try:
        amount = Decimal(str(amount_rub))
        minor = amount * 100
        if (
            not amount.is_finite()
            or amount <= 0
            or minor != minor.to_integral_value()
            or minor >= 2**63
        ):
            raise ValueError('Invalid RUB amount for an NPD receipt')
    except InvalidOperation as e:
        raise ValueError('Invalid RUB amount for an NPD receipt') from e
    values = (
        'yookassa',
        provider_payment_id,
        payment_id,
        action,
        int(minor),
        paid.isoformat(),
    )
    ensure_np_receipt_outbox(conn)
    inserted = conn.execute(
        '''INSERT INTO npd_receipt_outbox
        (provider,provider_payment_id,payment_id,action,amount_kopecks,paid_at)
        VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING''',
        values,
    )
    if inserted.rowcount:
        return True
    existing = conn.execute(
        '''SELECT provider,provider_payment_id,payment_id,action,amount_kopecks,paid_at
        FROM npd_receipt_outbox WHERE (provider=? AND provider_payment_id=?) OR payment_id=?''',
        values[:3],
    ).fetchall()
    if len(existing) != 1 or tuple(existing[0]) != values:
        raise ValueError('NPD receipt conflicts with an existing payment')
    return False
