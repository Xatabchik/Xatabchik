"""Аналитика и отчёты: метрики ресурсов, выручка, экономика и затраты на серверы.

Модуль выделен из `database.py` без изменения кода функций; единый публичный
API по-прежнему предоставляет фасад `shop_bot.data_manager.database`.
"""
import sqlite3
from datetime import datetime, timezone, timedelta
import logging
import json

__all__ = (
    "insert_resource_metric",
    "get_latest_resource_metric",
    "get_metrics_series",
    "get_admin_stats",
    "get_sales_overview",
    "get_revenue_series",
    "get_trial_key_stats",
    "get_top_buyers",
    "get_coupons_analytics",
    "get_server_cost_entries",
    "create_server_cost_entry",
    "update_server_cost_entry",
    "delete_server_cost_entry",
    "get_economics_summary",
    "get_revenue_forecast",
    "get_broadcast_stats",
    "get_pending_status",
    "update_user_stats",
    "get_total_spent_sum",
    "update_key_status_from_server",
    "get_daily_stats_for_charts",
    "get_reachability_stats",
)


def insert_resource_metric(
    scope: str,
    object_name: str,
    *,
    cpu_percent: float | None = None,
    mem_percent: float | None = None,
    disk_percent: float | None = None,
    load1: float | None = None,
    net_bytes_sent: int | None = None,
    net_bytes_recv: int | None = None,
    raw_json: str | None = None,
) -> int | None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                INSERT INTO resource_metrics (
                    scope, object_name, cpu_percent, mem_percent, disk_percent, load1,
                    net_bytes_sent, net_bytes_recv, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    (scope or '').strip(),
                    (object_name or '').strip(),
                    cpu_percent, mem_percent, disk_percent, load1,
                    net_bytes_sent, net_bytes_recv, raw_json,
                )
            )
            conn.commit()
            return cursor.lastrowid
    except sqlite3.Error as e:
        logging.error("Failed to insert resource metric for %s/%s: %s", scope, object_name, e)
        return None


def get_latest_resource_metric(scope: str, object_name: str) -> dict | None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                '''
                SELECT * FROM resource_metrics
                WHERE scope = ? AND object_name = ?
                ORDER BY created_at DESC
                LIMIT 1
                ''',
                ((scope or '').strip(), (object_name or '').strip())
            )
            row = cursor.fetchone()
            return dict(row) if row else None
    except sqlite3.Error as e:
        logging.error("Failed to get latest resource metric for %s/%s: %s", scope, object_name, e)
        return None


def get_metrics_series(scope: str, object_name: str, *, since_hours: int = 24, limit: int = 500) -> list[dict]:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            


            if since_hours == 1:
                hours_filter = 2
            else:
                hours_filter = max(1, int(since_hours))
            

            cursor.execute(
                f'''
                SELECT created_at, cpu_percent, mem_percent, disk_percent, load1
                FROM resource_metrics
                WHERE scope = ? AND object_name = ?
                  AND created_at >= datetime('now', ?)
                ORDER BY created_at ASC
                LIMIT ?
                ''',
                (
                    (scope or '').strip(),
                    (object_name or '').strip(),
                    f'-{hours_filter} hours',
                    max(10, int(limit)),
                )
            )
            rows = cursor.fetchall() or []
            

            logging.debug(f"get_metrics_series: {scope}/{object_name}, since_hours={since_hours}, found {len(rows)} records")
            
            return [dict(r) for r in rows]
    except sqlite3.Error as e:
        logging.error("Failed to get metrics series for %s/%s: %s", scope, object_name, e)
        return []

def get_admin_stats() -> dict:
    """Общая сводка для панели и бота. Календарные границы — по Москве."""
    stats = {
        "total_users": 0,
        "total_keys": 0,
        "active_keys": 0,
        "total_income": 0.0,
        "total_payments": 0,
        "today_new_users": 0,
        "today_income": 0.0,
        "today_payments": 0,
        "today_issued_keys": 0,
    }
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()

            today = get_msk_time().date().isoformat()
            stats["total_users"], stats["today_new_users"] = cursor.execute(
                "SELECT COUNT(*), COUNT(*) FILTER (WHERE date(registration_date, '+3 hours') = ?) FROM users",
                (today,),
            ).fetchone()
            stats["total_keys"], stats["active_keys"], stats["today_issued_keys"] = cursor.execute(
                """
                SELECT COUNT(*), COUNT(*) FILTER (WHERE datetime(expire_at) > CURRENT_TIMESTAMP),
                       COUNT(*) FILTER (WHERE date(created_at, '+3 hours') = ?)
                FROM vpn_keys
                """, (today,),
            ).fetchone()
            (stats["total_payments"], stats["total_income"],
             stats["today_payments"], stats["today_income"]) = cursor.execute(
                f"""
                SELECT COUNT(*), TOTAL(amount_rub),
                       COUNT(*) FILTER (WHERE {_MSK_DAY_SQL} = :today),
                       TOTAL(amount_rub) FILTER (WHERE {_MSK_DAY_SQL} = :today)
                FROM transactions WHERE {_INCOME_SQL}
                """, {"today": today},
            ).fetchone()
    except sqlite3.Error as e:
        logging.error(f"Failed to get admin stats: {e}")
    return stats


def _calendar_days(days: int) -> list[str]:
    today = get_msk_time().date()
    return [(today - timedelta(days=i)).isoformat() for i in reversed(range(max(1, int(days))))]


def get_sales_overview(days: int = 30) -> dict:
    """Два соседних периода по МСК, каждый длиной days, текущий включает сегодня."""
    days = days if days in (7, 30, 90) else 30
    dates = _calendar_days(max(90, 2 * days))
    periods = {
        "today": (dates[-1], dates[-1]),
        "d7": (dates[-7], dates[-1]),
        "d30": (dates[-30], dates[-1]),
        "d90": (dates[-90], dates[-1]),
        "previous": (dates[-2 * days], dates[-days - 1]),
        "all": (None, None),
    }
    result = {
        key: dict(start=start, end=end, transactions=0, revenue=0.0, unique_payers=0,
                  avg_check=0.0, new_payers=0, repeat_payers=0)
        for key, (start, end) in periods.items()
    }
    current = result["current"] = result[f"d{days}"]
    result["failed_or_pending_by_status"] = {}
    try:
        with sqlite3.connect(DB_FILE) as conn:
            # Первый платёж ищем за всю историю, а повторы считаем внутри окна.
            values = ", ".join("(?, ?, ?)" for _ in periods)
            params = [value for key, bounds in periods.items() for value in (key, *bounds)]
            rows = conn.execute(
                f"""
                WITH periods(name, start, end) AS (VALUES {values}),
                income AS (
                    SELECT user_id, amount_rub, {_MSK_DAY_SQL} AS day,
                           MIN({_MSK_DAY_SQL}) OVER (PARTITION BY user_id) AS first_day
                    FROM transactions WHERE {_INCOME_SQL}
                ), payers AS (
                    SELECT name, user_id, COUNT(*) AS n, TOTAL(amount_rub) AS revenue,
                           first_day BETWEEN start AND end AS is_new
                    FROM income JOIN periods ON start IS NULL OR day BETWEEN start AND end
                    GROUP BY name, user_id
                )
                SELECT name, SUM(n), TOTAL(revenue), COUNT(*), SUM(is_new), SUM(n >= 2)
                FROM payers GROUP BY name
                """, params,
            )
            for key, count, revenue, payers, new, repeat in rows:
                result[key].update(transactions=count, revenue=revenue, unique_payers=payers,
                                   avg_check=revenue / count, new_payers=new or 0, repeat_payers=repeat)
            result["failed_or_pending_by_status"] = dict(conn.execute(
                f"""
                SELECT lower(trim(status)) AS state, COUNT(*)
                FROM transactions
                WHERE {_EXTERNAL_TX_SQL} AND NOT ({_ANALYTICS_SUCCESS_SQL})
                  AND {_MSK_DAY_SQL} BETWEEN ? AND ?
                GROUP BY state ORDER BY COUNT(*) DESC
                """, (current["start"], current["end"]),
            ))
    except sqlite3.Error as e:
        logging.error("Failed to get sales overview: %s", e)
    result["pending_payments"] = result["failed_or_pending_by_status"].get("pending", 0)
    result["new_payers_30d"] = result["d30"]["new_payers"]
    result["total_payers"] = result["all"]["unique_payers"]
    result["repeat_payers"] = result["all"]["repeat_payers"]
    return result


def get_revenue_series(days: int = 30) -> dict:
    """Непрерывный ряд поступлений с нулями во все дни без оплат."""
    dates = _calendar_days(days)
    series = {"revenue": dict.fromkeys(dates, 0.0), "transactions": dict.fromkeys(dates, 0)}
    try:
        with sqlite3.connect(DB_FILE) as conn:
            for day, revenue, count in conn.execute(
                f"""
                SELECT {_MSK_DAY_SQL} AS day, TOTAL(amount_rub), COUNT(*)
                FROM transactions WHERE {_INCOME_SQL} AND {_MSK_DAY_SQL} BETWEEN ? AND ?
                GROUP BY day
                """, (dates[0], dates[-1]),
            ):
                series["revenue"][day] = revenue
                series["transactions"][day] = count
    except sqlite3.Error as e:
        logging.error("Failed to get revenue series: %s", e)
    return series


def get_trial_key_stats() -> dict:
    """Метрики по триальным ключам и их продлениям.

    - active_trial_users: пользователи с ключом tag='trial' и expire_at в будущем
    - total_trial_used: users.trial_used = 1
    - extended_trial_*: способ первого успешного продления самого раннего
      сохранившегося ключа у пользователя с trial_used = 1.

    Важно: при продлении key_id НЕ меняется (UPDATE vpn_keys), но tag
    перезаписывается на 'paid' (см. process_successful_payment в bot/handlers.py),
    поэтому нельзя фильтровать текущий tag='trial' для продлений — используем
    связку «первый ключ пользователя» + trial_used только как оценку.
    """
    result = {
        "active_trial_users": 0,
        "total_trial_used": 0,
        "extended_trial_real_money": 0,
        "extended_trial_via_referral_balance": 0,
        "extended_trial_via_balance": 0,
    }
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()

            cursor.execute(
                """
                SELECT COUNT(DISTINCT user_id)
                FROM vpn_keys
                WHERE LOWER(COALESCE(tag, '')) = 'trial'
                  AND expire_at IS NOT NULL
                  AND datetime(expire_at) > CURRENT_TIMESTAMP
                """
            )
            result["active_trial_users"] = int((cursor.fetchone() or [0])[0] or 0)

            cursor.execute("SELECT COUNT(*) FROM users WHERE trial_used = 1")
            result["total_trial_used"] = int((cursor.fetchone() or [0])[0] or 0)

            # Исторические metadata могут не быть JSON. Более поздние продления
            # не должны повторно засчитать переход по другому способу оплаты.
            cursor.execute(
                f"""
                WITH keys AS (
                    SELECT k.user_id, k.key_id, k.created_at,
                           ROW_NUMBER() OVER (PARTITION BY k.user_id ORDER BY datetime(k.created_at), k.key_id) AS seq
                    FROM vpn_keys k JOIN users u ON u.telegram_id = k.user_id
                    WHERE u.trial_used = 1
                ), extensions AS (
                    SELECT {_income_sql("t")} AS external, lower(trim(t.payment_method)) AS method,
                           ROW_NUMBER() OVER (
                               PARTITION BY t.user_id ORDER BY datetime(t.created_date), t.transaction_id
                           ) AS seq
                    FROM transactions t JOIN keys k ON k.user_id = t.user_id AND k.seq = 1
                    WHERE {_ANALYTICS_SUCCESS_SQL} AND t.amount_rub > 0
                      AND datetime(t.created_date) >= datetime(k.created_at)
                      AND CASE WHEN json_valid(t.metadata) THEN
                          json_extract(t.metadata, '$.action') = 'extend'
                          AND json_extract(t.metadata, '$.key_id') = k.key_id END
                )
                SELECT COUNT(*) FILTER (WHERE external),
                       COUNT(*) FILTER (WHERE method IN ('referralbalance','referral_balance')),
                       COUNT(*) FILTER (WHERE method = 'balance')
                FROM extensions WHERE seq = 1
                """
            )
            (result["extended_trial_real_money"], result["extended_trial_via_referral_balance"],
             result["extended_trial_via_balance"]) = cursor.fetchone()
    except sqlite3.Error as e:
        logging.error(f"Failed to get trial key stats: {e}")
    return result


def get_top_buyers(limit: int = 10, days: int | None = None) -> list[dict]:
    """Топ плательщиков по внешним поступлениям за период."""
    result: list[dict] = []
    today = get_msk_time().date()
    start = (today - timedelta(days=days - 1)).isoformat() if days else None
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                f"""
                SELECT
                    t.user_id,
                    u.username,
                    COUNT(*) AS successful_tx,
                    TOTAL(t.amount_rub) AS revenue,
                    AVG(t.amount_rub) AS avg_check
                FROM transactions t
                LEFT JOIN users u ON u.telegram_id = t.user_id
                WHERE {_income_sql("t")}
                  AND (:start IS NULL OR {_MSK_DAY_SQL} BETWEEN :start AND :today)
                GROUP BY t.user_id
                ORDER BY revenue DESC, t.user_id
                LIMIT :limit
                """,
                {"start": start, "today": today.isoformat(), "limit": max(1, int(limit))},
            )
            result = [dict(row) for row in cursor]
    except sqlite3.Error as e:
        logging.error(f"Failed to get top buyers: {e}")
    return result


def get_coupons_analytics() -> list[dict]:
    """Аналитика купонов/промокодов (Этап 6.3) поверх существующих таблиц
    promo_codes / promo_code_usages — без создания новой системы купонов."""
    result: list[dict] = []
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM promo_codes ORDER BY created_at DESC")
            codes = [dict(r) for r in cursor.fetchall()]

            cursor.execute(
                """
                SELECT code, COUNT(*) AS uses, COALESCE(SUM(applied_amount), 0) AS discount_sum
                FROM promo_code_usages
                GROUP BY code
                """
            )
            usage_map = {row["code"]: dict(row) for row in cursor.fetchall()}

            # Выручка по купону: сопоставляем order_id использования с payment_id транзакции,
            # при отсутствии совпадения по order_id пробуем найти по user_id+ближайшему времени.
            cursor.execute(
                f"""
                SELECT payment_id, user_id, amount_rub, created_date
                FROM transactions
                WHERE {_SUCCESS_TX_SQL} AND {_NON_BALANCE_SQL}
                """
            )
            tx_by_payment_id = {}
            tx_by_user: dict[int, list] = {}
            for payment_id, user_id, amount_rub, created_date in cursor.fetchall() or []:
                if payment_id:
                    tx_by_payment_id[payment_id] = float(amount_rub or 0.0)
                tx_by_user.setdefault(user_id, []).append(float(amount_rub or 0.0))

            cursor.execute("SELECT code, order_id, user_id FROM promo_code_usages")
            revenue_by_code: dict[str, float] = {}
            for code, order_id, user_id in cursor.fetchall() or []:
                amount = None
                if order_id and order_id in tx_by_payment_id:
                    amount = tx_by_payment_id[order_id]
                elif user_id in tx_by_user and tx_by_user[user_id]:
                    amount = tx_by_user[user_id][0]
                if amount is not None:
                    revenue_by_code[code] = revenue_by_code.get(code, 0.0) + amount

            for c in codes:
                code = c["code"]
                usage = usage_map.get(code, {"uses": 0, "discount_sum": 0.0})
                uses = int(usage.get("uses") or 0)
                limit_total = c.get("usage_limit_total")
                c["uses"] = uses
                c["discount_sum"] = float(usage.get("discount_sum") or 0.0)
                c["revenue"] = float(revenue_by_code.get(code, 0.0))
                c["usage_conversion_pct"] = (uses / limit_total * 100.0) if limit_total else None
                try:
                    c["is_expired"] = bool(c.get("valid_until")) and str(c["valid_until"]) < _now_str()
                except Exception:
                    c["is_expired"] = False
                c["days_left"] = None
                if c.get("valid_until") and not c["is_expired"]:
                    try:
                        vu_raw = str(c["valid_until"])
                        vu_dt = datetime.fromisoformat(vu_raw.replace(" ", "T")) if "T" not in vu_raw else datetime.fromisoformat(vu_raw)
                        delta = vu_dt - datetime.now()
                        c["days_left"] = max(0, delta.days + (1 if delta.seconds > 0 else 0))
                    except Exception:
                        c["days_left"] = None
                c["targeting_plans_label"] = _promo_plans_label(c.get("applicable_plan_ids"))
                c["targeting_segment_label"] = _promo_segment_label(c.get("segment_type"), c.get("segment_value"))
                result.append(c)

            result.sort(key=lambda c: c["revenue"], reverse=True)
    except sqlite3.Error as e:
        logging.error(f"Failed to get coupons analytics: {e}")
    return result


def get_server_cost_entries(*, only_active: bool = False) -> list[dict]:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            query = "SELECT * FROM server_cost_entries"
            if only_active:
                query += " WHERE status = 'active'"
            query += " ORDER BY created_at DESC"
            cursor.execute(query)
            return [dict(r) for r in cursor.fetchall()]
    except sqlite3.Error as e:
        logging.error(f"Failed to get server cost entries: {e}")
        return []


def create_server_cost_entry(
    server_label: str,
    *,
    linked_host_name: str | None = None,
    provider: str | None = None,
    location: str | None = None,
    monthly_cost: float = 0.0,
    currency: str = "RUB",
    status: str = "active",
    started_at=None,
    ended_at=None,
    comment: str | None = None,
) -> int | None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO server_cost_entries
                    (server_label, linked_host_name, provider, location, monthly_cost, currency, status, started_at, ended_at, comment)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (server_label or "").strip(),
                    (linked_host_name or None),
                    (provider or None),
                    (location or None),
                    float(monthly_cost or 0.0),
                    (currency or "RUB").strip() or "RUB",
                    (status or "active").strip() or "active",
                    started_at,
                    ended_at,
                    (comment or None),
                ),
            )
            conn.commit()
            return cursor.lastrowid
    except sqlite3.Error as e:
        logging.error(f"Failed to create server cost entry: {e}")
        return None


def update_server_cost_entry(entry_id: int, **fields) -> bool:
    allowed = {
        "server_label", "linked_host_name", "provider", "location",
        "monthly_cost", "currency", "status", "started_at", "ended_at", "comment",
    }
    sets, params = [], []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k} = ?")
            params.append(v)
    if not sets:
        return False
    sets.append("updated_at = CURRENT_TIMESTAMP")
    params.append(int(entry_id))
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(f"UPDATE server_cost_entries SET {', '.join(sets)} WHERE id = ?", params)
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error(f"Failed to update server cost entry {entry_id}: {e}")
        return False


def delete_server_cost_entry(entry_id: int) -> bool:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM server_cost_entries WHERE id = ?", (int(entry_id),))
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error(f"Failed to delete server cost entry {entry_id}: {e}")
        return False


def get_economics_summary() -> dict:
    """Приблизительная экономика (Этап 7.3): расходы по провайдеру/локации,
    итог расходов, сопоставление с выручкой за 30 дней (без точной unit-экономики)."""
    result = {
        "total_monthly_cost_by_currency": {},
        "by_provider": [],
        "by_location": [],
        "revenue_30d": 0.0,
        "gross_profit_estimate_by_currency": {},
    }
    try:
        entries = get_server_cost_entries(only_active=True)
        by_provider: dict[str, float] = {}
        by_location: dict[str, float] = {}
        by_currency: dict[str, float] = {}
        for e in entries:
            cost = float(e.get("monthly_cost") or 0.0)
            currency = e.get("currency") or "RUB"
            provider = e.get("provider") or "N/A"
            location = e.get("location") or "N/A"
            by_provider[provider] = by_provider.get(provider, 0.0) + cost
            by_location[location] = by_location.get(location, 0.0) + cost
            by_currency[currency] = by_currency.get(currency, 0.0) + cost

        result["total_monthly_cost_by_currency"] = by_currency
        result["by_provider"] = [{"provider": k, "monthly_cost": v} for k, v in sorted(by_provider.items(), key=lambda x: -x[1])]
        result["by_location"] = [{"location": k, "monthly_cost": v} for k, v in sorted(by_location.items(), key=lambda x: -x[1])]

        overview = get_sales_overview()
        revenue_30d = float((overview.get("d30") or {}).get("revenue") or 0.0)
        result["revenue_30d"] = revenue_30d
        # Оценка маржи только для RUB (основная валюта проекта), остальные валюты — только расходы без сопоставления.
        rub_cost = by_currency.get("RUB", 0.0)
        result["gross_profit_estimate_by_currency"]["RUB"] = revenue_30d - rub_cost
    except Exception as e:
        logging.error(f"Failed to get economics summary: {e}")
    return result


def get_revenue_forecast() -> dict:
    """Факт месяца с сегодняшним днём + оценка только будущих полных дней."""
    from calendar import monthrange

    today = get_msk_time().date()
    days_left = monthrange(today.year, today.month)[1] - today.day
    result = {
        "daily_avg_revenue_7d": 0.0,
        "daily_avg_transactions_7d": 0.0,
        "revenue_so_far_this_month": 0.0,
        "transactions_so_far_this_month": 0,
        "days_left_in_month": days_left,
        "forecast_revenue_month_end": 0.0,
        "forecast_transactions_month_end": 0,
    }
    try:
        with sqlite3.connect(DB_FILE) as conn:
            rev7, cnt7, rev_month, cnt_month = conn.execute(
                f"""
                SELECT TOTAL(amount_rub) FILTER (WHERE day >= :week AND day < :today),
                       COUNT(*) FILTER (WHERE day >= :week AND day < :today),
                       TOTAL(amount_rub) FILTER (WHERE day >= :month),
                       COUNT(*) FILTER (WHERE day >= :month)
                FROM (SELECT amount_rub, {_MSK_DAY_SQL} AS day FROM transactions WHERE {_INCOME_SQL})
                WHERE day BETWEEN min(:month, :week) AND :today
                """,
                {"week": (today - timedelta(days=7)).isoformat(),
                 "month": today.replace(day=1).isoformat(), "today": today.isoformat()},
            ).fetchone()
            result.update(
                daily_avg_revenue_7d=rev7 / 7,
                daily_avg_transactions_7d=cnt7 / 7,
                revenue_so_far_this_month=rev_month,
                transactions_so_far_this_month=cnt_month,
                forecast_revenue_month_end=rev_month + rev7 / 7 * days_left,
                forecast_transactions_month_end=cnt_month + round(cnt7 / 7 * days_left),
            )
    except sqlite3.Error as e:
        logging.error("Failed to get revenue forecast: %s", e)
    return result


def get_broadcast_stats(campaign_id: int) -> dict:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*), MAX(sent_at) FROM broadcast_sends WHERE campaign_id = ?", (int(campaign_id),))
            row = cursor.fetchone()
            return {"total_sends": int(row[0] or 0), "last_sent_at": row[1]}
    except sqlite3.Error as e:
        logging.error("Failed to get broadcast stats for campaign %s: %s", campaign_id, e)
        return {"total_sends": 0, "last_sent_at": None}


def get_pending_status(payment_id: str) -> str | None:
    """Return status of pending transaction: 'pending', 'paid', or None if not found."""
    pid = (payment_id or "").strip()
    if not pid:
        return None

    def _work():
        with _connect_pending_db() as conn:
            cursor = conn.cursor()
            _ensure_pending_tables(cursor)
            cursor.execute("SELECT status FROM pending_transactions WHERE payment_id = ?", (pid,))
            row = cursor.fetchone()
            if not row:
                return None
            return (row[0] or "").strip() or None

    try:
        return _retry_sqlite(_work)
    except sqlite3.Error as e:
        logging.error(f"Failed to get status for pending {pid}: {e}")
        return None

def update_user_stats(telegram_id: int, amount_spent: float, months_purchased: int):
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE users SET total_spent = total_spent + ?, total_months = total_months + ? WHERE telegram_id = ?", (amount_spent, months_purchased, telegram_id))
            conn.commit()
    except sqlite3.Error as e:
        logging.error(f"Failed to update user stats for {telegram_id}: {e}")

def get_total_spent_sum() -> float:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            return conn.execute(f"SELECT TOTAL(amount_rub) FROM transactions WHERE {_INCOME_SQL}").fetchone()[0]
    except sqlite3.Error as e:
        logging.error("Failed to get total spent sum: %s", e)
        return 0.0


def update_key_status_from_server(key_email: str, client_data) -> bool:
    try:
        normalized_email = _normalize_email(key_email) or key_email.strip()
        existing = get_key_by_email(normalized_email)
        if client_data:
            if isinstance(client_data, dict):
                remote_uuid = client_data.get('uuid') or client_data.get('id')
                expire_value = client_data.get('expireAt') or client_data.get('expiryDate')
                subscription_url = client_data.get('subscriptionUrl') or client_data.get('subscription_url')
                expiry_ms = None
                if expire_value:
                    try:
                        remote_dt = datetime.fromisoformat(str(expire_value).replace('Z', '+00:00'))
                        expiry_ms = int(remote_dt.timestamp() * 1000)
                    except Exception:
                        expiry_ms = None
            else:
                remote_uuid = getattr(client_data, 'id', None) or getattr(client_data, 'uuid', None)
                expiry_ms = getattr(client_data, 'expiry_time', None)
                subscription_url = getattr(client_data, 'subscription_url', None)
            if not existing:
                return False
            return update_key_fields(
                existing['key_id'],
                remnawave_user_uuid=remote_uuid,
                expire_at_ms=expiry_ms,
                subscription_url=subscription_url,
                missing_from_server_at=None,
            )
        if existing:
            # Не удаляем ключ сразу, т.к. временные сбои Remnawave/пагинация
            # могут приводить к ложному отсутствию ключа в списке пользователей.
            # Вместо этого помечаем время, когда ключ последний раз не был найден на сервере.
            return update_key_fields(
                existing["key_id"],
                missing_from_server_at=_now_str(),
            )
        return True
    except sqlite3.Error as e:
        logging.error("Failed to update key status for %s: %s", key_email, e)
        return False


def get_daily_stats_for_charts(days: int = 30) -> dict:
    dates = _calendar_days(days)
    stats = {"users": dict.fromkeys(dates, 0), "keys": dict.fromkeys(dates, 0)}
    try:
        with sqlite3.connect(DB_FILE) as conn:
            for key, table, field in (("users", "users", "registration_date"), ("keys", "vpn_keys", "created_at")):
                stats[key].update(conn.execute(
                    f"""
                    SELECT date({field}, '+3 hours') AS day, COUNT(*) FROM {table}
                    WHERE date({field}, '+3 hours') BETWEEN ? AND ?
                    GROUP BY day
                    """, (dates[0], dates[-1]),
                ))
    except sqlite3.Error as e:
        logging.error("Failed to get daily stats for charts: %s", e)
    return stats


def get_reachability_stats() -> dict:
    """Статистика по доступности пользователей в Telegram: сколько всего
    пользователей, сколько реально доступны (не забанены и не недоступны),
    сколько заблокировали бота, сколько деактивировали аккаунт."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT
                    COUNT(*),
                    SUM(CASE WHEN is_banned = 1 THEN 1 ELSE 0 END),
                    SUM(CASE WHEN is_unreachable = 1 AND unreachable_reason = 'blocked' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN is_unreachable = 1 AND unreachable_reason = 'deactivated' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN (is_unreachable IS NULL OR is_unreachable = 0) AND is_banned = 0 THEN 1 ELSE 0 END)
                FROM users
                """
            )
            row = cursor.fetchone()
            total, banned, blocked_bot, deactivated, reachable = row if row else (0, 0, 0, 0, 0)
            return {
                "total": int(total or 0),
                "banned": int(banned or 0),
                "blocked_bot": int(blocked_bot or 0),
                "deactivated": int(deactivated or 0),
                "reachable": int(reachable or 0),
            }
    except sqlite3.Error as e:
        logging.error(f"Failed to get reachability stats: {e}")
        return {"total": 0, "banned": 0, "blocked_bot": 0, "deactivated": 0, "reachable": 0}
