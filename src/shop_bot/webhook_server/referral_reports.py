"""Read-only referral reports for the panel. Database timestamps are UTC."""

import sqlite3
from contextlib import closing

from shop_bot.data_manager import database
from shop_bot.data_manager.referral_periods import ACTIVE_SQL, unverified_count


PAGE_SIZE = 40


def _rows(sql, params):
    with closing(sqlite3.connect(database.DB_FILE)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, params)]


def _page(sql, params, page):
    rows = _rows(
        sql + " LIMIT :limit OFFSET :offset",
        {**params, "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE},
    )
    return {"rows": rows[:PAGE_SIZE], "has_next": len(rows) > PAGE_SIZE, "page": page}


def _partners_cte(config, query=""):
    # Bind the same ladder shown on this page, even if another admin publishes
    # a new revision mid-request. Only use persisted levels in tiered mode.
    params = {
        "tiered": config["mode"] == "tiered",
        "grace": config["grace_days"],
        "q": query.lstrip("@"),
    }
    values = []
    for i, level in enumerate(config["levels"]):
        values.append(f"(:id{i}, :threshold{i})")
        params[f"id{i}"] = level["id"]
        params[f"threshold{i}"] = level["threshold"]
    ladder = "VALUES " + ", ".join(values) if values else "SELECT NULL, NULL WHERE 0"
    return f"""
        WITH active AS ({ACTIVE_SQL}),
        levels(id, threshold) AS ({ladder}),
        invites AS (
            SELECT u.referred_by, COUNT(*) AS total_count, COUNT(a.user_id) AS active_count
            FROM users u LEFT JOIN active a ON a.user_id = u.telegram_id
            WHERE u.referred_by IS NOT NULL AND u.referred_by != u.telegram_id
            GROUP BY u.referred_by
        ),
        paid AS (
            SELECT user_id, SUM(amount) AS withdrawn FROM referral_withdrawal_requests
            WHERE status = 'paid' GROUP BY user_id
        ),
        rewards AS (
            SELECT referrer_id, SUM(amount) AS earned_month FROM referral_rewards
            WHERE created_at >= datetime('now', '+3 hours', 'start of month', '-3 hours')
            GROUP BY referrer_id
        ),
        partners AS (
            SELECT u.telegram_id AS user_id, u.username,
                   COALESCE(i.total_count, 0) AS total_count,
                   COALESCE(i.active_count, 0) AS active_count,
                   COALESCE(u.referral_balance_all, 0) AS earned,
                   COALESCE(u.referral_balance, 0) AS available,
                   COALESCE(p.withdrawn, 0) AS withdrawn,
                   COALESCE(r.earned_month, 0) AS earned_month,
                   s.override_percent,
                   CASE WHEN :tiered THEN datetime(s.below_since, '+' || :grace || ' days') END AS grace_until,
                   COALESCE(saved.id, (
                       SELECT id FROM levels WHERE threshold <= COALESCE(i.active_count, 0)
                       ORDER BY threshold DESC LIMIT 1
                   )) AS level_id
            FROM users u
            LEFT JOIN invites i ON i.referred_by = u.telegram_id
            LEFT JOIN referral_tier_state s ON s.user_id = u.telegram_id
            LEFT JOIN levels saved ON :tiered AND saved.id = s.level_id
            LEFT JOIN paid p ON p.user_id = u.telegram_id
            LEFT JOIN rewards r ON r.referrer_id = u.telegram_id
            WHERE (:q = '' AND (
                i.total_count > 0 OR s.user_id IS NOT NULL OR u.referral_balance_all > 0
                OR u.referral_balance > 0 OR p.withdrawn > 0 OR r.earned_month > 0
            )) OR (:q <> '' AND (
                CAST(u.telegram_id AS TEXT) = :q OR instr(lower(u.username), lower(:q)) > 0
            ))
        )
    """, params


def preview(config, levels):
    """Compare stored and projected distribution without changing any tier state."""
    sql, params = _partners_cte(config)
    counts = _rows(
        sql + """SELECT level_id, active_count, COUNT(*) AS partners,
                 SUM(override_percent IS NOT NULL) AS overrides
                 FROM partners GROUP BY level_id, active_count""",
        params,
    )
    existing = {r["id"]: r for r in config["levels"]}
    projected = [
        {"old": existing.pop(row["id"], None), "new": row, "partners": 0, "overrides": 0}
        for row in levels
    ]
    current = {}
    for group in counts:
        key = group["level_id"]
        current[key] = current.get(key, 0) + group["partners"]
        target = next(r for r in reversed(projected) if r["new"]["threshold"] <= group["active_count"])
        target["partners"] += group["partners"]
        target["overrides"] += group["overrides"]
    for previous in existing.values():
        projected.append({"old": previous, "new": None, "partners": 0, "overrides": 0})
    for row in projected:
        row["before"] = current.get(row["old"]["id"], 0) if row["old"] else 0
    with closing(sqlite3.connect(database.DB_FILE)) as conn:
        return {"changes": projected, "unverified": unverified_count(conn)}


def partners(config, page, query, level_id, status, sort):
    sql, params = _partners_cte(config, query)
    filters = {
        "override": "override_percent IS NOT NULL",
        "grace": "grace_until IS NOT NULL",
        "active": "active_count > 0",
        "inactive": "active_count = 0",
    }
    order = {
        "earned": "earned DESC",
        "month": "earned_month DESC",
        "total": "total_count DESC",
        "grace": "grace_until IS NULL, grace_until",
    }
    sql += "SELECT * FROM partners WHERE (:level IS NULL OR level_id = :level)"
    if status in filters:
        sql += " AND " + filters[status]
    sql += " ORDER BY " + order.get(sort, "active_count DESC") + ", user_id"
    return _page(sql, {**params, "level": level_id}, page)


def history(user_id, page):
    return _page(
        """SELECT * FROM referral_tier_events WHERE user_id = :user_id
           ORDER BY created_at DESC, id DESC""",
        {"user_id": user_id},
        page,
    )


def ledger(page, partner, invitee, payment, kind, start, end):
    clauses = []
    params = {}
    for column, value in (
        ("referrer_id", partner), ("invitee_id", invitee),
        ("payment_id", payment), ("kind", kind),
    ):
        if value:
            clauses.append(f"r.{column} = :{column}")
            params[column] = value
    if start:
        clauses.append("r.created_at >= datetime(:start, '-3 hours')")
        params["start"] = start
    if end:
        clauses.append("r.created_at < datetime(:end, '+1 day', '-3 hours')")
        params["end"] = end
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    return _page(
        """SELECT r.*, u.username FROM referral_rewards r
           LEFT JOIN users u ON u.telegram_id = r.referrer_id"""
        + where + " ORDER BY r.created_at DESC, r.payment_id, r.kind",
        params,
        page,
    )


def analytics(config, period):
    sql, params = _partners_cte(config)
    groups = _rows(
        sql + """
        SELECT level_id, COUNT(*) AS partners, SUM(active_count) AS active,
               SUM(total_count) AS invited, SUM(override_percent IS NOT NULL) AS overrides,
               SUM(grace_until IS NOT NULL) AS grace, SUM(earned) AS earned,
               SUM(available) AS available, SUM(earned_month) AS month, SUM(withdrawn) AS withdrawn
        FROM partners GROUP BY level_id ORDER BY active DESC
        """,
        params,
    )
    # Count cash once (top-ups, not purchases made from that balance).
    # Aggregate independently: a transaction can have zero or multiple reward rows.
    ranking = _rows(
        """WITH flows AS (
            SELECT u.referred_by AS user_id, SUM(t.amount_rub) AS revenue, 0 AS reward
            FROM transactions t JOIN users u ON u.telegram_id = t.user_id
            WHERE u.referred_by IS NOT NULL AND u.referred_by != u.telegram_id
              AND t.status IN ('paid', 'success', 'succeeded') AND t.amount_rub > 0
              AND lower(trim(COALESCE(t.payment_method, ''))) NOT IN (
                  '', 'unknown', 'balance', 'referralbalance', 'referral_balance', 'referral_payout',
                  'referral_transfer', 'referraltransfer', 'trial', 'admin', 'gift', 'promo', 'free')
              AND (:start = '' OR t.created_date >= datetime(:start, '-3 hours'))
              AND (:end = '' OR t.created_date < datetime(:end, '+1 day', '-3 hours'))
            GROUP BY u.referred_by
            UNION ALL
            SELECT referrer_id, 0, SUM(amount) FROM referral_rewards
            WHERE (:start = '' OR created_at >= datetime(:start, '-3 hours'))
              AND (:end = '' OR created_at < datetime(:end, '+1 day', '-3 hours'))
            GROUP BY referrer_id
        ), stats AS (
            SELECT user_id, SUM(revenue) AS revenue, SUM(reward) AS reward
            FROM flows GROUP BY user_id
        )
        SELECT s.*, u.username, SUM(revenue) OVER () AS total_revenue, SUM(reward) OVER () AS total_reward
        FROM stats s LEFT JOIN users u ON u.telegram_id = s.user_id
        ORDER BY revenue - reward DESC, s.user_id LIMIT 20""",
        period,
    )
    return {
        "groups": groups, "ranking": ranking,
        "revenue": ranking[0]["total_revenue"] if ranking else 0,
        "reward": ranking[0]["total_reward"] if ranking else 0,
    }
