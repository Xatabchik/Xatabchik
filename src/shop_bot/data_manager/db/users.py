"""Пользователи: регистрация, профиль, баланс, бан, UTM-метки и настройки
уведомлений.

Модуль выделен из `database.py` без изменения кода функций; единый публичный
API по-прежнему предоставляет фасад `shop_bot.data_manager.database`.
"""
import sqlite3
from datetime import datetime, timezone, timedelta
import logging
import json
import math
import re

PHONE_ERROR = "Укажите телефон цифрами, от 10 до 15 знаков."

__all__ = (
    "get_utm_links",
    "create_utm_link",
    "delete_utm_link",
    "log_utm_visit",
    "get_utm_analytics",
    "is_email_only_user",
    "get_admin_ids",
    "is_admin",
    "register_user_if_not_exists",
    "get_user",
    "get_user_by_username",
    "set_terms_agreed",
    "is_subscription_expiry_notifications_enabled",
    "toggle_subscription_expiry_notifications",
    "get_user_count",
    "set_trial_used",
    "get_all_users",
    "get_users_paginated",
    "ban_user",
    "unban_user",
    "mark_user_unreachable",
    "mark_user_reachable",
    "delete_user_completely",
    "_registration_age_seconds",
    "get_seller_user",
    "get_user_by_email",
    "create_user_by_email",
    "normalize_phone",
    "telegram_phone_link",
    "get_user_phone",
    "set_user_phone",
    "clear_user_phone",
    "phone_request_enabled",
    "link_telegram_to_email_user",
)


def normalize_phone(raw) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("8") and len(digits) == 11:
        digits = "7" + digits[1:]
    elif len(digits) == 10 and digits.startswith("9"):
        digits = "7" + digits
    if not (10 <= len(digits) <= 15) or digits.startswith("0"):
        raise ValueError(PHONE_ERROR)
    return "+" + digits


def telegram_phone_link(telegram_id, phone) -> str:
    """Ссылка на Telegram по номеру, если у пользователя есть Telegram и телефон."""
    if is_email_only_user(telegram_id):
        return ""
    try:
        user_id = int(telegram_id)
    except (TypeError, ValueError):
        return ""
    if user_id <= 0:
        return ""
    raw = str(phone or "").strip()
    if not raw:
        return ""
    try:
        normalized = normalize_phone(raw)
    except ValueError:
        return ""
    return f"https://t.me/{normalized}"


def phone_request_enabled() -> bool:
    """Запрос телефона включён, пока админ явно не выключил его."""
    from ._core import get_setting

    value = str(get_setting("phone_request_enabled") or "").strip().lower()
    return value not in {"0", "false", "no", "off"}


def get_user_phone(telegram_id: int) -> str:
    user = get_user(telegram_id) or {}
    return str(user.get("phone") or "").strip()


def set_user_phone(telegram_id: int, raw) -> str:
    phone = normalize_phone(raw)
    with sqlite3.connect(DB_FILE) as conn:
        updated = conn.execute(
            "UPDATE users SET phone = ? WHERE telegram_id = ?",
            (phone, int(telegram_id)),
        ).rowcount
        conn.commit()
    if updated != 1:
        raise ValueError("Пользователь не найден.")
    return phone


def clear_user_phone(telegram_id: int) -> None:
    with sqlite3.connect(DB_FILE) as conn:
        updated = conn.execute(
            "UPDATE users SET phone = NULL WHERE telegram_id = ?",
            (int(telegram_id),),
        ).rowcount
        conn.commit()
    if updated != 1:
        raise ValueError("Пользователь не найден.")


def get_utm_links(*, only_active: bool = False) -> list[dict]:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            query = "SELECT * FROM utm_links"
            if only_active:
                query += " WHERE is_active = 1"
            query += " ORDER BY created_at DESC"
            cursor.execute(query)
            return [dict(r) for r in cursor.fetchall()]
    except sqlite3.Error as e:
        logging.error(f"Failed to get utm links: {e}")
        return []


def create_utm_link(
    slug: str,
    *,
    source: str | None = None,
    medium: str | None = None,
    campaign: str | None = None,
    content: str | None = None,
    term: str | None = None,
    label: str | None = None,
    comment: str | None = None,
    budget: float | None = None,
    created_by: int | None = None,
) -> bool:
    slug_s = (slug or "").strip()
    # Telegram limits the complete start payload (including "utm_") to 64 characters.
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", slug_s):
        return False
    if budget is not None:
        try:
            budget = float(budget)
        except (ValueError, TypeError):
            return False
        if not math.isfinite(budget) or budget < 0:
            return False
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO utm_links (slug, source, medium, campaign, content, term, label, comment, budget, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (slug_s, source, medium, campaign, content, term, label, comment, budget, created_by),
            )
            conn.commit()
            return True
    except sqlite3.IntegrityError:
        return False
    except sqlite3.Error as e:
        logging.error(f"Failed to create utm link '{slug_s}': {e}")
        return False


def delete_utm_link(slug: str) -> bool:
    """Удаляет UTM-метку вместе с накопленной статистикой посещений (utm_visits)."""
    slug_s = (slug or "").strip()
    if not slug_s:
        return False
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM utm_visits WHERE slug = ?", (slug_s,))
            cursor.execute("DELETE FROM utm_links WHERE slug = ?", (slug_s,))
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error(f"Failed to delete utm link '{slug_s}': {e}")
        return False


def log_utm_visit(slug: str, user_id: int | None, event_type: str) -> None:
    """Записываем только события действующих ссылок, не блокируя онбординг."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute(
                """INSERT INTO utm_visits (slug, user_id, event_type)
                   SELECT slug, ?, ? FROM utm_links WHERE slug = ? AND is_active = 1""",
                (user_id, (event_type or "").strip(), (slug or "").strip()),
            )
    except Exception as e:
        logging.warning(f"log_utm_visit failed for slug={slug}: {e}")


def _attribute_new_signup(cursor, user_id: int) -> None:
    """Called only by the winning INSERT. Starts survive captcha and FSM resets."""
    try:
        # Use the same 24h window as bot invitations, with id breaking same-second ties.
        first = cursor.execute("""
            SELECT v.slug FROM utm_visits v JOIN utm_links l ON l.slug = v.slug
            WHERE v.user_id = ? AND v.event_type = 'start' AND l.is_active = 1
              AND v.created_at >= l.created_at
              AND v.created_at BETWEEN datetime('now', '-24 hours') AND CURRENT_TIMESTAMP
            ORDER BY v.created_at, v.id LIMIT 1
        """, (user_id,)).fetchone()
        if first:
            # Historical users.utm_slug could be set by ANY later /start. Record
            # proof of signup in this transaction; never infer it from that field alone.
            cursor.execute("""
                INSERT INTO utm_visits (slug, user_id, event_type, created_at)
                SELECT ?, telegram_id, 'registration', registration_date FROM users WHERE telegram_id = ?
            """, (first[0], user_id))
            cursor.execute("UPDATE users SET utm_slug = ? WHERE telegram_id = ?", (first[0], user_id))
    except sqlite3.Error as e:
        logging.warning("UTM attribution failed for user %s: %s", user_id, e)


def get_utm_analytics() -> list[dict]:
    """Все старты; регистрации и внешние платежи — только подтверждённой когорты."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            # Transactions written with CURRENT_TIMESTAMP have second precision.
            rows = conn.execute(f"""
                WITH starts AS (
                    SELECT v.slug, COUNT(*) AS starts, COUNT(DISTINCT v.user_id) AS unique_users
                    FROM utm_visits v JOIN utm_links l ON l.slug = v.slug
                    WHERE v.event_type = 'start' AND v.created_at >= l.created_at GROUP BY v.slug
                ), signups AS (
                    SELECT DISTINCT v.slug, v.user_id, v.created_at
                    FROM utm_visits v JOIN users u ON u.telegram_id = v.user_id
                    WHERE v.event_type = 'registration' AND u.utm_slug = v.slug
                      AND u.registration_date = v.created_at
                ), metrics AS (
                    SELECT s.slug, COUNT(DISTINCT s.user_id) AS registrations,
                           COUNT(DISTINCT t.user_id) AS paid_users, COUNT(t.payment_id) AS payments,
                           SUM(t.amount_rub) AS revenue
                    FROM signups s LEFT JOIN transactions t ON t.user_id = s.user_id
                      AND datetime(t.created_date) >= datetime(s.created_at)
                      AND {_income_sql('t')}
                    GROUP BY s.slug
                )
                SELECT l.*, COALESCE(s.starts, 0) AS starts, COALESCE(s.unique_users, 0) AS unique_users,
                       COALESCE(m.registrations, 0) AS registrations, COALESCE(m.paid_users, 0) AS paid_users,
                       COALESCE(m.payments, 0) AS payments, COALESCE(m.revenue, 0) AS revenue,
                       CASE WHEN l.budget > 0 THEN COALESCE(m.revenue, 0) * 100.0 / l.budget END AS roas_pct
                FROM utm_links l LEFT JOIN starts s ON s.slug = l.slug LEFT JOIN metrics m ON m.slug = l.slug
                ORDER BY revenue DESC, l.created_at DESC, l.id DESC
            """)
            return [dict(row) for row in rows]
    except sqlite3.Error as e:
        logging.error(f"Failed to get utm analytics: {e}")
        return []


def is_email_only_user(telegram_id: int | None) -> bool:
    """True, если пользователь зарегистрирован по email и ещё не авторизовался
    через Telegram (синтетический telegram_id с префиксом 999)."""
    try:
        tid = int(telegram_id)
    except (TypeError, ValueError):
        return False
    return EMAIL_ONLY_TELEGRAM_ID_MIN <= tid <= EMAIL_ONLY_TELEGRAM_ID_MAX

def get_admin_ids() -> set[int]:
    """Возвращает множество ID администраторов из настроек.
    Поддерживает оба варианта: одиночный 'admin_telegram_id' и список 'admin_telegram_ids'
    через запятую/пробелы или JSON-массив.
    """
    ids: set[int] = set()
    try:
        single = get_setting("admin_telegram_id")
        if single:
            try:
                ids.add(int(single))
            except Exception:
                pass
        multi_raw = get_setting("admin_telegram_ids")
        if multi_raw:
            s = (multi_raw or "").strip()

            try:
                arr = json.loads(s)
                if isinstance(arr, list):
                    for v in arr:
                        try:
                            ids.add(int(v))
                        except Exception:
                            pass
                    return ids
            except Exception:
                pass

            parts = [p for p in re.split(r"[\s,]+", s) if p]
            for p in parts:
                try:
                    ids.add(int(p))
                except Exception:
                    pass
    except Exception as e:
        logging.warning(f"get_admin_ids failed: {e}")
    return ids

def is_admin(user_id: int) -> bool:
    """Проверка прав администратора по списку ID из настроек."""
    try:
        return int(user_id) in get_admin_ids()
    except Exception:
        return False


def _register_user(cursor, telegram_id: int, username: str, referrer_id) -> bool:
    """Return True only for the transaction that created this account."""
    cursor.execute(
        """INSERT INTO users (telegram_id, username, registration_date, referred_by)
           VALUES (?, ?, ?, ?) ON CONFLICT(telegram_id) DO NOTHING""",
        (telegram_id, username, datetime.now(timezone.utc).replace(tzinfo=None), referrer_id),
    )
    if cursor.rowcount:
        _attribute_new_signup(cursor, telegram_id)
        return True
    cursor.execute("UPDATE users SET username = ? WHERE telegram_id = ?", (username, telegram_id))
    return False


def register_user_if_not_exists(telegram_id: int, username: str, referrer_id):
    """Зарегистрировать пользователя, если его ещё нет.

    ``referred_by`` выставляется только на INSERT. Уже существующая строка
    обновляет username и никогда не late-bind'ит реферера — иначе любой
    ``/start ref_<id>`` мог привязать аккаунт, у которого поле ещё пустое.
    """
    try:
        with sqlite3.connect(DB_FILE) as conn:
            _register_user(conn.cursor(), telegram_id, username, referrer_id)
    except sqlite3.Error as e:
        logging.error(f"Failed to register user {telegram_id}: {e}")

def get_user(telegram_id: int):
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,))
            user_data = cursor.fetchone()
            return dict(user_data) if user_data else None
    except sqlite3.Error as e:
        logging.error(f"Failed to get user {telegram_id}: {e}")
        return None


def get_user_by_username(username: str):
    """Возвращает пользователя по username (без @), регистр не важен."""
    try:
        uname = (username or "").lstrip("@").strip()
        if not uname:
            return None
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT * FROM users WHERE LOWER(username) = LOWER(?) LIMIT 1", (uname,))
            row = cur.fetchone()
            return dict(row) if row else None
    except sqlite3.Error as e:
        logging.error("DB: get_user_by_username failed: %s", e)
        return None

def set_terms_agreed(telegram_id: int):
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE users SET agreed_to_terms = 1 WHERE telegram_id = ?", (telegram_id,))
            conn.commit()
            logging.info(f"Пользователь {telegram_id} согласился с условиями.")
    except sqlite3.Error as e:
        logging.error(f"Failed to set terms agreed for user {telegram_id}: {e}")

def is_subscription_expiry_notifications_enabled(telegram_id: int) -> bool:
    """Проверить, включены ли уведомления об истечении срока ключа."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT subscription_expiry_notifications_enabled FROM users WHERE telegram_id = ?",
                (telegram_id,)
            )
            row = cursor.fetchone()
            if row is None:
                return True  # По умолчанию включены
            return bool(row[0])
    except sqlite3.Error as e:
        logging.error(f"Failed to check notification status for user {telegram_id}: {e}")
        return True  # По умолчанию включены при ошибке

def toggle_subscription_expiry_notifications(telegram_id: int) -> bool:
    """Переключить статус уведомлений об истечении срока. Возвращает новое состояние."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            # Получаем текущее состояние
            cursor.execute(
                "SELECT subscription_expiry_notifications_enabled FROM users WHERE telegram_id = ?",
                (telegram_id,)
            )
            row = cursor.fetchone()
            current_state = row[0] if row else 1
            new_state = 1 - current_state  # Переключаем
            
            # Обновляем
            cursor.execute(
                "UPDATE users SET subscription_expiry_notifications_enabled = ? WHERE telegram_id = ?",
                (new_state, telegram_id)
            )
            conn.commit()
            logging.info(f"Пользователь {telegram_id}: уведомления об истечении ключей {'включены' if new_state else 'отключены'}")
            return bool(new_state)
    except sqlite3.Error as e:
        logging.error(f"Failed to toggle notification status for user {telegram_id}: {e}")
        return True

def get_user_count() -> int:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM users")
            return cursor.fetchone()[0] or 0
    except sqlite3.Error as e:
        logging.error(f"Failed to get user count: {e}")
        return 0

def set_trial_used(telegram_id: int):
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE users SET trial_used = 1 WHERE telegram_id = ?", (telegram_id,))
            conn.commit()
            logging.info(f"Trial period marked as used for user {telegram_id}.")
    except sqlite3.Error as e:
        logging.error(f"Failed to set trial used for user {telegram_id}: {e}")


def get_all_users() -> list[dict]:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users ORDER BY registration_date DESC")
            return [dict(row) for row in cursor.fetchall()]
    except sqlite3.Error as e:
        logging.error(f"Failed to get all users: {e}")
        return []

def get_users_paginated(
    page: int = 1,
    per_page: int = 30,
    q: str | None = None,
    *,
    sort: str | None = None,
) -> tuple[list[dict], int]:
    """Вернуть пользователей постранично и общее количество (с учётом фильтра).

    Фильтр q ищет по username (LIKE) и по текстовому представлению telegram_id.
    """
    page = max(1, int(page or 1))
    per_page = max(1, int(per_page or 30))
    offset = (page - 1) * per_page

    sort_key = (sort or "").strip().lower()
    order_by = "u.registration_date DESC"
    if sort_key in ("balance", "balance_desc"):
        order_by = "COALESCE(u.balance, 0) DESC, u.registration_date DESC"
    elif sort_key in ("balance_asc",):
        order_by = "COALESCE(u.balance, 0) ASC, u.registration_date DESC"
    elif sort_key in ("referral_balance", "referral_balance_desc"):
        order_by = "COALESCE(u.referral_balance, 0) DESC, u.registration_date DESC"
    elif sort_key in ("referral_balance_asc",):
        order_by = "COALESCE(u.referral_balance, 0) ASC, u.registration_date DESC"
    elif sort_key in ("active_keys", "active_keys_desc"):
        order_by = "active_keys_count DESC, u.registration_date DESC"
    elif sort_key in ("active_keys_asc",):
        order_by = "active_keys_count ASC, u.registration_date DESC"
    elif sort_key in ("total_spent", "total_spent_desc", "spent", "spent_desc"):
        order_by = "COALESCE(u.total_spent, 0) DESC, u.registration_date DESC"
    elif sort_key in ("total_spent_asc", "spent_asc"):
        order_by = "COALESCE(u.total_spent, 0) ASC, u.registration_date DESC"
    elif sort_key in ("registration_date", "registration_date_desc", "reg_desc"):
        order_by = "u.registration_date DESC"
    elif sort_key in ("registration_date_asc", "reg_asc"):
        order_by = "u.registration_date ASC"
    elif sort_key in ("telegram_id", "telegram_id_desc", "id_desc"):
        order_by = "u.telegram_id DESC"
    elif sort_key in ("telegram_id_asc", "id_asc"):
        order_by = "u.telegram_id ASC"
    elif sort_key in ("username", "username_desc"):
        order_by = "LOWER(COALESCE(u.username, '')) DESC, u.registration_date DESC"
    elif sort_key in ("username_asc",):
        order_by = "LOWER(COALESCE(u.username, '')) ASC, u.registration_date DESC"
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            if q:
                q_like = f"%{q.strip()}%"

                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM users
                    WHERE (username LIKE ?)
                       OR (CAST(telegram_id AS TEXT) LIKE ?)
                    """,
                    (q_like, q_like),
                )
                total = cursor.fetchone()[0] or 0

                cursor.execute(
                    f"""
                    SELECT
                        u.*,
                        COUNT(k.key_id) AS keys_count,
                        COALESCE(SUM(
                            CASE
                                WHEN k.key_id IS NOT NULL
                                 AND k.missing_from_server_at IS NULL
                                 AND k.expire_at IS NOT NULL
                                 AND datetime(k.expire_at) > CURRENT_TIMESTAMP
                                THEN 1 ELSE 0
                            END
                        ), 0) AS active_keys_count
                    FROM users u
                    LEFT JOIN vpn_keys k ON k.user_id = u.telegram_id
                    WHERE (u.username LIKE ?)
                       OR (CAST(u.telegram_id AS TEXT) LIKE ?)
                    GROUP BY u.telegram_id
                    ORDER BY {order_by}
                    LIMIT ? OFFSET ?
                    """,
                    (q_like, q_like, per_page, offset),
                )
            else:
                cursor.execute("SELECT COUNT(*) FROM users")
                total = cursor.fetchone()[0] or 0
                cursor.execute(
                    f"""
                    SELECT
                        u.*,
                        COUNT(k.key_id) AS keys_count,
                        COALESCE(SUM(
                            CASE
                                WHEN k.key_id IS NOT NULL
                                 AND k.missing_from_server_at IS NULL
                                 AND k.expire_at IS NOT NULL
                                 AND datetime(k.expire_at) > CURRENT_TIMESTAMP
                                THEN 1 ELSE 0
                            END
                        ), 0) AS active_keys_count
                    FROM users u
                    LEFT JOIN vpn_keys k ON k.user_id = u.telegram_id
                    GROUP BY u.telegram_id
                    ORDER BY {order_by}
                    LIMIT ? OFFSET ?
                    """,
                    (per_page, offset),
                )
            users = [dict(row) for row in cursor.fetchall()]
            return users, total
    except sqlite3.Error as e:
        logging.error(f"Failed to get users paginated: {e}")
        return [], 0

def ban_user(telegram_id: int):
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE users SET is_banned = 1 WHERE telegram_id = ?", (telegram_id,))
            conn.commit()
    except sqlite3.Error as e:
        logging.error(f"Failed to ban user {telegram_id}: {e}")

def unban_user(telegram_id: int):
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE users SET is_banned = 0 WHERE telegram_id = ?", (telegram_id,))
            conn.commit()
    except sqlite3.Error as e:
        logging.error(f"Failed to unban user {telegram_id}: {e}")

def mark_user_unreachable(telegram_id: int, reason: str) -> bool:
    """Отметить пользователя как недоступного в Telegram.

    `reason` — 'blocked' (заблокировал бота) или 'deactivated' (аккаунт удалён/деактивирован).
    Пользователь будет исключён из последующих рассылок, пока не напишет боту снова
    (см. mark_user_reachable — вызывается автоматически при любом входящем сообщении/callback).
    """
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE users
                SET is_unreachable = 1,
                    unreachable_reason = ?,
                    unreachable_since = COALESCE(unreachable_since, CURRENT_TIMESTAMP)
                WHERE telegram_id = ?
                """,
                (reason, int(telegram_id)),
            )
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error(f"Failed to mark user {telegram_id} unreachable: {e}")
        return False

def mark_user_reachable(telegram_id: int) -> bool:
    """Снять отметку недоступности — пользователь снова взаимодействовал с ботом
    (значит, разблокировал его или его аккаунт снова активен)."""
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE users
                SET is_unreachable = 0, unreachable_reason = NULL, unreachable_since = NULL
                WHERE telegram_id = ? AND is_unreachable = 1
                """,
                (int(telegram_id),),
            )
            conn.commit()
            return cursor.rowcount > 0
    except sqlite3.Error as e:
        logging.error(f"Failed to mark user {telegram_id} reachable: {e}")
        return False


def delete_user_completely(user_id: int) -> bool:
    """Полностью удалить пользователя и все связанные с ним данные.

    :param user_id: Telegram ID пользователя (users.telegram_id, а также user_id в связанных таблицах).
    :return: True при успешном удалении, False при ошибке.
    """
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()

            # Сначала удалить сообщения поддержки по тикетам пользователя
            cursor.execute(
                "SELECT ticket_id FROM support_tickets WHERE user_id = ?",
                (user_id,),
            )
            support_ticket_ids = [int(row[0]) for row in cursor.fetchall() if row and row[0]]
            cursor.execute(
                """
                DELETE FROM support_messages
                WHERE ticket_id IN (
                    SELECT ticket_id FROM support_tickets WHERE user_id = ?
                )
                """,
                (user_id,),
            )

            # Удалить тикеты поддержки
            cursor.execute(
                "DELETE FROM support_tickets WHERE user_id = ?",
                (user_id,),
            )
            cursor.execute("DELETE FROM support_profiles WHERE user_id = ?", (user_id,))

            # Удалить неактивированные подарки, привязанные к ключам пользователя
            cursor.execute(
                """
                DELETE FROM user_gifts
                WHERE is_activated = 0 AND key_id IN (SELECT key_id FROM vpn_keys WHERE user_id = ?)
                """,
                (user_id,),
            )

            # Удалить мониторинг использования ключей (иначе останутся "осиротевшие"
            # записи, ссылающиеся на уже удалённые key_id ниже)
            cursor.execute(
                "DELETE FROM key_usage_monitor WHERE key_id IN (SELECT key_id FROM vpn_keys WHERE user_id = ?)",
                (user_id,),
            )

            # Удалить VPN-ключи пользователя
            cursor.execute(
                "DELETE FROM vpn_keys WHERE user_id = ?",
                (user_id,),
            )

            # Удалить записи о платёжных заявках и транзакциях
            cursor.execute(
                "DELETE FROM pending_transactions WHERE user_id = ?",
                (user_id,),
            )
            cursor.execute(
                "DELETE FROM transactions WHERE user_id = ?",
                (user_id,),
            )

            # Удалить историю по подарочным токенам и промокодам
            cursor.execute(
                "DELETE FROM gift_token_claims WHERE user_id = ?",
                (user_id,),
            )
            cursor.execute(
                "DELETE FROM promo_code_usages WHERE user_id = ?",
                (user_id,),
            )

            # Методы получения удаляем (это сохранённые реквизиты пользователя).
            # Заявки на вывод оставляем: у админа должна остаться история выплат
            # и незакрытые заявки, по которым сумма уже списана с реф. баланса.
            cursor.execute(
                "DELETE FROM referral_payout_methods WHERE user_id = ?",
                (user_id,),
            )

            # Удалить просроченные/неиспользованные заявки на вход через webapp
            cursor.execute(
                "DELETE FROM webapp_auth_requests WHERE user_id = ?",
                (user_id,),
            )

            # Удалить статус и историю прохождения капчи — иначе при повторной
            # регистрации того же telegram_id (после "удаления") has_passed_captcha()
            # найдёт старую запись и капча будет молча пропущена.
            cursor.execute(
                "DELETE FROM user_captcha_status WHERE user_id = ?",
                (user_id,),
            )
            cursor.execute(
                "DELETE FROM captcha_challenges WHERE user_id = ?",
                (user_id,),
            )
            cursor.execute("DELETE FROM utm_visits WHERE user_id = ?", (user_id,))

            cursor.execute(
                "DELETE FROM referral_intents WHERE user_id = ? OR referrer_id = ?", (user_id, user_id)
            )
            # Удалённый аккаунт не должен передавать личный процент при повторной регистрации.
            cursor.execute("DELETE FROM referral_tier_state WHERE user_id=?", (user_id,))
            cursor.execute("DELETE FROM referral_paid_periods WHERE user_id=?", (user_id,))
            cursor.execute("DELETE FROM referral_tier_events WHERE user_id=?", (user_id,))
            cursor.execute("DELETE FROM referral_balance_changes WHERE user_id=?", (user_id,))
            cursor.execute("UPDATE referral_rewards SET invitee_id=NULL WHERE invitee_id=?", (user_id,))
            # Обнулить ссылки на этого пользователя как реферала
            cursor.execute(
                "UPDATE users SET referred_by = NULL WHERE referred_by = ?",
                (user_id,),
            )

            # Ссылка удалённого аккаунта не должна перейти к новому владельцу:
            # 0 сохраняет резерв виртуального ID без действующего получателя.
            cursor.execute("UPDATE referral_aliases SET target_id = 0 WHERE target_id = ?", (user_id,))
            if is_email_only_user(user_id):
                cursor.execute(
                    "INSERT OR IGNORE INTO referral_aliases (old_id, target_id) "
                    "SELECT telegram_id, 0 FROM users WHERE telegram_id = ?",
                    (user_id,),
                )

            # Удалить самого пользователя (по telegram_id)
            cursor.execute(
                "DELETE FROM users WHERE telegram_id = ?",
                (user_id,),
            )

            conn.commit()
            for ticket_id in support_ticket_ids:
                _cleanup_ticket_media(ticket_id)
            logger.info("User %s fully deleted with all related data", user_id)
            return True
    except sqlite3.Error as e:
        logger.error("Failed to delete user %s completely: %s", user_id, e)
        return False


def _registration_age_seconds(reg_date_raw) -> float | None:
    """Возраст аккаунта в секундах, либо None если даты нет / она не парсится."""
    if not reg_date_raw:
        return None
    try:
        reg_dt = datetime.fromisoformat(str(reg_date_raw).replace("Z", "+00:00"))
        if reg_dt.tzinfo is None:
            reg_dt = reg_dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - reg_dt).total_seconds()
    except Exception:
        return None


def get_seller_user(user_id: int) -> dict | None:
    """Вернуть данные продавца (франшиза/партнёрская скидка) для пользователя.

    В текущей версии проекта отдельной "seller"-подсистемы нет (есть колонки-заглушки
    users.seller_active/seller_sale, по умолчанию выключены), функция возвращает
    запись пользователя, если seller_active включён вручную в БД, иначе None.
    """
    try:
        user = get_user(user_id)
        if user and user.get('seller_active'):
            return user
        return None
    except Exception as e:
        logger.error(f"Failed to get seller user {user_id}: {e}")
        return None


def get_user_by_email(email: str) -> dict | None:
    """Найти локального пользователя webapp по email (для входа по email+паролю)."""
    norm = _normalize_email(email)
    if not norm:
        return None
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT * FROM users WHERE auth_email = ?", (norm,))
            row = cur.fetchone()
            return dict(row) if row else None
    except Exception as e:
        logger.error(f"Failed to get user by email {email}: {e}")
        return None


def create_user_by_email(email: str, password: str) -> dict | None:
    """Создать "виртуального" (не привязанного к Telegram) пользователя webapp по email+паролю.

    Использует псевдо-telegram_id с префиксом 999, чтобы не пересекаться с реальными
    Telegram ID (см. handlers.py: str(user_id).startswith("999") — признак несинхронизированного аккаунта).
    Пароль сохраняется в виде хэша (см. hash_password/verify_password).
    Аккаунт создаётся неподтверждённым (email_verified=0) до прохождения проверки кода.
    """
    norm = normalize_auth_email(email)
    if not norm:
        return None
    try:
        password_hash = hash_password(password)
        with sqlite3.connect(DB_FILE) as conn:
            cur = conn.cursor()
            # Не выдаём повторно ID из уже опубликованных ссылок, даже если
            # последний email-аккаунт перенесён на Telegram.
            cur.execute("BEGIN IMMEDIATE")
            cur.execute(
                """
                SELECT MAX(id) FROM (
                    SELECT MAX(telegram_id) AS id FROM users WHERE telegram_id BETWEEN :lo AND :hi
                    UNION ALL
                    SELECT MAX(old_id) FROM referral_aliases WHERE old_id BETWEEN :lo AND :hi
                )
                """,
                {"lo": EMAIL_ONLY_TELEGRAM_ID_MIN, "hi": EMAIL_ONLY_TELEGRAM_ID_MAX},
            )
            next_id = (cur.fetchone()[0] or EMAIL_ONLY_TELEGRAM_ID_MIN) + 1
            if next_id > EMAIL_ONLY_TELEGRAM_ID_MAX:
                logger.error("Email-only Telegram ID range exhausted")
                return None
            registered_at = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
            cur.execute(
                """
                INSERT INTO users (telegram_id, username, agreed_to_terms, auth_email, auth_pass, email_verified, registration_date)
                VALUES (?, ?, 1, ?, ?, 0, ?)
                """,
                (next_id, norm.split('@')[0], norm, password_hash, registered_at),
            )
            conn.commit()
        return get_user(next_id)
    except Exception as e:
        logger.error(f"Failed to create user by email {email}: {e}")
        return None


def link_telegram_to_email_user(email_user_id: int, tg_id: int, tg_username: str | None = None):
    """Перенести email-аккаунт на реальный Telegram id.

    Возвращает True либо текст ошибки.
    """
    try:
        email_user_id = int(email_user_id)
        tg_id = int(tg_id)
    except (TypeError, ValueError):
        return "Некорректный идентификатор"
    if not is_email_only_user(email_user_id):
        return "Telegram уже привязан"
    if tg_id <= 0 or tg_id > 2**63 - 1 or is_email_only_user(tg_id):
        return "Некорректный идентификатор"
    username = (tg_username or "").strip() or None
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("PRAGMA foreign_keys = OFF")
            cursor.execute("BEGIN IMMEDIATE")
            if cursor.execute("SELECT 1 FROM users WHERE telegram_id = ?", (tg_id,)).fetchone():
                return "Этот Telegram уже зарегистрирован"
            cursor.execute(
                """
                UPDATE users SET telegram_id = ?, username = COALESCE(?, username),
                    referred_by = CASE WHEN referred_by IN (?, ?) THEN NULL ELSE referred_by END
                WHERE telegram_id = ?
                """,
                (tg_id, username, email_user_id, tg_id, email_user_id),
            )
            if cursor.rowcount != 1:
                return "Пользователь не найден"
            cursor.execute(
                "UPDATE users SET referred_by = ? WHERE referred_by = ?",
                (tg_id, email_user_id),
            )
            cursor.execute(
                "INSERT INTO referral_aliases (old_id, target_id) VALUES (?, ?)",
                (email_user_id, tg_id),
            )
            tables = [
                row[0]
                for row in cursor.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            ]
            for table in tables:
                if table == "users" or table.startswith("sqlite_"):
                    continue
                if table == "referral_intents":
                    # До регистрации Telegram мог получить свою ссылку. При
                    # конфликте сохраняем действующий выбор email-аккаунта.
                    cursor.execute(
                        "DELETE FROM referral_intents WHERE user_id IN (?, ?) "
                        "AND (expires_at <= CURRENT_TIMESTAMP OR referrer_id IN (?, ?))",
                        (email_user_id, tg_id, email_user_id, tg_id),
                    )
                    cursor.execute(
                        "DELETE FROM referral_intents WHERE user_id = ? "
                        "AND EXISTS (SELECT 1 FROM referral_intents WHERE user_id = ?)",
                        (tg_id, email_user_id),
                    )
                if table == "vpn_key_counters":
                    # После удаления прежнего Telegram-аккаунта его счётчик остаётся.
                    cursor.execute(
                        """
                        INSERT INTO vpn_key_counters (user_id, last_key_number)
                        SELECT ?, last_key_number FROM vpn_key_counters WHERE user_id = ?
                        ON CONFLICT(user_id) DO UPDATE SET last_key_number = MAX(last_key_number, excluded.last_key_number)
                        """,
                        (tg_id, email_user_id),
                    )
                    cursor.execute("DELETE FROM vpn_key_counters WHERE user_id = ?", (email_user_id,))
                    continue
                columns = {
                    row[1]
                    for row in cursor.execute(f"PRAGMA table_info({table})").fetchall()
                }
                for column in (
                    "user_id", "telegram_id", "from_user_id", "activated_by_user_id",
                    "consumed_by_user_id", "owner_telegram_id", "referrer_id", "invitee_id",
                ):
                    if column in columns:
                        cursor.execute(
                            f"UPDATE {table} SET {column} = ? WHERE {column} = ?",
                            (tg_id, email_user_id),
                        )
        return True
    except sqlite3.Error as e:
        logger.error("Failed to link telegram %s to email user %s: %s", tg_id, email_user_id, e)
        return "Ошибка базы данных"
