"""Telegram raffle: one award event per fulfilled payment, one persisted draw."""

import asyncio
import logging
import math
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from html import escape

from shop_bot.data_manager import database

logger = logging.getLogger(__name__)
DEFAULTS = {
    "title": "Розыгрыш",
    "description": "Участвуйте в розыгрыше: получайте билеты за подписки и приглашения.",
    "prizes": "",
    "help_text": "Билеты начисляются после подтверждения оплаты. Свои номера можно посмотреть в разделе «Мои билеты».",
    "purchase_tickets": 1,
    "gift_tickets": 2,
    "invite_tickets": 2,
    "winner_count": 1,
}
TEXT_LIMITS = {"title": 70, "description": 270, "prizes": 330, "help_text": 340}
MONTHLY_TICKET_DAYS = 30
ENABLED_SETTING = "contests_enabled"
UI_HIDDEN_SETTING = "contest_ui_hidden"
TICKET_STATUSES = {
    "participating": "Участвует",
    "not_participating": "Не участвует",
    "won": "Выиграл",
}
TICKET_REASONS = {
    "purchase": "Покупка",
    "gift": "Подарок",
    "invite": "Приглашение",
}
TICKETS_PAGE_SIZE = 10


def module_enabled(conn=None) -> bool:
    """Read the switch in the caller's transaction, including after acquiring the write lock."""
    if conn is None:
        try:
            with closing(sqlite3.connect(database.DB_FILE, timeout=5)) as db:
                return module_enabled(db)
        except sqlite3.Error:
            logger.exception("Cannot read the contest switch; skipping contest operations")
            return False
    row = conn.execute("SELECT value FROM bot_settings WHERE key=?", (ENABLED_SETTING,)).fetchone()
    # Existing installations have no switch until the next settings initialization.
    return row is None or str(row[0]).strip().lower() in {"1", "true", "yes", "on"}


def buttons_hidden() -> bool:
    """Saved display preference, independent of whether contests are running."""
    value = str(database.get_setting(UI_HIDDEN_SETTING) or "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def ui_hidden() -> bool:
    return not module_enabled() or buttons_hidden()


def set_ui_hidden(hidden: bool) -> None:
    database.update_settings_block({UI_HIDDEN_SETTING: "true" if hidden else "false"})


def is_contest_callback(value) -> bool:
    text = str(value or "")
    return text == "contest" or text.startswith("contest:")


SCHEMA = """
CREATE TABLE IF NOT EXISTS raffle_contests (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL, description TEXT NOT NULL, prizes TEXT NOT NULL, help_text TEXT NOT NULL,
    purchase_tickets INTEGER NOT NULL, gift_tickets INTEGER NOT NULL, invite_tickets INTEGER NOT NULL,
    winner_count INTEGER NOT NULL,
    starts_at INTEGER NOT NULL, ends_at INTEGER NOT NULL, draw_at INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0, drawn_at INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS raffle_only_one_enabled ON raffle_contests(enabled) WHERE enabled=1;
CREATE TABLE IF NOT EXISTS raffle_events (
    payment_id TEXT PRIMARY KEY, contest_id INTEGER NOT NULL REFERENCES raffle_contests(id),
    buyer_id INTEGER NOT NULL, action TEXT NOT NULL, awarded_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS raffle_tickets (
    number INTEGER PRIMARY KEY AUTOINCREMENT, contest_id INTEGER NOT NULL REFERENCES raffle_contests(id),
    user_id INTEGER NOT NULL, payment_id TEXT NOT NULL REFERENCES raffle_events(payment_id),
    reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'participating'
);
CREATE INDEX IF NOT EXISTS raffle_tickets_owner ON raffle_tickets(contest_id, user_id, number);
CREATE TABLE IF NOT EXISTS raffle_winners (
    contest_id INTEGER NOT NULL REFERENCES raffle_contests(id), place INTEGER NOT NULL,
    ticket INTEGER NOT NULL REFERENCES raffle_tickets(number), user_id INTEGER NOT NULL,
    PRIMARY KEY (contest_id, place), UNIQUE (contest_id, user_id)
);
"""

# Preserve labels already shown to users. New contests start at ticket #1.
NUMBERING_AND_NOTICES = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS raffle_ticket_numbers (
    ticket_id INTEGER PRIMARY KEY REFERENCES raffle_tickets(number),
    contest_id INTEGER NOT NULL REFERENCES raffle_contests(id),
    label INTEGER NOT NULL,
    UNIQUE (contest_id, label)
);
INSERT OR IGNORE INTO raffle_ticket_numbers(ticket_id, contest_id, label)
    SELECT number, contest_id, number FROM raffle_tickets;
CREATE TABLE IF NOT EXISTS raffle_draw_notices (
    contest_id INTEGER PRIMARY KEY REFERENCES raffle_contests(id),
    retry_at INTEGER NOT NULL,
    sent_at INTEGER
);
COMMIT;
"""


@contextmanager
def _db(write=False):
    conn = sqlite3.connect(database.DB_FILE, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        # A new database starts without a contest, and has no historical backfill.
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='raffle_winners'"
        ).fetchone():
            conn.executescript(SCHEMA)
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='raffle_draw_notices'"
        ).fetchone():
            conn.executescript(NUMBERING_AND_NOTICES)
        conn.execute(
            """CREATE TABLE IF NOT EXISTS raffle_winner_notices (
                contest_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                place INTEGER NOT NULL,
                ticket INTEGER NOT NULL,
                bot_done INTEGER NOT NULL DEFAULT 0,
                email_done INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (contest_id, user_id)
            )"""
        )
        _ensure_ticket_storage(conn)
        _ensure_ticket_rules(conn)
        if write:
            conn.execute("BEGIN IMMEDIATE")
        with conn:
            yield conn
    finally:
        conn.close()


def set_module_enabled(enabled: bool, *, confirm_draw=None):
    """Pause without changing individual schedules or consuming queued notices."""
    with _db(write=True) as conn:
        if enabled and not module_enabled(conn):
            due = conn.execute(
                """SELECT id, draw_at FROM raffle_contests
                   WHERE enabled=1 AND drawn_at IS NULL AND draw_at<=?""",
                (int(time.time()),),
            ).fetchone()
            if due and confirm_draw != f"{due['id']}:{due['draw_at']}":
                raise ValueError("Срок розыгрыша уже наступил. Подтвердите розыгрыш или измените дату.")
        conn.execute(
            "INSERT OR REPLACE INTO bot_settings(key, value) VALUES (?, ?)",
            (ENABLED_SETTING, "true" if enabled else "false"),
        )


def save(contest_id, data, enabled, *, now=None, ticket_rules=None):
    now = int(time.time()) if now is None else now
    fields = (*DEFAULTS, "starts_at", "ends_at", "draw_at")
    values = {}
    for field in TEXT_LIMITS:
        values[field] = data[field].strip()
        if len(values[field]) > TEXT_LIMITS[field]:
            raise ValueError("Текст превышает допустимую длину.")
    if not values["title"]:
        raise ValueError("Укажите название конкурса.")
    for field in fields[len(TEXT_LIMITS) :]:
        values[field] = int(data[field])
    if not 0 < values["starts_at"] < values["ends_at"] <= values["draw_at"]:
        raise ValueError(
            "Начало должно быть раньше окончания, а розыгрыш — не раньше окончания."
        )
    if (
        not 1 <= values["winner_count"] <= 50
        or not 0 <= values["purchase_tickets"] <= 20
        or any(not 0 <= values[key] <= 20 for key in ("gift_tickets", "invite_tickets"))
    ):
        raise ValueError(
            "Победителей: 1–50. Билетов за покупку, подарок или приглашение: 0–20."
        )
    rules = None if ticket_rules is None else _normalize_ticket_rules(ticket_rules)
    with _db(write=True) as conn:
        current = None
        if contest_id is not None:
            current = conn.execute(
                "SELECT * FROM raffle_contests WHERE id=?", (contest_id,)
            ).fetchone()
            if not current or current["drawn_at"] is not None:
                raise ValueError("Этот конкурс уже разыгран или не найден.")
            if conn.execute(
                "SELECT 1 FROM raffle_events WHERE contest_id=? LIMIT 1", (contest_id,)
            ).fetchone():
                # Поле datetime-local хранит минуты, а в базе остаются секунды.
                for field in ("starts_at", "ends_at", "draw_at"):
                    if int(current[field]) // 60 == int(values[field]) // 60:
                        values[field] = int(current[field])
                if current["starts_at"] != values["starts_at"]:
                    raise ValueError(
                        "После первого начисления дату начала менять нельзя."
                    )
                last = conn.execute(
                    "SELECT MAX(awarded_at) FROM raffle_events WHERE contest_id=?",
                    (contest_id,),
                ).fetchone()[0]
                if values["ends_at"] <= last:
                    raise ValueError(
                        "Нельзя завершить приём билетов раньше уже состоявшегося начисления."
                    )
        if enabled and not (current and current["enabled"]) and not module_enabled(conn):
            raise ValueError("Сначала включите конкурсы в общем разделе или сохраните черновик.")
        if (
            enabled
            and values["ends_at"] <= now
            and not conn.execute(
                "SELECT 1 FROM raffle_events WHERE contest_id=? LIMIT 1", (contest_id,)
            ).fetchone()
            and not (current and current["enabled"])
        ):
            raise ValueError("Укажите окончание приёма билетов в будущем.")
        if (
            enabled
            and conn.execute(
                "SELECT 1 FROM raffle_contests WHERE enabled=1 AND id<>?",
                (contest_id or 0,),
            ).fetchone()
        ):
            raise ValueError("Сначала выключите или завершите текущий конкурс.")
        args = tuple(values[key] for key in fields) + (int(enabled),)
        if contest_id is None:
            columns = ", ".join((*fields, "enabled"))
            contest_id = conn.execute(
                f"INSERT INTO raffle_contests ({columns}) VALUES ({','.join('?' for _ in args)})",
                args,
            ).lastrowid
        else:
            assignments = ", ".join(f"{key}=?" for key in (*fields, "enabled"))
            conn.execute(
                f"UPDATE raffle_contests SET {assignments} WHERE id=?", (*args, contest_id)
            )
        if rules is not None:
            _replace_ticket_rules(conn, contest_id, rules)
        return contest_id


def _inviter(conn, buyer_id):
    buyer = conn.execute(
        "SELECT referred_by FROM users WHERE telegram_id=?", (buyer_id,)
    ).fetchone()
    inviter = buyer["referred_by"] if buyer else None
    if inviter and inviter != buyer_id:
        found = conn.execute(
            "SELECT telegram_id FROM users WHERE telegram_id=?", (inviter,)
        ).fetchone()
        return found["telegram_id"] if found else None
    return None


def award(
    payment_id,
    buyer_id,
    action,
    amount,
    *,
    subscription_days=None,
    host_name=None,
    plan_id=None,
    now=None,
):
    if (
        not payment_id
        or action not in {"new", "extend", "gift"}
        or not math.isfinite(amount)
        or amount <= 0
    ):
        return 0
    now = int(time.time()) if now is None else now
    query = """SELECT * FROM raffle_contests WHERE enabled=1 AND drawn_at IS NULL
               AND starts_at<=? AND ends_at>?"""
    # Off by default: don't take the database write lock for ordinary payments.
    with _db() as conn:
        if not module_enabled(conn) or not conn.execute(query, (now, now)).fetchone():
            return 0
    with _db(write=True) as conn:
        if not module_enabled(conn):
            return 0
        contest = conn.execute(query, (now, now)).fetchone()
        if not contest:
            return 0
        contest_id = contest["id"]
        if not conn.execute(
            "INSERT INTO raffle_events VALUES (?, ?, ?, ?, ?) ON CONFLICT(payment_id) DO NOTHING",
            (payment_id, contest_id, buyer_id, action, now),
        ).rowcount:
            return 0
        gift = action == "gift"
        if gift:
            awards = [(buyer_id, "gift", contest["gift_tickets"])]
        else:
            purchase_count = _purchase_ticket_count(
                conn, contest, host_name, plan_id, subscription_days
            )
            awards = [(buyer_id, "purchase", purchase_count)]
        if not gift and contest["invite_tickets"]:
            inviter = _inviter(conn, buyer_id)
            if inviter:
                awards.append((inviter, "invite", contest["invite_tickets"]))
        rows = [
            (contest_id, owner, payment_id, reason)
            for owner, reason, count in awards
            for _ in range(count)
        ]
        last_label = conn.execute(
            "SELECT COALESCE(MAX(label), 0) FROM raffle_ticket_numbers WHERE contest_id=?",
            (contest_id,),
        ).fetchone()[0]
        for label, row in enumerate(rows, last_label + 1):
            ticket_id = conn.execute(
                "INSERT INTO raffle_tickets(contest_id,user_id,payment_id,reason) VALUES (?,?,?,?)",
                row,
            ).lastrowid
            conn.execute(
                "INSERT INTO raffle_ticket_numbers VALUES (?,?,?)",
                (ticket_id, contest_id, label),
            )
        return len(rows)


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
    try:
        await asyncio.to_thread(
            award,
            payment_id,
            buyer_id,
            action,
            float(amount),
            subscription_days=subscription_days,
            host_name=host_name,
            plan_id=plan_id,
        )
    except Exception:
        logger.exception("Could not award raffle tickets for payment %s", payment_id)


def draw_due(*, now=None):
    now = int(time.time()) if now is None else now
    due = "SELECT * FROM raffle_contests WHERE enabled=1 AND drawn_at IS NULL AND draw_at<=?"
    with _db() as conn:
        if not module_enabled(conn) or not conn.execute(due, (now,)).fetchone():
            return None
    with _db(write=True) as conn:
        if not module_enabled(conn):
            return None
        contest = conn.execute(due, (now,)).fetchone()
        if not contest:
            return None
        contest_id = contest["id"]
        pool = conn.execute(
            """SELECT number, user_id FROM raffle_tickets
               WHERE contest_id=? AND status='participating' ORDER BY number""",
            (contest_id,),
        ).fetchall()
        for place in range(1, contest["winner_count"] + 1):
            if not pool:
                break
            ticket = secrets.choice(pool)
            conn.execute(
                "INSERT INTO raffle_winners VALUES (?, ?, ?, ?)",
                (contest_id, place, ticket["number"], ticket["user_id"]),
            )
            conn.execute(
                "UPDATE raffle_tickets SET status='won' WHERE number=?",
                (ticket["number"],),
            )
            conn.execute(
                """INSERT OR IGNORE INTO raffle_winner_notices
                   (contest_id, user_id, place, ticket) VALUES (?, ?, ?, ?)""",
                (contest_id, ticket["user_id"], place, ticket["number"]),
            )
            pool = [row for row in pool if row["user_id"] != ticket["user_id"]]
        conn.execute(
            """UPDATE raffle_tickets SET status='not_participating'
               WHERE contest_id=? AND status='participating'""",
            (contest_id,),
        )
        conn.execute(
            "UPDATE raffle_contests SET drawn_at=?, enabled=0 WHERE id=?",
            (now, contest_id),
        )
        conn.execute(
            "INSERT INTO raffle_draw_notices(contest_id, retry_at) VALUES (?,?)",
            (contest_id, now),
        )
        return contest_id


def user_winning_tickets(user_id, contest_id):
    with _db() as conn:
        return [
            row["ticket"]
            for row in _winners(conn, contest_id)
            if int(row["user_id"]) == int(user_id)
        ]


def _winners(conn, contest_id):
    return conn.execute(
        """SELECT w.place, n.label AS ticket, w.user_id FROM raffle_winners w
           JOIN raffle_ticket_numbers n ON n.ticket_id=w.ticket
           WHERE w.contest_id=? ORDER BY w.place""",
        (contest_id,),
    ).fetchall()


def _claim_draw_notice(now):
    with _db() as conn:
        if not conn.execute(
            "SELECT 1 FROM raffle_draw_notices WHERE sent_at IS NULL AND retry_at<=?",
            (now,),
        ).fetchone():
            return None
    with _db(write=True) as conn:
        if not module_enabled(conn):
            return None
        entry = conn.execute(
            """SELECT n.contest_id, c.title, c.winner_count FROM raffle_draw_notices n
               JOIN raffle_contests c ON c.id=n.contest_id WHERE n.sent_at IS NULL AND n.retry_at<=?
               ORDER BY n.retry_at, n.contest_id LIMIT 1""",
            (now,),
        ).fetchone()
        if not entry:
            return None
        contest_id = entry["contest_id"]
        conn.execute(
            "UPDATE raffle_draw_notices SET retry_at=? WHERE contest_id=?",
            (now + 180, contest_id),
        )
        return (
            contest_id,
            entry["title"],
            entry["winner_count"],
            _winners(conn, contest_id),
        )


def _mark_notice_sent(contest_id):
    with _db(write=True) as conn:
        conn.execute(
            "UPDATE raffle_draw_notices SET sent_at=? WHERE contest_id=?",
            (int(time.time()), contest_id),
        )


async def send_draw_notice(controller):
    if not await asyncio.to_thread(module_enabled) or not controller.get_status().get("is_running"):
        return
    bot = controller.get_bot_instance()
    if bot is None:
        return
    raw_admin = str(
        await asyncio.to_thread(database.get_setting, "admin_telegram_id") or ""
    ).strip()
    if (
        not raw_admin.isascii()
        or not raw_admin.isdigit()
        or not 0 < int(raw_admin) < 2**63
    ):
        return
    notice = await asyncio.to_thread(_claim_draw_notice, int(time.time()))
    if notice is None:
        return
    contest_id, title, winner_count, winners = notice
    lines = [f"🏆 <b>Итоги розыгрыша</b>", escape(title), ""]
    lines.extend(
        f"{row['place']}. Билет <code>#{row['ticket']}</code>" for row in winners
    )
    if not winners:
        lines.append("Нет билетов для розыгрыша.")
    elif len(winners) < winner_count:
        lines.extend(("", "Остальные места не разыграны: не хватило участников."))
    if not await asyncio.to_thread(module_enabled):
        return
    try:
        await asyncio.wait_for(
            bot.send_message(int(raw_admin), "\n".join(lines), parse_mode="HTML"),
            timeout=30,
        )
    except Exception:
        logger.exception(
            "Could not send admin notice for raffle %s; will retry", contest_id
        )
        return
    await asyncio.to_thread(_mark_notice_sent, contest_id)


def _pending_winner_notices():
    with _db() as conn:
        return conn.execute(
            """SELECT n.contest_id, n.user_id, n.place, n.ticket, n.bot_done, n.email_done,
                      c.title, num.label
               FROM raffle_winner_notices n
               JOIN raffle_contests c ON c.id=n.contest_id
               JOIN raffle_ticket_numbers num ON num.ticket_id=n.ticket
               WHERE n.bot_done=0 OR n.email_done=0
               ORDER BY n.contest_id, n.place"""
        ).fetchall()


def _mark_winner_notice(contest_id, user_id, *, bot_done=None, email_done=None):
    with _db(write=True) as conn:
        if bot_done is not None:
            conn.execute(
                "UPDATE raffle_winner_notices SET bot_done=? WHERE contest_id=? AND user_id=?",
                (1 if bot_done else 0, contest_id, user_id),
            )
        if email_done is not None:
            conn.execute(
                "UPDATE raffle_winner_notices SET email_done=? WHERE contest_id=? AND user_id=?",
                (1 if email_done else 0, contest_id, user_id),
            )


def _winner_notice_text(title, place, label):
    return (
        "🏆 <b>Ваш билет выиграл</b>\n\n"
        f"Конкурс: {escape(title)}\n"
        f"Место: {place}\n"
        f"Билет: <code>#{label}</code>"
    )


async def send_winner_notices(controller):
    from shop_bot.data_manager.db.users import is_email_only_user
    from shop_bot.modules.email_sender import send_plain_email
    from shop_bot.modules import telegram_reachability

    if not await asyncio.to_thread(module_enabled):
        return
    bot = None
    if controller.get_status().get("is_running"):
        bot = controller.get_bot_instance()
    rows = await asyncio.to_thread(_pending_winner_notices)
    for row in rows:
        user = await asyncio.to_thread(database.get_user, row["user_id"]) or {}
        if not await asyncio.to_thread(module_enabled):
            return
        text = _winner_notice_text(row["title"], row["place"], row["label"])
        if not row["bot_done"]:
            if is_email_only_user(row["user_id"]):
                await asyncio.to_thread(
                    _mark_winner_notice, row["contest_id"], row["user_id"], bot_done=True
                )
            elif bot is None:
                pass
            else:
                try:
                    await asyncio.wait_for(
                        bot.send_message(int(row["user_id"]), text, parse_mode="HTML"),
                        timeout=30,
                    )
                    await asyncio.to_thread(
                        _mark_winner_notice, row["contest_id"], row["user_id"], bot_done=True
                    )
                except Exception as exc:
                    if telegram_reachability.handle_send_exception(int(row["user_id"]), exc):
                        await asyncio.to_thread(
                            _mark_winner_notice, row["contest_id"], row["user_id"], bot_done=True
                        )
                    else:
                        logger.exception(
                            "Could not send winner notice to %s for raffle %s",
                            row["user_id"],
                            row["contest_id"],
                        )
        email = str(user.get("auth_email") or "").strip()
        if not row["email_done"]:
            if not await asyncio.to_thread(module_enabled):
                return
            if not email:
                await asyncio.to_thread(
                    _mark_winner_notice, row["contest_id"], row["user_id"], email_done=True
                )
            else:
                plain = (
                    "Ваш билет выиграл\n\n"
                    f"Конкурс: {row['title']}\n"
                    f"Место: {row['place']}\n"
                    f"Билет: #{row['label']}"
                )
                sent = await asyncio.to_thread(
                    send_plain_email,
                    email,
                    f"Выигрыш в конкурсе «{row['title']}»",
                    plain,
                )
                if sent:
                    await asyncio.to_thread(
                        _mark_winner_notice, row["contest_id"], row["user_id"], email_done=True
                    )


async def draw_worker(controller):
    while True:
        try:
            if await asyncio.to_thread(module_enabled):
                result = await asyncio.to_thread(draw_due)
                if result is not None:
                    logger.info("Raffle %s drawn", result)
                await send_draw_notice(controller)
                await send_winner_notices(controller)
        except Exception:
            logger.exception("Raffle draw worker failed")
        await asyncio.sleep(15)


def admin_state(contest_id=None):
    with _db() as conn:
        items = conn.execute(
            "SELECT * FROM raffle_contests ORDER BY enabled DESC, id DESC"
        ).fetchall()
        selected = (
            next((row for row in items if row["id"] == contest_id), None)
            if contest_id
            else (items[0] if items else None)
        )
        if not selected:
            return items, None, (0, 0), []
        key = selected["id"]
        counts = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT user_id) FROM raffle_tickets WHERE contest_id=?",
            (key,),
        ).fetchone()
        winners = _winners(conn, key)
        return items, selected, counts, winners


def public_state(user_id, page=0, size=20):
    with _db() as conn:
        conn.execute("BEGIN")
        if not module_enabled(conn):
            return None, 0, 0, 1, [], []
        # Keep the latest results available even if a new draft is being edited.
        current = conn.execute(
            """SELECT * FROM raffle_contests WHERE enabled=1 OR drawn_at IS NOT NULL
               OR EXISTS (SELECT 1 FROM raffle_tickets WHERE contest_id=raffle_contests.id)
               ORDER BY enabled DESC, id DESC LIMIT 1"""
        ).fetchone()
        if not current:
            return None, 0, 0, 1, [], []
        params = (current["id"], user_id)
        count = conn.execute(
            "SELECT COUNT(*) FROM raffle_tickets WHERE contest_id=? AND user_id=?",
            params,
        ).fetchone()[0]
        pages = max(1, (count + size - 1) // size)
        page = max(0, min(page, pages - 1))
        tickets = conn.execute(
            """SELECT n.label FROM raffle_tickets t JOIN raffle_ticket_numbers n ON n.ticket_id=t.number
               WHERE t.contest_id=? AND t.user_id=? ORDER BY t.number LIMIT ? OFFSET ?""",
            (*params, size, size * page),
        ).fetchall()
        winners = _winners(conn, current["id"])
        return (
            current,
            count,
            page,
            pages,
            [r[0] for r in tickets],
            [r["ticket"] for r in winners],
        )


def _table_columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _ensure_ticket_rules(conn):
    columns = _table_columns(conn, "raffle_contests")
    if columns and "ticket_rules_set" not in columns:
        conn.execute(
            "ALTER TABLE raffle_contests ADD COLUMN ticket_rules_set INTEGER NOT NULL DEFAULT 0"
        )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS raffle_ticket_rules (
            contest_id INTEGER NOT NULL REFERENCES raffle_contests(id),
            scope TEXT NOT NULL,
            host_name TEXT NOT NULL DEFAULT '',
            plan_id INTEGER NOT NULL DEFAULT 0,
            tickets INTEGER NOT NULL,
            PRIMARY KEY (contest_id, scope, host_name, plan_id)
        )"""
    )


def _ticket_count(value):
    try:
        tickets = int(value)
    except (TypeError, ValueError):
        raise ValueError("Число билетов должно быть целым от 0 до 20.")
    if not 0 <= tickets <= 20:
        raise ValueError("Число билетов должно быть целым от 0 до 20.")
    return tickets


def _normalize_ticket_rules(ticket_rules):
    rules = []
    seen = set()
    for raw in ticket_rules or []:
        scope = str((raw or {}).get("scope") or "").strip()
        host_name = str((raw or {}).get("host_name") or "").strip()
        try:
            plan_id = int((raw or {}).get("plan_id") or 0)
        except (TypeError, ValueError):
            raise ValueError("Укажите корректный тариф.")
        tickets = _ticket_count((raw or {}).get("tickets"))
        if scope == "all":
            host_name, plan_id = "", 0
        elif scope == "host":
            if not host_name:
                raise ValueError("Укажите хост для начисления билетов.")
            plan_id = 0
        elif scope == "plan":
            if plan_id <= 0:
                raise ValueError("Укажите тариф для начисления билетов.")
        else:
            raise ValueError("Неизвестное условие начисления билетов.")
        key = (scope, host_name, plan_id)
        if key in seen:
            continue
        seen.add(key)
        rules.append(
            {
                "scope": scope,
                "host_name": host_name,
                "plan_id": plan_id,
                "tickets": tickets,
            }
        )
    return rules


def _replace_ticket_rules(conn, contest_id, rules):
    conn.execute("DELETE FROM raffle_ticket_rules WHERE contest_id=?", (contest_id,))
    conn.executemany(
        """INSERT INTO raffle_ticket_rules
           (contest_id, scope, host_name, plan_id, tickets)
           VALUES (?, ?, ?, ?, ?)""",
        [
            (
                contest_id,
                rule["scope"],
                rule["host_name"],
                rule["plan_id"],
                rule["tickets"],
            )
            for rule in rules
        ],
    )
    conn.execute(
        "UPDATE raffle_contests SET ticket_rules_set=1 WHERE id=?",
        (contest_id,),
    )


def _purchase_ticket_count(conn, contest, host_name, plan_id, subscription_days):
    if not contest["ticket_rules_set"]:
        return int(
            contest["purchase_tickets"] > 0
            and subscription_days == MONTHLY_TICKET_DAYS
        )
    rows = conn.execute(
        """SELECT scope, host_name, plan_id, tickets
           FROM raffle_ticket_rules WHERE contest_id=?""",
        (contest["id"],),
    ).fetchall()
    by_plan = {}
    by_host = {}
    all_tickets = None
    for row in rows:
        if row["scope"] == "plan":
            by_plan[int(row["plan_id"])] = int(row["tickets"])
        elif row["scope"] == "host":
            by_host[str(row["host_name"] or "").strip()] = int(row["tickets"])
        elif row["scope"] == "all":
            all_tickets = int(row["tickets"])
    try:
        plan_id = int(plan_id) if plan_id not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        plan_id = None
    if plan_id and plan_id in by_plan:
        return by_plan[plan_id]
    host_name = str(host_name or "").strip()
    if host_name and host_name in by_host:
        return by_host[host_name]
    return 0 if all_tickets is None else all_tickets


def _plan_rule_label(conn, plan_id, host_name):
    try:
        row = conn.execute(
            "SELECT plan_name, host_name FROM plans WHERE plan_id=?",
            (plan_id,),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row:
        name = str(row["plan_name"] or "").strip() or f"Тариф #{plan_id}"
        host = str(row["host_name"] or host_name or "").strip()
        return f"{name} на {host}" if host else name
    host = str(host_name or "").strip()
    return f"Тариф #{plan_id} на {host}" if host else f"Тариф #{plan_id}"


def purchase_rule_lines(contest):
    """Строки «как получить билеты» за покупку и продление."""
    if not contest:
        return []
    if not contest["ticket_rules_set"]:
        if contest["purchase_tickets"]:
            return [("Покупка или продление ровно на месяц (30 дней), любой тариф", 1)]
        return []
    with _db() as conn:
        rows = conn.execute(
            """SELECT scope, host_name, plan_id, tickets
               FROM raffle_ticket_rules WHERE contest_id=?
               ORDER BY CASE scope WHEN 'all' THEN 0 WHEN 'host' THEN 1 ELSE 2 END,
                        host_name, plan_id""",
            (contest["id"],),
        ).fetchall()
        lines = []
        for row in rows:
            tickets = int(row["tickets"])
            if tickets <= 0:
                continue
            if row["scope"] == "all":
                label = "Покупка или продление любого тарифа на любом хосте"
            elif row["scope"] == "host":
                label = f"Покупка или продление на хосте {row['host_name']}"
            else:
                label = "Покупка или продление: " + _plan_rule_label(
                    conn, row["plan_id"], row["host_name"]
                )
            lines.append((label, tickets))
        return lines


def ticket_rule_form(contest=None):
    stored = {}
    rules_set = bool(contest and contest["ticket_rules_set"])
    if contest and rules_set:
        with _db() as conn:
            for row in conn.execute(
                """SELECT scope, host_name, plan_id, tickets
                   FROM raffle_ticket_rules WHERE contest_id=?""",
                (contest["id"],),
            ):
                stored[(row["scope"], row["host_name"], int(row["plan_id"]))] = int(
                    row["tickets"]
                )
    if rules_set:
        rule_all = ("all", "", 0) in stored
        all_tickets = stored.get(("all", "", 0), "")
    else:
        purchase = int(contest["purchase_tickets"] or 0) if contest else 1
        rule_all = bool(purchase) if contest else True
        all_tickets = 1 if rule_all else 0
    hosts = []
    try:
        host_rows = database.get_all_hosts() or []
    except Exception:
        host_rows = []
    for host in host_rows:
        host_name = str(host.get("host_name") or "").strip()
        if not host_name:
            continue
        try:
            plans = database.get_plans_for_host(host_name) or []
        except Exception:
            plans = []
        host_tickets = stored.get(("host", host_name, 0), "")
        hosts.append(
            {
                "host_name": host_name,
                "tickets": "" if host_tickets == "" else host_tickets,
                "plans": [
                    {
                        "plan_id": plan.get("plan_id"),
                        "plan_name": plan.get("plan_name") or f"Тариф #{plan.get('plan_id')}",
                        "tickets": stored.get(
                            ("plan", host_name, int(plan.get("plan_id") or 0)), ""
                        ),
                    }
                    for plan in plans
                    if plan.get("plan_id")
                ],
            }
        )
    return {
        "rules_set": rules_set,
        "rule_all": rule_all,
        "rule_all_tickets": all_tickets,
        "hosts": hosts,
        "legacy": bool(contest) and not rules_set,
    }


def parse_ticket_rules_form(form):
    rules = []
    if form.get("rule_all") == "1":
        rules.append(
            {
                "scope": "all",
                "host_name": "",
                "plan_id": 0,
                "tickets": _ticket_count(form.get("rule_all_tickets") or 0),
            }
        )
    for host_name, raw in zip(
        form.getlist("rule_host_name"), form.getlist("rule_host_tickets")
    ):
        if str(raw or "").strip() == "":
            continue
        rules.append(
            {
                "scope": "host",
                "host_name": str(host_name or "").strip(),
                "plan_id": 0,
                "tickets": _ticket_count(raw),
            }
        )
    for plan_id, raw in zip(
        form.getlist("rule_plan_id"), form.getlist("rule_plan_tickets")
    ):
        if str(raw or "").strip() == "":
            continue
        try:
            plan_id = int(plan_id)
        except (TypeError, ValueError):
            raise ValueError("Укажите корректный тариф.")
        plan = None
        try:
            plan = database.get_plan_by_id(plan_id)
        except Exception:
            plan = None
        rules.append(
            {
                "scope": "plan",
                "host_name": str((plan or {}).get("host_name") or "").strip(),
                "plan_id": plan_id,
                "tickets": _ticket_count(raw),
            }
        )
    return rules


def _ensure_ticket_storage(conn):
    ticket_columns = _table_columns(conn, "raffle_tickets")
    if ticket_columns and "status" not in ticket_columns:
        conn.execute(
            "ALTER TABLE raffle_tickets ADD COLUMN status TEXT NOT NULL DEFAULT 'participating'"
        )
        conn.execute(
            "UPDATE raffle_tickets SET status='won' WHERE number IN (SELECT ticket FROM raffle_winners)"
        )
        conn.execute(
            """UPDATE raffle_tickets SET status='not_participating'
               WHERE status='participating'
                 AND contest_id IN (SELECT id FROM raffle_contests WHERE drawn_at IS NOT NULL)"""
        )
    user_columns = _table_columns(conn, "users")
    if user_columns and "phone" not in user_columns:
        conn.execute("ALTER TABLE users ADD COLUMN phone TEXT")


def ticket_status_text(status):
    return TICKET_STATUSES.get(status, TICKET_STATUSES["participating"])


def user_ticket_statuses(user_id, contest_id):
    with _db() as conn:
        rows = conn.execute(
            """SELECT n.label, t.status FROM raffle_tickets t
               JOIN raffle_ticket_numbers n ON n.ticket_id=t.number
               WHERE t.contest_id=? AND t.user_id=?""",
            (contest_id, user_id),
        ).fetchall()
    return {str(row["label"]): ticket_status_text(row["status"]) for row in rows}


def contest_phase(contest, now=None, *, running=True):
    """Короткий статус конкурса для админки."""
    now = int(time.time()) if now is None else int(now)
    if contest["drawn_at"]:
        return "drawn", "Разыгран"
    if not contest["enabled"]:
        return "off", "Выключен"
    if not running:
        return "paused", "Общая пауза"
    if now < int(contest["starts_at"]):
        return "scheduled", "Ожидает начала"
    if now < int(contest["ends_at"]):
        return "open", "Идёт приём"
    if now < int(contest["draw_at"]):
        return "waiting", "Ожидает розыгрыша"
    return "due", "Розыгрыш скоро"


def admin_contest_rows():
    with _db() as conn:
        return conn.execute(
            """SELECT c.*,
                      (SELECT COUNT(*) FROM raffle_tickets t WHERE t.contest_id=c.id) AS ticket_count,
                      (SELECT COUNT(DISTINCT t.user_id) FROM raffle_tickets t WHERE t.contest_id=c.id) AS participant_count
               FROM raffle_contests c
               ORDER BY c.enabled DESC, c.id DESC"""
        ).fetchall()


def ticket_status_counts(contest_id):
    counts = {key: 0 for key in TICKET_STATUSES}
    with _db() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM raffle_tickets WHERE contest_id=? GROUP BY status",
            (contest_id,),
        ).fetchall()
    for row in rows:
        if row["status"] in counts:
            counts[row["status"]] = row["n"]
    return counts


def _ticket_filters(contest_id, query, status=""):
    sql = "t.contest_id=?"
    params = [contest_id]
    text = str(query or "").strip()
    if text:
        like = f"%{text}%"
        sql += """ AND (
            CAST(n.label AS TEXT)=? OR CAST(t.user_id AS TEXT) LIKE ?
            OR IFNULL(u.phone, '') LIKE ? OR IFNULL(u.username, '') LIKE ?
        )"""
        params.extend((text.lstrip("#"), like, like, like))
    status = str(status or "").strip()
    if status in TICKET_STATUSES:
        sql += " AND t.status=?"
        params.append(status)
    return sql, params


def list_tickets(contest_id, page=1, query="", size=TICKETS_PAGE_SIZE, status=""):
    page = max(1, int(page or 1))
    size = max(1, int(size or TICKETS_PAGE_SIZE))
    where, params = _ticket_filters(contest_id, query, status)
    with _db() as conn:
        total = conn.execute(
            f"""SELECT COUNT(*) FROM raffle_tickets t
                JOIN raffle_ticket_numbers n ON n.ticket_id=t.number
                LEFT JOIN users u ON u.telegram_id=t.user_id
                WHERE {where}""",
            params,
        ).fetchone()[0]
        pages = max(1, (total + size - 1) // size)
        page = min(page, pages)
        rows = conn.execute(
            f"""SELECT t.number, n.label, t.user_id, t.reason, t.status,
                       u.username, u.phone
                FROM raffle_tickets t
                JOIN raffle_ticket_numbers n ON n.ticket_id=t.number
                LEFT JOIN users u ON u.telegram_id=t.user_id
                WHERE {where}
                ORDER BY n.label
                LIMIT ? OFFSET ?""",
            (*params, size, size * (page - 1)),
        ).fetchall()
    tickets = []
    for row in rows:
        tickets.append(
            {
                "id": row["number"],
                "label": row["label"],
                "user_id": row["user_id"],
                "username": row["username"] or "",
                "phone": row["phone"] or "",
                "reason": TICKET_REASONS.get(row["reason"], row["reason"]),
                "status": row["status"],
                "status_text": ticket_status_text(row["status"]),
            }
        )
    return {
        "tickets": tickets,
        "page": page,
        "pages": pages,
        "total": total,
        "query": str(query or "").strip(),
        "status": status if status in TICKET_STATUSES else "",
    }


def export_tickets(contest_id, query="", status=""):
    where, params = _ticket_filters(contest_id, query, status)
    with _db() as conn:
        user_columns = _table_columns(conn, "users")
        email_sql = "u.auth_email" if "auth_email" in user_columns else "NULL"
        rows = conn.execute(
            f"""SELECT n.label, t.user_id, u.username, u.phone, {email_sql} AS email,
                       t.reason, t.status, t.payment_id, e.awarded_at
                FROM raffle_tickets t
                JOIN raffle_ticket_numbers n ON n.ticket_id=t.number
                LEFT JOIN users u ON u.telegram_id=t.user_id
                LEFT JOIN raffle_events e ON e.payment_id=t.payment_id
                WHERE {where}
                ORDER BY n.label""",
            params,
        ).fetchall()
    tickets = []
    for row in rows:
        tickets.append(
            {
                "label": row["label"],
                "user_id": row["user_id"],
                "username": row["username"] or "",
                "phone": row["phone"] or "",
                "email": row["email"] or "",
                "reason": TICKET_REASONS.get(row["reason"], row["reason"]),
                "status": ticket_status_text(row["status"]),
                "payment_id": row["payment_id"] or "",
                "awarded_at": row["awarded_at"],
            }
        )
    return tickets


def _contest_ticket_ids(conn, contest_id, ticket_ids, *, all_tickets):
    if all_tickets:
        rows = conn.execute(
            "SELECT number FROM raffle_tickets WHERE contest_id=?",
            (contest_id,),
        ).fetchall()
        return [row["number"] for row in rows]
    ids = []
    for raw in ticket_ids or []:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    ids = list(dict.fromkeys(ids))
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT number FROM raffle_tickets WHERE contest_id=? AND number IN ({marks})",
        (contest_id, *ids),
    ).fetchall()
    found = {row["number"] for row in rows}
    return [ticket_id for ticket_id in ids if ticket_id in found]


def _compact_winner_places(conn, contest_id):
    winners = conn.execute(
        "SELECT place, ticket, user_id FROM raffle_winners WHERE contest_id=? ORDER BY place",
        (contest_id,),
    ).fetchall()
    conn.execute("DELETE FROM raffle_winners WHERE contest_id=?", (contest_id,))
    for place, row in enumerate(winners, 1):
        conn.execute(
            "INSERT INTO raffle_winners VALUES (?, ?, ?, ?)",
            (contest_id, place, row["ticket"], row["user_id"]),
        )


def _clear_ticket_win(conn, contest_id, ticket_id, user_id):
    conn.execute(
        "DELETE FROM raffle_winners WHERE contest_id=? AND (ticket=? OR user_id=?)",
        (contest_id, ticket_id, user_id),
    )
    _compact_winner_places(conn, contest_id)


def set_ticket_statuses(contest_id, ticket_ids, status, *, all_tickets=False):
    if status not in TICKET_STATUSES:
        raise ValueError("Выберите статус билета.")
    with _db(write=True) as conn:
        if not module_enabled(conn):
            raise ValueError("Конкурсы отключены. Билеты доступны только для просмотра и выгрузки.")
        contest = conn.execute(
            "SELECT id, drawn_at FROM raffle_contests WHERE id=?",
            (contest_id,),
        ).fetchone()
        if not contest:
            raise ValueError("Конкурс не найден.")
        ids = _contest_ticket_ids(conn, contest_id, ticket_ids, all_tickets=all_tickets)
        if not ids:
            raise ValueError("Не выбрано ни одного билета.")
        changed = 0
        for ticket_id in ids:
            ticket = conn.execute(
                "SELECT number, user_id, status FROM raffle_tickets WHERE number=? AND contest_id=?",
                (ticket_id, contest_id),
            ).fetchone()
            if not ticket:
                continue
            if status == "won":
                previous = conn.execute(
                    """SELECT ticket FROM raffle_winners
                       WHERE contest_id=? AND user_id=?""",
                    (contest_id, ticket["user_id"]),
                ).fetchone()
                if previous and previous["ticket"] != ticket_id:
                    conn.execute(
                        "UPDATE raffle_tickets SET status=? WHERE number=?",
                        (
                            "not_participating" if contest["drawn_at"] else "participating",
                            previous["ticket"],
                        ),
                    )
                _clear_ticket_win(conn, contest_id, ticket_id, ticket["user_id"])
                place = conn.execute(
                    "SELECT COALESCE(MAX(place), 0) FROM raffle_winners WHERE contest_id=?",
                    (contest_id,),
                ).fetchone()[0] + 1
                conn.execute(
                    "INSERT INTO raffle_winners VALUES (?, ?, ?, ?)",
                    (contest_id, place, ticket_id, ticket["user_id"]),
                )
                conn.execute(
                    "UPDATE raffle_tickets SET status='won' WHERE number=?",
                    (ticket_id,),
                )
            else:
                if ticket["status"] == "won":
                    _clear_ticket_win(conn, contest_id, ticket_id, ticket["user_id"])
                conn.execute(
                    "UPDATE raffle_tickets SET status=? WHERE number=?",
                    (status, ticket_id),
                )
            changed += 1
        return changed


def delete_tickets(contest_id, ticket_ids, *, all_tickets=False):
    with _db(write=True) as conn:
        if not module_enabled(conn):
            raise ValueError("Конкурсы отключены. Билеты доступны только для просмотра и выгрузки.")
        contest = conn.execute(
            "SELECT id FROM raffle_contests WHERE id=?",
            (contest_id,),
        ).fetchone()
        if not contest:
            raise ValueError("Конкурс не найден.")
        ids = _contest_ticket_ids(conn, contest_id, ticket_ids, all_tickets=all_tickets)
        if not ids:
            raise ValueError("Не выбрано ни одного билета.")
        marks = ",".join("?" for _ in ids)
        conn.execute(
            f"DELETE FROM raffle_winners WHERE contest_id=? AND ticket IN ({marks})",
            (contest_id, *ids),
        )
        conn.execute(
            f"DELETE FROM raffle_ticket_numbers WHERE ticket_id IN ({marks})",
            ids,
        )
        conn.execute(
            f"DELETE FROM raffle_tickets WHERE contest_id=? AND number IN ({marks})",
            (contest_id, *ids),
        )
        _compact_winner_places(conn, contest_id)
        return len(ids)
