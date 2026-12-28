"""Рассылки: кампании, выборка получателей и учёт отправок.

Модуль выделен из `database.py` без изменения кода функций; единый публичный
API по-прежнему предоставляет фасад `shop_bot.data_manager.database`.
"""
import json
import sqlite3
import logging

__all__ = (
    "create_broadcast_campaign",
    "get_broadcast_campaigns",
    "get_broadcast_campaign",
    "update_broadcast_campaign",
    "toggle_broadcast_campaign",
    "delete_broadcast_campaign",
    "get_inactive_subscribers",
    "list_broadcast_audience",
    "broadcast_campaign_finished",
    "broadcast_audience_label",
    "normalize_broadcast_targeting",
    "record_broadcast_sends",
    "mark_broadcast_run",
    "add_cabinet_notification",
    "list_cabinet_notifications",
)


def _ensure_cabinet_notifications(cursor) -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS cabinet_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_cabinet_notifications_user ON cabinet_notifications (user_id, created_at)"
    )


def add_cabinet_notification(user_id: int, title: str, message: str) -> int | None:
    """Сохранить уведомление кабинета. Возвращает id или None."""
    text = str(message or "").strip()
    heading = str(title or "").strip() or "Уведомление"
    if not text:
        return None
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            _ensure_cabinet_notifications(cursor)
            cursor.execute(
                """
                INSERT INTO cabinet_notifications (user_id, title, message)
                VALUES (?, ?, ?)
                """,
                (int(user_id), heading, text),
            )
            conn.commit()
            return int(cursor.lastrowid)
    except sqlite3.Error as e:
        logging.error("Failed to add cabinet notification for %s: %s", user_id, e)
        return None


def list_cabinet_notifications(user_id: int, limit: int = 30) -> list[dict]:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            _ensure_cabinet_notifications(cursor)
            cursor.execute(
                """
                SELECT id, title, message, created_at
                FROM cabinet_notifications
                WHERE user_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (int(user_id), max(1, int(limit))),
            )
            return [dict(row) for row in cursor.fetchall()]
    except sqlite3.Error as e:
        logging.error("Failed to list cabinet notifications for %s: %s", user_id, e)
        return []


def _json_text_list(raw) -> list[str]:
    if isinstance(raw, (list, tuple)):
        values = raw
    else:
        try:
            values = json.loads(raw or "[]")
        except (TypeError, ValueError):
            values = []
    result = []
    for item in values or []:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _json_int_list(raw) -> list[int]:
    result = []
    for item in _json_text_list(raw):
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number > 0 and number not in result:
            result.append(number)
    return result


def _key_plan_id(description) -> int | None:
    if not isinstance(description, str) or not description.strip().startswith("{"):
        return None
    try:
        meta = json.loads(description)
    except (TypeError, ValueError):
        return None
    if not isinstance(meta, dict) or meta.get("plan_id") in (None, "", "None"):
        return None
    try:
        plan_id = int(meta.get("plan_id"))
    except (TypeError, ValueError):
        return None
    return plan_id if plan_id > 0 else None


def _ensure_broadcast_targeting_columns(cursor) -> None:
    cursor.execute("PRAGMA table_info(broadcast_campaigns)")
    columns = {row[1] for row in cursor.fetchall()}
    additions = {
        "spend_compare": "TEXT",
        "spend_amount": "REAL",
        "filter_hosts": "TEXT",
        "filter_plans": "TEXT",
        "no_repeat": "INTEGER DEFAULT 0",
        "target_mode": "TEXT",
        "plan_ids": "TEXT",
        "spend_min_rub": "REAL",
        "spend_max_rub": "REAL",
        "schedule_mode": "TEXT",
        "status": "TEXT",
    }
    for column, definition in additions.items():
        if column not in columns:
            cursor.execute(
                f"ALTER TABLE broadcast_campaigns ADD COLUMN {column} {definition}"
            )


def normalize_broadcast_targeting(
    target_segment: str = "inactive",
    *,
    spend_compare: str = "",
    spend_amount=None,
    filter_hosts=None,
    filter_plans=None,
    no_repeat=False,
) -> dict:
    segment = str(target_segment or "inactive").strip()
    if segment not in {"all", "inactive"}:
        segment = "inactive"
    compare = str(spend_compare or "").strip()
    if compare not in {"", "gt", "lt"}:
        raise ValueError("Укажите, тратят больше или меньше выбранной суммы.")
    amount = None
    if compare:
        try:
            amount = float(spend_amount)
        except (TypeError, ValueError):
            raise ValueError("Укажите сумму трат.")
        if amount < 0:
            raise ValueError("Сумма трат не может быть отрицательной.")
    hosts = _json_text_list(filter_hosts)
    plans = _json_int_list(filter_plans)
    return {
        "target_segment": segment,
        "spend_compare": compare,
        "spend_amount": amount,
        "filter_hosts": json.dumps(hosts, ensure_ascii=False),
        "filter_plans": json.dumps(plans),
        "no_repeat": 1 if no_repeat else 0,
    }


def broadcast_audience_label(campaign: dict) -> str:
    parts = [
        "Все пользователи"
        if (campaign or {}).get("target_segment") == "all"
        else "Без активной подписки"
    ]
    compare = str((campaign or {}).get("spend_compare") or "")
    amount = (campaign or {}).get("spend_amount")
    if compare == "gt" and amount is not None:
        parts.append(f"потратили больше {amount:g} ₽")
    elif compare == "lt" and amount is not None:
        parts.append(f"потратили меньше {amount:g} ₽")
    hosts = _json_text_list((campaign or {}).get("filter_hosts"))
    plans = _json_int_list((campaign or {}).get("filter_plans"))
    if hosts or plans:
        parts.append("выбранные хосты и тарифы")
    if (campaign or {}).get("no_repeat"):
        parts.append("без повторов")
    return ", ".join(parts)


# =============================
# Рассылки
# =============================

def create_broadcast_campaign(
    name: str,
    text_html: str,
    interval_hours: int = 72,
    target_segment: str = "inactive",
    *,
    spend_compare: str = "",
    spend_amount=None,
    filter_hosts=None,
    filter_plans=None,
    no_repeat=False,
) -> int | None:
    targeting = normalize_broadcast_targeting(
        target_segment,
        spend_compare=spend_compare,
        spend_amount=spend_amount,
        filter_hosts=filter_hosts,
        filter_plans=filter_plans,
        no_repeat=no_repeat,
    )
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            _ensure_broadcast_targeting_columns(cursor)
            cursor.execute(
                """INSERT INTO broadcast_campaigns (
                       name, text_html, interval_hours, target_segment,
                       spend_compare, spend_amount, filter_hosts, filter_plans, no_repeat
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    name.strip(),
                    text_html.strip(),
                    int(interval_hours),
                    targeting["target_segment"],
                    targeting["spend_compare"],
                    targeting["spend_amount"],
                    targeting["filter_hosts"],
                    targeting["filter_plans"],
                    targeting["no_repeat"],
                ),
            )
            conn.commit()
            return cursor.lastrowid
    except sqlite3.Error as e:
        logging.error("Failed to create broadcast campaign: %s", e)
        return None


def get_broadcast_campaigns() -> list[dict]:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            _ensure_broadcast_targeting_columns(cursor)
            conn.commit()
            cursor.execute("SELECT * FROM broadcast_campaigns ORDER BY created_at DESC")
            return [dict(r) for r in cursor.fetchall()]
    except sqlite3.Error as e:
        logging.error("Failed to get broadcast campaigns: %s", e)
        return []


def get_broadcast_campaign(campaign_id: int) -> dict | None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            _ensure_broadcast_targeting_columns(cursor)
            conn.commit()
            cursor.execute("SELECT * FROM broadcast_campaigns WHERE id = ?", (int(campaign_id),))
            row = cursor.fetchone()
            return dict(row) if row else None
    except sqlite3.Error as e:
        logging.error("Failed to get broadcast campaign %s: %s", campaign_id, e)
        return None


def update_broadcast_campaign(
    campaign_id: int,
    *,
    name: str,
    text_html: str,
    interval_hours: int,
    target_segment: str | None = None,
    spend_compare: str | None = None,
    spend_amount=None,
    filter_hosts=None,
    filter_plans=None,
    no_repeat=None,
) -> bool:
    current = get_broadcast_campaign(campaign_id)
    if not current:
        return False
    targeting = normalize_broadcast_targeting(
        current.get("target_segment") if target_segment is None else target_segment,
        spend_compare=current.get("spend_compare") if spend_compare is None else spend_compare,
        spend_amount=current.get("spend_amount") if spend_compare is None else spend_amount,
        filter_hosts=current.get("filter_hosts") if filter_hosts is None else filter_hosts,
        filter_plans=current.get("filter_plans") if filter_plans is None else filter_plans,
        no_repeat=current.get("no_repeat") if no_repeat is None else no_repeat,
    )
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            _ensure_broadcast_targeting_columns(cursor)
            cursor.execute(
                """UPDATE broadcast_campaigns
                   SET name=?, text_html=?, interval_hours=?, target_segment=?,
                       spend_compare=?, spend_amount=?, filter_hosts=?, filter_plans=?,
                       no_repeat=?, updated_at=CURRENT_TIMESTAMP
                   WHERE id=?""",
                (
                    name.strip(),
                    text_html.strip(),
                    int(interval_hours),
                    targeting["target_segment"],
                    targeting["spend_compare"],
                    targeting["spend_amount"],
                    targeting["filter_hosts"],
                    targeting["filter_plans"],
                    targeting["no_repeat"],
                    int(campaign_id),
                ),
            )
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error("Failed to update broadcast campaign %s: %s", campaign_id, e)
        return False


def toggle_broadcast_campaign(campaign_id: int) -> bool:
    """Flip is_active. Returns new is_active state."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT is_active FROM broadcast_campaigns WHERE id = ?", (int(campaign_id),))
            row = cursor.fetchone()
            if not row:
                return False
            new_state = 0 if row[0] else 1
            cursor.execute(
                "UPDATE broadcast_campaigns SET is_active=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (new_state, int(campaign_id)),
            )
            conn.commit()
            return bool(new_state)
    except sqlite3.Error as e:
        logging.error("Failed to toggle broadcast campaign %s: %s", campaign_id, e)
        return False


def delete_broadcast_campaign(campaign_id: int) -> bool:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM broadcast_sends WHERE campaign_id = ?", (int(campaign_id),))
            cursor.execute("DELETE FROM broadcast_campaigns WHERE id = ?", (int(campaign_id),))
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error("Failed to delete broadcast campaign %s: %s", campaign_id, e)
        return False


def get_inactive_subscribers() -> list[int]:
    """User IDs with no active keys (expire_at in the past or no keys at all),
    not banned, not marked unreachable (blocked the bot / deactivated account),
    and not email-only accounts without Telegram auth."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT u.telegram_id FROM users u
                WHERE u.is_banned = 0
                  AND (u.is_unreachable IS NULL OR u.is_unreachable = 0)
                  AND (u.telegram_id < ? OR u.telegram_id > ?)
                  AND NOT EXISTS (
                    SELECT 1 FROM vpn_keys k
                    WHERE k.user_id = u.telegram_id
                      AND k.expire_at > datetime('now')
                  )
                """,
                (EMAIL_ONLY_TELEGRAM_ID_MIN, EMAIL_ONLY_TELEGRAM_ID_MAX),
            )
            return [row[0] for row in cursor.fetchall()]
    except sqlite3.Error as e:
        logging.error("Failed to get inactive subscribers: %s", e)
        return []


def broadcast_campaign_finished(campaign: dict | None) -> bool:
    """Разовая кампания со старой схемы больше не отправляется после завершения."""
    campaign = campaign or {}
    return (
        str(campaign.get("schedule_mode") or "").strip() == "once"
        and str(campaign.get("status") or "").strip() == "completed"
    )


def list_broadcast_audience(campaign: dict) -> list[int]:
    """Пользователи кампании: доступный Telegram-чат или указанная почта.

    Забаненные не входят. Пользователь без Telegram-чата остаётся в списке,
    если у него указан auth_email: письмо уйдёт на почту.
    """
    campaign = campaign or {}
    if broadcast_campaign_finished(campaign):
        return []
    segment = str(campaign.get("target_segment") or "inactive").strip()
    target_mode = str(campaign.get("target_mode") or "").strip()
    compare = str(campaign.get("spend_compare") or "").strip()
    hosts = set(_json_text_list(campaign.get("filter_hosts")))
    plans = set(_json_int_list(campaign.get("filter_plans")))
    if not plans:
        plans = set(_json_int_list(campaign.get("plan_ids")))
    try:
        amount = float(campaign.get("spend_amount"))
    except (TypeError, ValueError):
        amount = None
    spend_min = campaign.get("spend_min_rub")
    spend_max = campaign.get("spend_max_rub")
    if target_mode == "all":
        segment = "all"
    elif target_mode == "filtered" and segment not in {"all", "inactive"}:
        segment = "all"
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            sql = """
                SELECT u.telegram_id, COALESCE(u.total_spent, 0) AS total_spent
                FROM users u
                WHERE u.is_banned = 0
                  AND (
                    (
                      (u.is_unreachable IS NULL OR u.is_unreachable = 0)
                      AND (u.telegram_id < ? OR u.telegram_id > ?)
                    )
                    OR (u.auth_email IS NOT NULL AND TRIM(u.auth_email) != '')
                  )
            """
            params: list = [EMAIL_ONLY_TELEGRAM_ID_MIN, EMAIL_ONLY_TELEGRAM_ID_MAX]
            if segment != "all":
                sql += """
                  AND NOT EXISTS (
                    SELECT 1 FROM vpn_keys k
                    WHERE k.user_id = u.telegram_id
                      AND k.expire_at > datetime('now')
                  )
                """
            if compare == "gt" and amount is not None:
                sql += " AND COALESCE(u.total_spent, 0) > ?"
                params.append(amount)
            elif compare == "lt" and amount is not None:
                sql += " AND COALESCE(u.total_spent, 0) < ?"
                params.append(amount)
            elif not compare:
                if spend_min is not None:
                    sql += " AND COALESCE(u.total_spent, 0) >= ?"
                    params.append(float(spend_min))
                if spend_max is not None:
                    sql += " AND COALESCE(u.total_spent, 0) <= ?"
                    params.append(float(spend_max))
            cursor.execute(sql, params)
            users = [dict(row) for row in cursor.fetchall()]
            if not hosts and not plans:
                return [int(row["telegram_id"]) for row in users]
            cursor.execute(
                """
                SELECT user_id, host_name, description
                FROM vpn_keys
                WHERE expire_at > datetime('now')
                """
            )
            matched = set()
            wanted_users = {int(row["telegram_id"]) for row in users}
            for key in cursor.fetchall():
                user_id = int(key["user_id"])
                if user_id not in wanted_users or user_id in matched:
                    continue
                host_name = str(key["host_name"] or "").strip()
                plan_id = _key_plan_id(key["description"])
                if plans:
                    if plan_id in plans and (not hosts or host_name in hosts):
                        matched.add(user_id)
                elif host_name in hosts:
                    matched.add(user_id)
            return [int(row["telegram_id"]) for row in users if int(row["telegram_id"]) in matched]
    except sqlite3.Error as e:
        logging.error("Failed to list broadcast audience: %s", e)
        return []


def record_broadcast_sends(campaign_id: int, user_ids: list[int]) -> int:
    """Insert send records and bump campaign send_count. Returns count inserted."""
    if not user_ids:
        return 0
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.executemany(
                "INSERT INTO broadcast_sends (campaign_id, user_id) VALUES (?, ?)",
                [(int(campaign_id), int(uid)) for uid in user_ids],
            )
            cursor.execute(
                "UPDATE broadcast_campaigns SET last_run_at=CURRENT_TIMESTAMP, send_count=COALESCE(send_count,0)+?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (len(user_ids), int(campaign_id)),
            )
            conn.commit()
            return len(user_ids)
    except sqlite3.Error as e:
        logging.error("Failed to record broadcast sends for campaign %s: %s", campaign_id, e)
        return 0


def mark_broadcast_run(campaign_id: int) -> None:
    """Update last_run_at even when there are no recipients (avoids tight retry loops)."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE broadcast_campaigns SET last_run_at=CURRENT_TIMESTAMP WHERE id=?",
                (int(campaign_id),),
            )
            conn.commit()
    except sqlite3.Error as e:
        logging.error("Failed to mark broadcast run for campaign %s: %s", campaign_id, e)
