"""Партнёрские уровни. Изменение уровня и расчёт выплаты видят один снимок БД."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from . import database, referral_operations, referral_periods
from .db.referral import credit_reward


DEFAULT_LEVELS = (
    ("Бронза", "🥉", 0, 10), ("Серебро", "🥈", 10, 12),
    ("Золото", "🥇", 50, 15), ("Платина", "💎", 100, 17),
    ("Алмаз", "👑", 250, 20), ("Мастер", "🔥", 500, 25),
    ("Легенда", "🏆", 1000, 30),
)


def initialize(conn):
    """Выполняется после миграции ключей. Старые начисления не пересчитываем."""
    conn.execute("""CREATE TABLE IF NOT EXISTS referral_levels (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, emoji TEXT NOT NULL,
        threshold INTEGER NOT NULL UNIQUE CHECK (threshold >= 0),
        percentage REAL NOT NULL CHECK (percentage BETWEEN 0 AND 100))""")
    if not conn.execute("SELECT 1 FROM referral_levels LIMIT 1").fetchone():
        conn.executemany("INSERT INTO referral_levels(name, emoji, threshold, percentage) VALUES (?,?,?,?)",
                         DEFAULT_LEVELS)
    conn.execute("""CREATE TABLE IF NOT EXISTS referral_tier_state (
        user_id INTEGER PRIMARY KEY, level_id INTEGER NOT NULL, below_since TIMESTAMP,
        override_percent REAL CHECK (override_percent BETWEEN 0 AND 100))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS referral_tier_events (
        id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, event TEXT NOT NULL,
        old_level TEXT, new_level TEXT, active_count INTEGER NOT NULL, percentage REAL NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, notify INTEGER NOT NULL DEFAULT 0,
        grace_until TIMESTAMP)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tier_events_user ON referral_tier_events(user_id,id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tier_events_pending ON referral_tier_events(id) WHERE notify=1")
    conn.execute("""CREATE TABLE IF NOT EXISTS referral_rewards (
        payment_id TEXT NOT NULL, kind TEXT NOT NULL, referrer_id INTEGER NOT NULL,
        amount REAL NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(payment_id,kind))""")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(referral_rewards)")}
    for name, kind in (("invitee_id", "INTEGER"), ("base_amount", "REAL"),
                       ("percentage", "REAL"), ("level_name", "TEXT")):
        if name not in columns:
            conn.execute(f"ALTER TABLE referral_rewards ADD COLUMN {name} {kind}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rewards_owner ON referral_rewards(referrer_id,created_at)")
    # Нулевая ставка или пауза программы тоже являются окончательным решением.
    conn.execute("""CREATE TABLE IF NOT EXISTS referral_settlements (
        payment_id TEXT PRIMARY KEY NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
    referral_periods.initialize(conn)
    referral_operations.initialize(conn)


@contextmanager
def _connection(write=False):
    with closing(sqlite3.connect(database.DB_FILE, timeout=15)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn


def _boolean(value):
    return str(value).strip().lower() in ("true", "1", "yes", "on", "y")


def notifications_enabled():
    value = database.get_setting("referral_notifications")
    return value is None or _boolean(value)


def _percent(value):
    try:
        number = Decimal(str(value).strip().replace(",", "."))
        if number.is_finite() and 0 <= number <= 100 and number == number.quantize(Decimal(".01")):
            return float(number)
    except InvalidOperation:
        pass
    raise ValueError("Укажите процент от 0 до 100, не более двух знаков после запятой.")


def _integer(value, max_value=2**63 - 1):
    text = str(value).strip()
    if not text.isdecimal() or len(text) > 19 or int(text) > max_value:
        raise ValueError(f"Требуется целое число от 0 до {max_value}.")
    return int(text)


def _config(conn):
    raw = dict(conn.execute("""SELECT key,value FROM bot_settings WHERE key IN
        ('enable_referrals','referral_mode','referral_percentage','referral_grace_days',
         'referral_notifications','referral_revision')""").fetchall())
    try:
        percentage = _percent(raw.get("referral_percentage", 10))
    except ValueError:
        percentage = 0.0
    return dict(enabled=_boolean(raw.get("enable_referrals", True)),
                mode=raw.get("referral_mode", "legacy"),
                percentage=percentage, grace_days=int(raw.get("referral_grace_days", 7)),
                notifications=_boolean(raw.get("referral_notifications", True)),
                revision=int(raw.get("referral_revision", 0)),
                levels=[dict(r) for r in conn.execute("SELECT * FROM referral_levels ORDER BY threshold")])


def config():
    with _connection() as conn:
        return _config(conn)


def update_legacy(changes: dict[str, str], revision: int) -> bool:
    """Устаревшие кнопки Telegram не должны менять опубликованную в панели программу."""
    allowed = {
        "enable_referrals", "enable_referral_days_bonus", "referral_reward_type",
        "enable_fixed_referral_bonus", "referral_percentage", "fixed_referral_bonus_amount",
        "referral_on_start_referrer_amount", "minimum_withdrawal", "referral_discount",
    }
    if not changes or not changes.keys() <= allowed:
        raise ValueError("Неизвестная настройка классической программы.")
    with _connection(True) as conn:
        cfg = _config(conn)
        if cfg["mode"] != "legacy" or cfg["revision"] != revision:
            return False
        values = {**changes, "referral_revision": str(revision + 1)}
        conn.executemany("INSERT OR REPLACE INTO bot_settings(key,value) VALUES (?,?)", values.items())
        return True


def _validated_levels(levels, existing):
    result, seen = [], set()
    for item in levels:
        name, emoji = (str(item.get(k) or "").strip() for k in ("name", "emoji"))
        if not name or len(name) > 40 or len(emoji) > 12 or any(
            ord(c) < 32 or c in "<>&" for c in name + emoji
        ):
            raise ValueError("Проверьте название (1–40 символов) и значок уровня.")
        key = item.get("id")
        if key not in (None, ""):
            key = _integer(key)
            if key not in existing or key in seen:
                raise ValueError("Уровень не найден или указан дважды.")
            seen.add(key)
        result.append((key or None, name, emoji, _integer(item.get("threshold")), _percent(item.get("percentage"))))
    result.sort(key=lambda r: r[3])
    if not result or result[0][3] != 0:
        raise ValueError("Первый уровень должен начинаться с нуля.")
    for prev, cur in zip(result, result[1:]):
        if cur[3] == prev[3] or cur[4] < prev[4]:
            raise ValueError("Пороги должны быть уникальны, процент не может снижаться с ростом уровня.")
    return result


def validate_config(data, before):
    """Одинаковые ограничения у предварительного расчёта и публикации."""
    if _integer(data.get("revision")) != before["revision"]:
        raise ValueError("Настройки уже изменились. Обновите страницу.")
    if data.get("mode") not in ("legacy", "percent", "tiered"):
        raise ValueError("Неизвестный режим программы.")
    levels = _validated_levels(data.get("levels") or [], {r["id"] for r in before["levels"]})
    return {
        **data,
        "grace_days": _integer(data["grace_days"], 365),
        "percentage": _percent(data["percentage"]),
        "levels": [dict(id=i, name=n, emoji=e, threshold=t, percentage=p) for i,n,e,t,p in levels],
    }


def save_config(data):
    """Обновить всю шкалу или ничего. Не трогает настройки вывода и старых бонусов."""
    with _connection(True) as conn:
        before = _config(conn)
        data = validate_config(data, before)
        mode = data["mode"]
        existing = {r["id"]: r for r in before["levels"]}
        values = {
            "enable_referrals": str(_boolean(data["enabled"])).lower(),
            "referral_mode": mode,
            "referral_percentage": str(data["percentage"]),
            "referral_grace_days": str(data["grace_days"]),
            "referral_notifications": str(_boolean(data["notifications"])).lower(),
            "referral_revision": str(before["revision"] + 1),
        }
        conn.executemany("INSERT OR REPLACE INTO bot_settings(key,value) VALUES (?,?)", values.items())
        # Сохранить ID при перестановке порогов без промежуточных конфликтов UNIQUE.
        conn.execute("DELETE FROM referral_levels")
        conn.executemany("""INSERT INTO referral_levels(id,name,emoji,threshold,percentage)
                         VALUES (:id,:name,:emoji,:threshold,:percentage)""", data["levels"])
        after = _config(conn)
        # Уведомление содержит снимок названия, ставки и даты пересмотра.
        # После смены условий нельзя рассылать старые условия из очереди.
        if (not after["enabled"] or not after["notifications"] or mode != "tiered"
                or before["levels"] != after["levels"] or before["grace_days"] != after["grace_days"]):
            conn.execute("UPDATE referral_tier_events SET notify=0 WHERE notify=1")
        if after["enabled"] and mode == "tiered":
            reset = not before["enabled"] or before["mode"] != "tiered" or (
                [(r["id"], r["threshold"]) for r in before["levels"]] !=
                [(r["id"], r["threshold"]) for r in after["levels"]]
            )
            _refresh_all(conn, after, reset=reset, previous=existing)


def _now(conn):
    return conn.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]


def _count(conn, uid):
    return conn.execute(f"SELECT COUNT(*) FROM ({referral_periods.ACTIVE_FOR_REFERRER_SQL})", (uid,)).fetchone()[0]


def _event(conn, uid, event, old, new, count, rate, notify=False, until=None):
    conn.execute("""INSERT INTO referral_tier_events
        (user_id,event,old_level,new_level,active_count,percentage,notify,grace_until)
        VALUES (?,?,?,?,?,?,?,?)""",
        (uid, event, old["name"], new["name"], count, rate, int(notify), until))


def _resolve(conn, uid, cfg, count, now, *, reset=False, previous=None, state=None, persist=True):
    """Льготный период привязан к первой проверке ниже порога, не к каждому запуску."""
    levels = cfg["levels"]
    target = next(r for r in reversed(levels) if r["threshold"] <= count)
    if state is None:
        state = conn.execute("SELECT * FROM referral_tier_state WHERE user_id=?", (uid,)).fetchone()
    override = state["override_percent"] if state else None
    current = next((r for r in levels if state and state["level_id"] == r["id"]), levels[0])
    old = previous.get(state["level_id"], current) if state and previous else current
    since = state["below_since"] if state else None
    level, event, until = target, None, None
    if reset:
        since = None
    elif target["threshold"] < current["threshold"]:
        since = since or now
        until = str(datetime.fromisoformat(since) + timedelta(days=cfg["grace_days"]))
        if now >= until:
            event, since, until = "down", None, None
        else:
            level = current
            if not state["below_since"]:
                event = "warning"
    else:
        if target["threshold"] > current["threshold"]:
            event = "up"
        elif since:
            event = "restored"
        since = None
    rate = override if override is not None else level["percentage"]
    if persist:
        if not state or (state["level_id"], state["below_since"]) != (level["id"], since):
            conn.execute("""INSERT INTO referral_tier_state(user_id,level_id,below_since) VALUES (?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET level_id=excluded.level_id,below_since=excluded.below_since""",
                (uid, level["id"], since))
        if previous and old != level and not event:
            event = "config"
        if event:
            _event(conn, uid, event, old, level, count, rate,
                   cfg["notifications"] and event != "config", until)
    higher = next((r for r in levels if r["threshold"] > level["threshold"]), None)
    return dict(level=level, percentage=rate, override=override, grace_until=until, next_level=higher)


def _refresh_all(conn, cfg, *, reset=False, previous=None):
    # Один проход по оплаченным периодам для всех партнёров. Учитывать и тех,
    # у кого отвязали последнего реферала во время действия высокого уровня.
    rows = conn.execute(f"""WITH active AS ({referral_periods.ACTIVE_SQL}),
        counts AS (SELECT u.referred_by AS uid, COUNT(a.user_id) AS n FROM users u
        LEFT JOIN active a ON a.user_id=u.telegram_id
        WHERE u.referred_by IS NOT NULL AND u.referred_by!=u.telegram_id GROUP BY u.referred_by)
        SELECT p.telegram_id AS uid,COALESCE(c.n,0) AS n,s.* FROM users p
        LEFT JOIN counts c ON c.uid=p.telegram_id LEFT JOIN referral_tier_state s ON s.user_id=p.telegram_id
        WHERE c.uid IS NOT NULL OR s.user_id IS NOT NULL""").fetchall()
    now = _now(conn)
    for r in rows:
        _resolve(conn, r["uid"], cfg, r["n"], now, reset=reset, previous=previous,
                 state=r if r["user_id"] is not None else None)


def refresh():
    with _connection(True) as conn:
        cfg = _config(conn)
        if cfg["enabled"] and cfg["mode"] == "tiered":
            _refresh_all(conn, cfg)


def _partner(conn, user_id):
    row = conn.execute("""SELECT p.telegram_id FROM users u JOIN users p ON p.telegram_id=u.referred_by
        WHERE u.telegram_id=? AND p.telegram_id!=u.telegram_id AND p.telegram_id>0""", (user_id,)).fetchone()
    return row[0] if row else None


def refresh_for_user(user_id):
    """При применении автопродления сумма уже списана с основного баланса."""
    with _connection(True) as conn:
        cfg = _config(conn)
        if cfg["enabled"] and cfg["mode"] == "tiered":
            uid = _partner(conn, user_id)
            if uid:
                _resolve(conn, uid, cfg, _count(conn, uid), _now(conn))


def settle(payment_id, user_id, price, method, action, *, key_id=None, days=None, delivered_until_ms=None):
    """Учитывать успешно выданный оплаченный срок перед выбором процента.

    Комиссия с денег, зачисленных на баланс, возникает при пополнении, не при
    расходе. Покупка с основного баланса влияет на число активных подписок.
    """
    method = (method or "").strip().lower()
    base = Decimal(str(price))
    if (not payment_id or not payment_id.strip() or not base.is_finite() or base <= 0 or
            action not in ("new", "extend", "gift", "top_up") or
            method in ("referralbalance", "referral_balance", "referral_transfer", "referral_payout",
                       "trial", "free", "admin", "promo", "gift")):
        return None
    pid = payment_id.strip()
    kind = "topup" if action == "top_up" else "purchase"
    with _connection(True) as conn:
        cfg = _config(conn)
        if cfg["mode"] != "legacy" and method not in referral_periods.PAID_METHODS:
            return None
        if not conn.execute("""INSERT INTO referral_settlements(payment_id)
                SELECT ? WHERE NOT EXISTS(SELECT 1 FROM referral_rewards WHERE payment_id=?)
                ON CONFLICT(payment_id) DO NOTHING""", (pid, pid)).rowcount:
            return None
        now = _now(conn)
        if action in ("new", "extend") and method in referral_periods.PAID_METHODS:
            referral_periods.record(conn, payment_id=pid, user_id=user_id, key_id=key_id, days=days,
                                    now=now, delivered_until_ms=delivered_until_ms)
        uid = _partner(conn, user_id)
        if not uid or not cfg["enabled"]:
            return None
        rate, level_name = cfg["percentage"], None
        fixed = None
        if cfg["mode"] == "tiered":
            info = _resolve(conn, uid, cfg, _count(conn, uid), now)
            rate, level_name = info["percentage"], info["level"]["name"]
        elif cfg["mode"] == "legacy":
            legacy = dict(conn.execute("""SELECT key,value FROM bot_settings WHERE key IN
                ('referral_reward_type','fixed_referral_bonus_amount')""").fetchall())
            if legacy.get("referral_reward_type") == "fixed_start_referrer":
                return None
            if legacy.get("referral_reward_type") == "fixed_purchase":
                fixed = Decimal(legacy.get("fixed_referral_bonus_amount") or "50")
                rate = None
        if method == "balance":
            return None
        amount = (base * Decimal(str(rate)) / 100 if fixed is None else fixed).quantize(Decimal(".01"))
        if not amount.is_finite() or amount <= 0:
            return None
        status = credit_reward(conn, pid, kind, uid, float(amount), invitee_id=user_id,
                               base_amount=float(base), percentage=rate, level_name=level_name)
        if status == database.REFERRAL_REWARD_ACCRUED:
            return dict(user_id=uid, amount=float(amount), percentage=rate, notify=cfg["notifications"])
    return None


def claim_notifications(limit=50):
    """Забрать события один раз, не удерживая транзакцию при обращении к Telegram."""
    with _connection(True) as conn:
        cfg = _config(conn)
        if not cfg["enabled"] or not cfg["notifications"] or cfg["mode"] != "tiered":
            return []
        events = conn.execute("""SELECT e.* FROM referral_tier_events e WHERE notify=1
            ORDER BY id LIMIT ?""", (limit,)).fetchall()
        conn.executemany("UPDATE referral_tier_events SET notify=0 WHERE id=?", [(e["id"],) for e in events])
        return [dict(e) for e in events]


def set_override(user_id, percentage_or_None):
    uid = _integer(user_id)
    value = None if percentage_or_None is None else _percent(percentage_or_None)
    with _connection(True) as conn:
        if not conn.execute("SELECT 1 FROM users WHERE telegram_id=?", (uid,)).fetchone():
            raise ValueError("Пользователь не найден.")
        cfg = _config(conn)
        count = _count(conn, uid)
        info = _resolve(conn, uid, cfg, count, _now(conn), reset=cfg["mode"] != "tiered" or not cfg["enabled"])
        if info["override"] != value:
            conn.execute("UPDATE referral_tier_state SET override_percent=? WHERE user_id=?", (value, uid))
            conn.execute("UPDATE referral_tier_events SET notify=0 WHERE user_id=? AND notify=1", (uid,))
            level = info["level"]
            _event(conn, uid, "override", level, level, count,
                   value if value is not None else level["percentage"])


def summary(user_id):
    with _connection() as conn:
        cfg = _config(conn)
        active = _count(conn, user_id)
        tiered = cfg["mode"] == "tiered"
        info = _resolve(conn, user_id, cfg, active, _now(conn), persist=False, reset=not tiered)
        if not tiered:
            info["percentage"] = cfg["percentage"]
        row = conn.execute("""SELECT referral_balance,referral_balance_all,
            (SELECT COUNT(*) FROM users WHERE referred_by=?) AS total,
            (SELECT SUM(amount) FROM referral_withdrawal_requests WHERE user_id=? AND status='paid') AS paid,
            (SELECT SUM(amount) FROM referral_rewards WHERE referrer_id=?
                AND created_at>=datetime('now','+3 hours','start of month','-3 hours')) AS monthly
            FROM users WHERE telegram_id=?""", (user_id,) * 4).fetchone()
        if not row:
            raise ValueError("Пользователь не найден.")
        return {**cfg, **info, "active_count": active, "total_count": row["total"],
                "available": row["referral_balance"] or 0, "earned": row["referral_balance_all"] or 0,
                "withdrawn": row["paid"] or 0, "earned_month": row["monthly"] or 0}


def _page(sql, user_id, page, limit):
    page, limit = max(1, min(int(page), 10**9)), max(1, min(int(limit), 50))
    with _connection() as conn:
        rows = conn.execute(sql, (user_id, limit+1, (page-1)*limit)).fetchall()
    return dict(items=[dict(r) for r in rows[:limit]], page=page, has_more=len(rows) > limit)


def history(user_id, page=1, limit=10):
    result = _page(referral_operations.HISTORY_SQL, user_id, page, limit)
    for item in result["items"]:
        referral_operations.describe(item)
    return result


def invitees(user_id, page=1, limit=10):
    result = _page(f"""WITH active AS ({referral_periods.ACTIVE_FOR_REFERRER_SQL})
        SELECT ROW_NUMBER() OVER (ORDER BY registration_date,telegram_id) AS number,
        registration_date AS registered_at,telegram_id IN (SELECT user_id FROM active) AS active
        FROM users WHERE referred_by=?1 ORDER BY number DESC LIMIT ? OFFSET ?""", user_id, page, limit)
    for item in result["items"]:
        item["active"] = bool(item["active"])
    return result


def ranking(user_id):
    with _connection() as conn:
        rows = conn.execute(f"""WITH ranked AS (
            SELECT u.referred_by AS uid,COUNT(*) AS n,ROW_NUMBER() OVER
            (ORDER BY COUNT(*) DESC,u.referred_by) AS place FROM users u
            JOIN ({referral_periods.ACTIVE_SQL}) a ON a.user_id=u.telegram_id
            JOIN users p ON p.telegram_id=u.referred_by WHERE u.referred_by!=u.telegram_id
            GROUP BY u.referred_by)
            SELECT * FROM ranked WHERE place<=5 OR uid=? ORDER BY place""", (user_id,)).fetchall()
    me = next((r for r in rows if r["uid"] == user_id), None)
    return dict(rank=me["place"] if me else None, count=me["n"] if me else 0,
                top=[dict(name=f"Партнёр •••{str(r['uid'])[-3:]}", count=r["n"]) for r in rows[:5]])
