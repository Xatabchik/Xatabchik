"""Кампании: единые правила аудитории для проверки, ручного запуска и планировщика."""
import hashlib
import json
import logging
import math
import sqlite3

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
    "broadcast_campaign_state",
    "broadcast_targeting_fields",
    "broadcast_preview",
    "start_broadcast_run",
    "reserve_broadcast_delivery",
    "record_broadcast_delivery",
    "finish_broadcast_run",
    "recover_broadcast_runs",
    "get_broadcast_runs",
    "broadcast_campaign_summaries",
    "legacy_broadcast_runs",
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
    if not isinstance(values, (tuple, list)):
        return result
    for item in values:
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
        "dispatch_targeting_v2": "INTEGER DEFAULT 0",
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
        if not math.isfinite(amount) or amount < 0:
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


def broadcast_targeting_fields(campaign: dict) -> dict:
    """Читаем и актуальные фильтры, и поля старых кампаний."""
    segment = campaign.get("target_segment") or "inactive"
    if campaign.get("target_mode") == "all" or (
        campaign.get("target_mode") == "filtered" and segment not in {"all", "inactive"}
    ):
        segment = "all"
    return {
        "target_segment": segment,
        "selected_hosts": _json_text_list(campaign.get("filter_hosts")),
        "selected_plans": _json_int_list(campaign.get("filter_plans")) or _json_int_list(campaign.get("plan_ids")),
    }


def broadcast_audience_label(campaign: dict) -> str:
    fields = broadcast_targeting_fields(campaign)
    parts = [
        "Все пользователи"
        if fields["target_segment"] == "all"
        else "Без активной подписки"
    ]
    compare = str((campaign or {}).get("spend_compare") or "")
    amount = (campaign or {}).get("spend_amount")
    if compare == "gt" and amount is not None:
        parts.append(f"потратили больше {amount:g} ₽")
    elif compare == "lt" and amount is not None:
        parts.append(f"потратили меньше {amount:g} ₽")
    elif not compare:
        if campaign.get("spend_min_rub") is not None:
            parts.append(f"от {campaign['spend_min_rub']} ₽")
        if campaign.get("spend_max_rub") is not None:
            parts.append(f"до {campaign['spend_max_rub']} ₽")
    if fields["selected_hosts"] or fields["selected_plans"]:
        parts.append("последняя оплаченная подписка" if fields["target_segment"] != "all" else "активная подписка")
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
    draft: bool = False,
    schedule_mode: str = "interval",
) -> int | None:
    if schedule_mode not in {"once", "interval"}:
        raise ValueError("Неизвестный режим запуска.")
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
                       spend_compare, spend_amount, filter_hosts, filter_plans, no_repeat,
                       is_active, status, schedule_mode, target_mode, dispatch_targeting_v2
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'filtered', 1)""",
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
                    int(not draft),
                    "draft" if draft else "active",
                    schedule_mode,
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
            cursor.execute("SELECT * FROM broadcast_campaigns ORDER BY created_at DESC, id DESC")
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
    draft: bool = False,
    schedule_mode: str | None = None,
) -> bool:
    current = get_broadcast_campaign(campaign_id)
    if not current or broadcast_campaign_finished(current):
        return False
    if schedule_mode is not None and schedule_mode not in {"once", "interval"}:
        raise ValueError("Неизвестный режим запуска.")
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
                       no_repeat=?, schedule_mode=COALESCE(?, schedule_mode),
                       is_active=CASE WHEN ? THEN 0 ELSE is_active END,
                       status=CASE WHEN ? THEN 'draft' ELSE status END,
                       target_mode=CASE WHEN ? THEN 'filtered' ELSE target_mode END,
                       plan_ids=CASE WHEN ? THEN '[]' ELSE plan_ids END,
                       updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND COALESCE(status, '') != 'completed'
                     AND NOT EXISTS (SELECT 1 FROM broadcast_dispatch_runs WHERE campaign_id=broadcast_campaigns.id
                                     AND status='running')""",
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
                    schedule_mode,
                    draft, draft,
                    target_segment is not None, filter_plans is not None,
                    int(campaign_id),
                ),
            )
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error("Failed to update broadcast campaign %s: %s", campaign_id, e)
        return False


def toggle_broadcast_campaign(campaign_id: int, *, enable=None, preview=None) -> bool:
    """Поддержка старого переключателя; веб-панель задаёт явное действие."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            c = _lock_campaign(conn, campaign_id)
            new_state = broadcast_campaign_state(c) != "active" if enable is None else enable
            if new_state and (enable is not None or broadcast_campaign_state(c) == "review"):
                if c.get("schedule_mode") == "once" or preview != _preview(conn, c)["fingerprint"]:
                    raise ValueError("Проверьте аудиторию и параметры ещё раз.")
            conn.execute(
                """UPDATE broadcast_campaigns SET is_active=?, status=?, updated_at=CURRENT_TIMESTAMP,
                   dispatch_targeting_v2=CASE WHEN ? THEN 1 ELSE dispatch_targeting_v2 END WHERE id=?""",
                (int(new_state), "active" if new_state else "paused", new_state, campaign_id),
            )
            return bool(new_state)
    except ValueError:
        if enable is not None:
            raise
        return False
    except sqlite3.Error as e:
        logging.error("Failed to toggle broadcast campaign %s: %s", campaign_id, e)
        if enable is not None:
            raise
        return False


def delete_broadcast_campaign(campaign_id: int) -> bool:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            if cursor.execute(
                "SELECT 1 FROM broadcast_dispatch_runs WHERE campaign_id=? AND status='running'", (campaign_id,)
            ).fetchone():
                return False
            cursor.execute(
                "DELETE FROM broadcast_dispatch_deliveries WHERE run_id IN (SELECT id FROM broadcast_dispatch_runs WHERE campaign_id=?)",
                (campaign_id,),
            )
            cursor.execute("DELETE FROM broadcast_dispatch_runs WHERE campaign_id=?", (campaign_id,))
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
    return broadcast_campaign_state(campaign) == "completed"


def broadcast_campaign_state(campaign: dict | None) -> str:
    campaign = campaign or {}
    status = str(campaign.get("status") or "").strip().lower()
    if status in {"completed", "draft", "paused"}:
        return status
    if campaign.get("is_active") and not campaign.get("dispatch_targeting_v2"):
        # До обновления неактивные с фильтром не попадали в выборку вообще,
        # а одновременный выбор пакета и тарифа требовал их пересечения.
        fields = broadcast_targeting_fields(campaign)
        hosts, plans = fields["selected_hosts"], fields["selected_plans"]
        if (hosts and plans) or (fields["target_segment"] != "all" and (hosts or plans)):
            return "review"
    return "active" if campaign.get("is_active") else "paused"


def _matching_subscriptions(conn, inactive, hosts, plans, wanted):
    """Для ушедших важен последний оплаченный тариф, даже если ключ уже удалён."""
    matched = set()
    if inactive:
        plan_hosts = dict(conn.execute("SELECT plan_id, host_name FROM plans"))
        seen = set()
        for uid, raw in conn.execute(
            """SELECT user_id, metadata FROM transactions
               WHERE amount_rub > 0 AND LOWER(TRIM(status)) IN ('paid','success','succeeded','completed')
               ORDER BY created_date DESC, transaction_id DESC"""
        ):
            if uid not in wanted or uid in seen:
                continue
            meta = _tx_meta_dict(raw)
            action = str(meta.get("action") or "").lower()
            if action not in {"", "new", "extend", "renew"}:
                continue  # пополнения, подарки, доп. трафик и устройства
            plan = _key_plan_id(raw)
            if not action and not plan:
                continue
            seen.add(uid)
            host = str(meta.get("host_name") or plan_hosts.get(plan) or "").strip()
            if host in hosts or plan in plans:
                matched.add(uid)
    else:
        for uid, host, description in conn.execute(
            "SELECT user_id, host_name, description FROM vpn_keys WHERE datetime(expire_at) > CURRENT_TIMESTAMP"
        ):
            if uid in wanted and (str(host or "").strip() in hosts or _key_plan_id(description) in plans):
                matched.add(uid)
    return matched


def _audience(conn, campaign):
    if broadcast_campaign_finished(campaign):
        return {}
    fields = broadcast_targeting_fields(campaign)
    inactive = fields["target_segment"] != "all"
    sql = """SELECT telegram_id, is_unreachable, auth_email FROM users
             WHERE is_banned=0 AND (
                (COALESCE(is_unreachable, 0)=0 AND telegram_id NOT BETWEEN ? AND ?)
                OR TRIM(auth_email) != '')"""
    params = [EMAIL_ONLY_TELEGRAM_ID_MIN, EMAIL_ONLY_TELEGRAM_ID_MAX]
    if inactive:
        sql += """ AND NOT EXISTS (SELECT 1 FROM vpn_keys k WHERE k.user_id=users.telegram_id
                                   AND datetime(k.expire_at) > CURRENT_TIMESTAMP)"""
    compare = campaign.get("spend_compare")
    if compare in {"gt", "lt"}:
        sql += " AND COALESCE(total_spent,0) > ?" if compare == "gt" else " AND COALESCE(total_spent,0) < ?"
        params.append(campaign.get("spend_amount"))
    else:
        for field, op in (("spend_min_rub", ">="), ("spend_max_rub", "<=")):
            if campaign.get(field) is not None:
                sql += f" AND COALESCE(total_spent,0) {op} ?"
                params.append(campaign[field])
    users = {
        uid: (not blocked and not is_email_only_user(uid), str(address or "").strip())
        for uid, blocked, address in conn.execute(sql + " ORDER BY telegram_id", params)
    }
    hosts, plans = set(fields["selected_hosts"]), set(fields["selected_plans"])
    if users and (hosts or plans):
        matched = _matching_subscriptions(conn, inactive, hosts, plans, users)
        users = {uid: channels for uid, channels in users.items() if uid in matched}
    return users


def list_broadcast_audience(campaign: dict) -> list[int]:
    """Пользователи кампании: доступный Telegram-чат или указанная почта.

    Забаненные не входят. Пользователь без Telegram-чата остаётся в списке,
    если у него указан auth_email: письмо уйдёт на почту.
    """
    try:
        with sqlite3.connect(DB_FILE) as conn:
            return list(_audience(conn, campaign or {}))
    except sqlite3.Error as e:
        logging.error("Failed to list broadcast audience: %s", e)
        return []


def record_broadcast_sends(campaign_id: int, user_ids: list[int]) -> int:
    """Insert send records and bump campaign send_count. Returns count inserted."""
    user_ids = list(dict.fromkeys(user_ids))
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


def _pending_audience(conn, campaign):
    cid = campaign["id"]
    audience = _audience(conn, campaign)
    once = campaign.get("no_repeat") or campaign.get("schedule_mode") == "once"
    interval = int(campaign.get("interval_hours") or 72)
    sent = {row[0] for row in conn.execute(
        """SELECT user_id FROM broadcast_sends WHERE campaign_id=?
           AND (? OR sent_at > datetime('now', ?))
           UNION
           SELECT d.user_id FROM broadcast_dispatch_deliveries d JOIN broadcast_dispatch_runs r ON r.id=d.run_id
           WHERE r.campaign_id=? AND d.finished_at IS NULL""",
        (cid, bool(once), f"-{interval} hours", cid),
    )}
    recipients = {uid: channels for uid, channels in audience.items() if uid not in sent}
    return len(audience), recipients


def _preview(conn, campaign):
    """Один снимок для формы и отправки. Во внешний HTML идут только числа и подпись."""
    cid = campaign["id"]
    audience_size, recipients = _pending_audience(conn, campaign)
    latest = conn.execute("SELECT MAX(id) FROM broadcast_dispatch_runs WHERE campaign_id=?", (cid,)).fetchone()[0]
    fingerprint = hashlib.sha256(json.dumps(
        [campaign, latest, recipients], sort_keys=True, default=str
    ).encode()).hexdigest()
    return {
        "audience": audience_size,
        "excluded": audience_size - len(recipients),
        "pending": len(recipients),
        "telegram": sum(tg for tg, _ in recipients.values()),
        "email": sum(bool(email) for _, email in recipients.values()),
        "both": sum(tg and bool(email) for tg, email in recipients.values()),
        "recipients": recipients,
        "fingerprint": fingerprint,
    }


def _successful_sends(conn):
    if any(row[1] == "status" for row in conn.execute("PRAGMA table_info(broadcast_sends)")):
        return "LOWER(COALESCE(status,'sent')) IN ('sent','success','delivered')"
    return "1"


def broadcast_preview(campaign: dict, *, with_overlap=False) -> dict:
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        snapshot = _preview(conn, campaign)
        if with_overlap:
            # Только для предпросмотра: сравниваем готовые к отправке аудитории
            # после применения собственного окна повторов каждой кампании.
            unique = set()
            counts = []
            if snapshot["pending"]:
                for row in conn.execute(
                    "SELECT * FROM broadcast_campaigns WHERE is_active=1 AND id!=? ORDER BY id DESC",
                    (campaign["id"],),
                ):
                    other = dict(row)
                    if broadcast_campaign_state(other) != "active":
                        continue
                    _, pending = _pending_audience(conn, other)
                    shared = snapshot["recipients"].keys() & pending.keys()
                    if shared:
                        unique.update(shared)
                        counts.append({"name": other["name"], "count": len(shared)})
            snapshot["overlap_unique"] = len(unique)
            snapshot["overlap_campaigns"] = sorted(counts, key=lambda item: -item["count"])
            snapshot["recent_other"] = sum(
                uid in snapshot["recipients"] for (uid,) in conn.execute(
                    f"""SELECT DISTINCT user_id FROM broadcast_sends WHERE campaign_id != ?
                        AND sent_at > datetime('now','-24 hours') AND {_successful_sends(conn)}""",
                    (campaign["id"],),
                )
            )
        return snapshot


def _lock_campaign(conn, campaign_id):
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute("SELECT * FROM broadcast_campaigns WHERE id=?", (campaign_id,)).fetchone()
    if not row or broadcast_campaign_finished(dict(row)):
        raise ValueError("Рассылка не найдена или уже завершена.")
    if conn.execute("SELECT 1 FROM broadcast_dispatch_runs WHERE campaign_id=? AND status='running'", (campaign_id,)).fetchone():
        raise ValueError("Рассылка уже выполняется.")
    return dict(row)


def start_broadcast_run(campaign_id: int, *, source: str, preview: str | None = None):
    """Блокировка только на построение снимка; сетевые вызовы вне транзакции."""
    with sqlite3.connect(DB_FILE) as conn:
        c = _lock_campaign(conn, campaign_id)
        if source == "scheduled":
            if broadcast_campaign_state(c) != "active":
                return None
            if conn.execute(
                "SELECT datetime(?, ?) > CURRENT_TIMESTAMP",
                (c["last_run_at"], f"+{int(c['interval_hours'] or 72)} hours"),
            ).fetchone()[0]:
                return None
        elif source != "manual":
            raise ValueError("Неизвестный тип запуска.")
        snapshot = _preview(conn, c)
        if source == "manual":
            if not preview or preview != snapshot["fingerprint"]:
                raise ValueError("Рассылка или аудитория изменилась. Проверьте данные ещё раз.")
            if not snapshot["pending"]:
                raise ValueError("Сейчас нет получателей для отправки.")
        run_id = conn.execute(
            "INSERT INTO broadcast_dispatch_runs (campaign_id, source, audience, recipients) VALUES (?,?,?,?)",
            (campaign_id, source, snapshot["audience"], snapshot["pending"]),
        ).lastrowid
        conn.execute("UPDATE broadcast_campaigns SET last_run_at=CURRENT_TIMESTAMP WHERE id=?", (campaign_id,))
        return run_id, c, snapshot["recipients"]


def reserve_broadcast_delivery(run_id, uid):
    """При аварии после внешнего вызова неизвестный результат повторно не отправляем."""
    with sqlite3.connect(DB_FILE) as conn:
        claimed = conn.execute(
            """INSERT OR IGNORE INTO broadcast_dispatch_deliveries (run_id, user_id)
               SELECT id, ? FROM broadcast_dispatch_runs WHERE id=? AND status='running'""",
            (uid, run_id),
        )
        if not claimed.rowcount:
            raise RuntimeError("Запуск завершён или получатель уже обработан.")


def record_broadcast_delivery(run_id, uid, *, telegram, email, cabinet):
    """NULL — не отправляли, 0 — ошибка, 1 — канал принял сообщение."""
    with sqlite3.connect(DB_FILE) as conn:
        updated = conn.execute(
            """UPDATE broadcast_dispatch_deliveries SET telegram=?, email=?, cabinet=?, finished_at=CURRENT_TIMESTAMP
               WHERE run_id=? AND user_id=? AND finished_at IS NULL""",
            (telegram, email, cabinet, run_id, uid),
        )
        if not updated.rowcount:
            return
        conn.execute("UPDATE broadcast_dispatch_runs SET heartbeat_at=CURRENT_TIMESTAMP WHERE id=?", (run_id,))
        if telegram or email or cabinet:
            conn.execute(
                "INSERT INTO broadcast_sends (campaign_id, user_id) SELECT campaign_id, ? FROM broadcast_dispatch_runs WHERE id=?",
                (uid, run_id),
            )
            conn.execute(
                """UPDATE broadcast_campaigns SET send_count=COALESCE(send_count,0)+1
                   WHERE id=(SELECT campaign_id FROM broadcast_dispatch_runs WHERE id=?)""",
                (run_id,),
            )


def finish_broadcast_run(run_id, *, interrupted=False):
    with sqlite3.connect(DB_FILE) as conn:
        result = conn.execute(
            "UPDATE broadcast_dispatch_runs SET status=?, finished_at=CURRENT_TIMESTAMP WHERE id=? AND status='running'",
            ("interrupted" if interrupted else "completed", run_id),
        )
        if not result.rowcount:
            return
        conn.execute(
            """UPDATE broadcast_campaigns SET last_run_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP,
                 is_active=CASE WHEN ? OR schedule_mode='once' THEN 0 ELSE is_active END,
                 status=CASE WHEN ? THEN 'paused' WHEN schedule_mode='once' THEN 'completed'
                             WHEN status='draft' THEN 'paused' ELSE status END
               WHERE id=(SELECT campaign_id FROM broadcast_dispatch_runs WHERE id=?)""",
            (interrupted, interrupted, run_id),
        )


def recover_broadcast_runs():
    """После аварии останавливаем зависшие запуски, не возобновляя их автоматически."""
    with sqlite3.connect(DB_FILE) as conn:
        stale = conn.execute(
            "SELECT id FROM broadcast_dispatch_runs WHERE status='running' AND heartbeat_at < datetime('now','-1 hour')"
        ).fetchall()
    for (run_id,) in stale:
        finish_broadcast_run(run_id, interrupted=True)


def get_broadcast_runs(campaign_id: int, limit=30, offset=0) -> list[dict]:
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            """SELECT r.*, COUNT(d.finished_at) AS processed,
                      COUNT(CASE WHEN d.telegram OR d.email OR d.cabinet THEN 1 END) AS sent,
                      COALESCE(SUM(d.telegram),0) AS telegram, COUNT(d.telegram) AS telegram_attempts,
                      COALESCE(SUM(d.email),0) AS email, COUNT(d.email) AS email_attempts,
                      COALESCE(SUM(d.cabinet),0) AS cabinet, COUNT(d.cabinet) AS cabinet_attempts
               FROM (SELECT * FROM broadcast_dispatch_runs WHERE campaign_id=? ORDER BY id DESC LIMIT ? OFFSET ?) r
               LEFT JOIN broadcast_dispatch_deliveries d ON d.run_id=r.id
               GROUP BY r.id ORDER BY r.id DESC""",
            (campaign_id, limit, offset),
        )]


def broadcast_campaign_summaries() -> dict:
    """Для списка загружаем итоги и последний запуск сразу для всех кампаний."""
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        totals = {row["campaign_id"]: row["total"] for row in conn.execute(
            f"SELECT campaign_id, COUNT(*) AS total FROM broadcast_sends WHERE {_successful_sends(conn)} GROUP BY campaign_id"
        )}
        latest = {row["campaign_id"]: dict(row) for row in conn.execute(
            """SELECT r.campaign_id, r.started_at, r.status,
                      COALESCE(SUM(d.telegram),0) AS telegram, COALESCE(SUM(d.email),0) AS email,
                      COALESCE(SUM(d.cabinet),0) AS cabinet
               FROM broadcast_dispatch_runs r
               LEFT JOIN broadcast_dispatch_deliveries d ON d.run_id=r.id
               WHERE r.id IN (SELECT MAX(id) FROM broadcast_dispatch_runs GROUP BY campaign_id)
               GROUP BY r.id"""
        )}
        return {cid: {"total_sends": totals.get(cid, 0), "latest": latest.get(cid)}
                for cid in totals.keys() | latest.keys()}


def legacy_broadcast_runs(campaign_id: int) -> list[dict]:
    """Прежний журнал — только для чтения, без догадок о каналах и способе запуска."""
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(broadcast_runs)")}
        if not {"campaign_id", "started_at", "sent_count", "failed_count", "unreachable_count"} <= columns:
            return []
        return [dict(row) for row in conn.execute(
            """SELECT started_at, sent_count, failed_count, unreachable_count
               FROM broadcast_runs WHERE campaign_id=? ORDER BY started_at DESC""",
            (campaign_id,),
        )]
