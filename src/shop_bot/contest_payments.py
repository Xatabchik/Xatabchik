"""Durable contest side effects. Never replay payment or key fulfillment."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import time
from contextlib import closing, contextmanager

from shop_bot.data_manager import database

logger = logging.getLogger(__name__)


def _ensure_jobs(conn):
    # Independent of contest migration: even a broken raffle schema must not
    # prevent recording a payment for later reconciliation.
    conn.execute("""CREATE TABLE IF NOT EXISTS raffle_payment_jobs (
        id INTEGER PRIMARY KEY, payment_id TEXT NOT NULL UNIQUE,
        paid_at INTEGER NOT NULL, enabled INTEGER NOT NULL,
        state TEXT NOT NULL, buyer_id INTEGER, action TEXT, amount REAL,
        subscription_days INTEGER, host_name TEXT, plan_id INTEGER, actor TEXT,
        attempts INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0,
        last_error TEXT, admission TEXT
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS raffle_jobs_due
                    ON raffle_payment_jobs(state,retry_at)""")
    conn.execute("""CREATE INDEX IF NOT EXISTS raffle_jobs_buyer
                    ON raffle_payment_jobs(buyer_id,paid_at)""")


def _exists(conn, table):
    return (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        is not None
    )


def _snapshot(conn, payment_id):
    from shop_bot import contests

    _ensure_jobs(conn)
    paid_at = int(time.time())
    enabled = contests.module_enabled(conn)
    inserted = conn.execute(
        """INSERT INTO raffle_payment_jobs(payment_id,paid_at,enabled,state)
           VALUES (?,?,?,'awaiting') ON CONFLICT(payment_id) DO NOTHING""",
        (payment_id, paid_at, enabled),
    ).rowcount
    if inserted and enabled:
        # A technical retry must not attach an earlier order to a newly
        # created contest, or silently pick up a new package price in tickets.
        rows = []
        if _exists(conn, "raffle_policy"):
            rows = conn.execute(
                """SELECT id, sources, hosts, plans FROM raffle_contests
                   WHERE enabled=1 AND drawn_at IS NULL AND cancelled=0 AND archived=0
                     AND starts_at<=? AND ends_at>?""",
                (paid_at, paid_at),
            ).fetchall()
        admission = {
            "contests": {cid: [json.loads(s), json.loads(h), json.loads(p)] for cid, s, h, p in rows},
            "policy": contests._policy(conn) if rows else None,
        }
        conn.execute(
            "UPDATE raffle_payment_jobs SET admission=? WHERE payment_id=?",
            (json.dumps(admission), payment_id),
        )


def saved_admission(conn, payment_id):
    if not _exists(conn, "raffle_payment_jobs"):
        return None
    job = conn.execute(
        "SELECT admission FROM raffle_payment_jobs WHERE payment_id=? AND state='pending'",
        (payment_id,),
    ).fetchone()
    return json.loads(job[0]) if job and job[0] else None


def snapshot_payment(conn, payment_id, metadata):
    """Capture the switch inside the original payment transaction, before
    dispatch. An awaiting job is never awarded until delivery is confirmed.
    """
    if metadata.get("action") in ("new", "extend", "gift") and float(metadata.get("price") or 0) > 0:
        _snapshot(conn, payment_id)


def is_refunded(conn, payment_id):
    return _exists(conn, "raffle_payment_jobs") and bool(
        conn.execute(
            """SELECT 1 FROM raffle_payment_jobs
           WHERE payment_id=? AND state IN ('refund','refunded')""",
            (payment_id,),
        ).fetchone()
    )


def is_first_subscription(conn, buyer_id, payment_id, now):
    """Check positive, delivered new/extend payments in the award transaction.

    A trial conversion can be an extend. Gifts, deposits, free periods and
    failed invoices are not subscriptions. The invoice creation date can be
    days before payment; prefer the processing time when available.
    """
    # Jobs include payments made on pause and ones still waiting for a retry.
    # They are written before the financial ledger. Break same-second ties by
    # admission order, not by the order in which the retry worker runs.
    jobs = _exists(conn, "raffle_payment_jobs")
    processed = _exists(conn, "raffle_processed")
    # Direct administrator refunds also have a tombstone in raffle_refunds.
    not_reversed = (
        """AND NOT EXISTS (
        SELECT 1 FROM raffle_refunds f WHERE f.payment_id=j.payment_id
    )"""
        if processed
        else ""
    )
    if (
        jobs
        and conn.execute(
            f"""SELECT 1 FROM raffle_payment_jobs j
           WHERE buyer_id=? AND action IN ('new','extend')
             AND state IN ('paused','pending','done')
             AND (paid_at,id) < (?,coalesce(
                 (SELECT id FROM raffle_payment_jobs WHERE payment_id=?),9223372036854775807))
             AND payment_id<>? {not_reversed} LIMIT 1""",
            (buyer_id, now, payment_id, payment_id),
        ).fetchone()
    ):
        return False
    # A later job may already have a no-invite decision in this same second.
    # Only count non-queued events here, except for an invite already issued
    # while another payment was still awaiting delivery.
    direct = (
        """AND NOT EXISTS (
        SELECT 1 FROM raffle_payment_jobs j WHERE j.payment_id=r.payment_id
    )"""
        if jobs
        else ""
    )
    if (
        processed
        and conn.execute(
            f"""SELECT 1 FROM raffle_processed r
           WHERE r.buyer_id=? AND r.payment_id<>? AND r.action IN ('new','extend')
             AND ((r.event_at<=? {direct}) OR EXISTS (
                 SELECT 1 FROM raffle_tickets t
                 JOIN raffle_entries e ON e.ticket_id=t.number
                 JOIN raffle_contests c ON c.id=e.contest_id
                 WHERE t.payment_id=r.payment_id AND t.reason='invite' AND c.legacy_invites=0
             ))
             AND NOT EXISTS (SELECT 1 FROM raffle_refunds f WHERE f.payment_id=r.payment_id)
           LIMIT 1""",
            (buyer_id, payment_id, now),
        ).fetchone()
    ):
        return False
    if (
        _exists(conn, "auto_renew_charges")
        and conn.execute(
            """SELECT 1 FROM auto_renew_charges
           WHERE user_id=? AND charge_id<>? AND state='applied' AND price>0 AND days>0
             AND created_at<? LIMIT 1""",
            (buyer_id, payment_id, now + 1),
        ).fetchone()
    ):
        return False
    if not _exists(conn, "transactions"):
        return True
    claims = _exists(conn, "processed_payments")
    paid_at = "coalesce(c.processed_at,t.created_date)" if claims else "t.created_date"
    join = "LEFT JOIN processed_payments c ON c.payment_id=t.payment_id" if claims else ""
    not_refunded = (
        """AND NOT EXISTS (
        SELECT 1 FROM processed_payments WHERE payment_id='refund:' || t.payment_id
    )"""
        if claims
        else ""
    )
    historical = (
        """AND NOT EXISTS (
        SELECT 1 FROM raffle_payment_jobs WHERE payment_id=t.payment_id
    )"""
        if jobs
        else ""
    )
    if processed:
        historical += """ AND NOT EXISTS (
            SELECT 1 FROM raffle_refunds WHERE payment_id=t.payment_id
        )"""
    return not conn.execute(
        f"""SELECT 1 FROM transactions t {join}
            WHERE t.user_id=? AND t.payment_id<>?
              AND lower(trim(t.status)) IN ('paid','success','succeeded','completed')
              AND typeof(t.amount_rub) IN ('integer','real') AND t.amount_rub>0
              AND CAST(strftime('%s',{paid_at}) AS INTEGER)<=?
              AND CASE WHEN json_valid(t.metadata) THEN
                  json_extract(t.metadata,'$.action') IN ('new','extend')
                  AND NOT coalesce(json_extract(t.metadata,'$.is_trial'),0)
                  AND NOT coalesce(json_extract(t.metadata,'$.is_gift'),0)
              END
              {not_refunded} {historical}
            LIMIT 1""",
        (buyer_id, payment_id, now),
    ).fetchone()


@contextmanager
def _db():
    with closing(sqlite3.connect(database.DB_FILE, timeout=5)) as conn, conn:
        conn.row_factory = sqlite3.Row
        yield conn


def _process(payment_id):
    """Lease one job. Crashes before acknowledgement replay only idempotent
    contest writes. A refund supersedes even an already leased award.
    """
    from shop_bot import contests

    now = int(time.time())
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        job = conn.execute(
            """SELECT * FROM raffle_payment_jobs
               WHERE payment_id=? AND state IN ('pending','refund') AND retry_at<=?""",
            (payment_id, now),
        ).fetchone()
        if not job:
            return
        if job["state"] == "pending" and not contests.module_enabled(conn):
            return
        conn.execute(
            "UPDATE raffle_payment_jobs SET retry_at=?,attempts=attempts+1 WHERE payment_id=?",
            (now + 60, payment_id),
        )

    state = job["state"]
    error = None
    retry_at = 0
    try:
        if state == "refund":
            contests.refund_payment(payment_id, actor=job["actor"])
            state = "refunded"
        else:
            count = contests.award(
                payment_id,
                job["buyer_id"],
                job["action"],
                job["amount"],
                subscription_days=job["subscription_days"],
                host_name=job["host_name"],
                plan_id=job["plan_id"],
                now=job["paid_at"],
            )
            if count is not None:
                state = "done"
    except Exception as exc:
        logger.exception("Raffle %s failed for %s; retry scheduled", state, payment_id)
        error = type(exc).__name__
        retry_at = now + min(3600, 15 * (2 ** min(job["attempts"], 8)))
    with _db() as conn:
        conn.execute(
            """UPDATE raffle_payment_jobs SET state=?,retry_at=?,last_error=?,
                    admission=CASE WHEN ?='pending' THEN admission END
               WHERE payment_id=? AND state=? AND attempts=?""",
            (state, retry_at, error, state, payment_id, job["state"], job["attempts"] + 1),
        )


def _delivered(payment_id, buyer_id, action, amount, subscription_days, host_name, plan_id):
    if (
        not payment_id
        or action not in ("new", "extend", "gift")
        or amount <= 0
        or not math.isfinite(amount)
    ):
        return
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _snapshot(conn, payment_id)
        conn.execute(
            """UPDATE raffle_payment_jobs
               SET state=CASE WHEN enabled=1 THEN 'pending' ELSE 'paused' END,
                   buyer_id=?,action=?,amount=?,subscription_days=?,host_name=?,plan_id=?
               WHERE payment_id=? AND state='awaiting'""",
            (buyer_id, action, amount, subscription_days, host_name, plan_id, payment_id),
        )
    _process(payment_id)


async def award_after_payment(
    payment_id,
    buyer_id,
    action,
    amount,
    *,
    subscription_days=None,
    host_name=None,
    plan_id=None,
):
    await asyncio.to_thread(
        _delivered,
        payment_id,
        buyer_id,
        action,
        float(amount),
        subscription_days,
        host_name,
        plan_id,
    )


def record_refund(payment_id, *, actor="system"):
    """Call only after a confirmed refund. Acknowledge once durably queued."""
    if not payment_id:
        return
    with _db() as conn:
        _ensure_jobs(conn)
        conn.execute(
            """INSERT INTO raffle_payment_jobs(payment_id,paid_at,enabled,state,actor)
               VALUES (?,?,0,'refund',?)
               ON CONFLICT(payment_id) DO UPDATE SET
                   state='refund',actor=excluded.actor,attempts=0,retry_at=0,last_error=NULL
               WHERE state NOT IN ('refund','refunded')""",
            (payment_id, int(time.time()), actor),
        )
    _process(payment_id)


def provider_refund(payment_id, provider_key, provider_id):
    """Match API-confirmed reversals to a local, paid provider reference.

    Depending on the channel the ID was saved either at invoicing or only
    on delivery. A different provider ID must not invalidate any tickets.
    """
    if not payment_id or not provider_id:
        return
    methods = {
        "yookassa_payment_id": {"yookassa"},
        "platega_transaction_id": {"platega", "platega crypto"},
        "rollypay_payment_id": {"rollypay"},
    }
    with _db() as conn:
        if not _exists(conn, "pending_transactions"):
            return
        row = conn.execute(
            """SELECT p.metadata AS invoice, t.metadata AS delivery
               FROM pending_transactions p LEFT JOIN transactions t USING(payment_id)
               WHERE p.payment_id=? AND p.status='paid'""",
            (payment_id,),
        ).fetchone()
    if not row:
        return
    invoice = database._tx_meta_dict(row["invoice"])
    delivery = database._tx_meta_dict(row["delivery"])
    method = str(invoice.get("payment_method") or "").strip().lower()
    ids = {str(m[provider_key]) for m in (invoice, delivery) if m.get(provider_key)}
    if method in methods[provider_key] and ids == {provider_id}:
        record_refund(payment_id)
    else:
        logger.warning("Unmatched contest reversal for %s (%s)", payment_id, provider_key)


def retry_pending(*, limit=50):
    """Bounded restart-safe sweep; a broken payment does not starve others."""
    from shop_bot import contests

    with _db() as conn:
        if not _exists(conn, "raffle_payment_jobs"):
            return
        rows = conn.execute(
            """SELECT payment_id FROM raffle_payment_jobs
               WHERE (state='refund' OR (state='pending' AND ?)) AND retry_at<=?
               ORDER BY retry_at,id LIMIT ?""",
            (contests.module_enabled(conn), int(time.time()), limit),
        ).fetchall()
        # If the *queue write* failed after delivery, recover only orders
        # explicitly marked in the paid ledger. TON may have 'paid' before
        # the key exists, so the transaction status alone is not sufficient.
        missed = (
            conn.execute(
                """SELECT t.payment_id,t.user_id,t.amount_rub,t.metadata
               FROM raffle_payment_jobs j JOIN transactions t USING(payment_id)
               WHERE j.state='awaiting' AND t.status='paid'
                 AND CASE WHEN json_valid(t.metadata)
                       THEN json_type(t.metadata,'$.contest_delivery')='object' END
               ORDER BY j.id LIMIT ?""",
                (limit,),
            ).fetchall()
            if _exists(conn, "transactions")
            else []
        )
    for row in missed:
        try:
            meta = json.loads(row["metadata"])
            _delivered(
                row["payment_id"],
                row["user_id"],
                meta["action"],
                row["amount_rub"],
                **meta["contest_delivery"],
            )
        except Exception:
            logger.exception("Raffle reconciliation failed for %s", row["payment_id"])
    for row in rows:
        try:
            _process(row[0])
        except Exception:
            logger.exception("Raffle job failed for %s", row[0])
