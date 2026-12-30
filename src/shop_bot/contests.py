"""Shared raffle tickets, manual results and independent notification delivery."""

import asyncio
import logging
import math
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from html import escape

from shop_bot.data_manager import database
from shop_bot.contest_schema import migrate
from shop_bot.contest_payments import (
    retry_pending,
    saved_admission,
    is_first_subscription,
    is_refunded,
)
from shop_bot.contest_queries import (
    admin_state,
    admin_contest_rows,
    list_tickets,
    ticket_status_counts,
    history,
    participant_state,
    can_claim,
    public_state,
    user_ticket_statuses,
    user_winning_tickets,
)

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
    "deleted": "Удалён",
    "refunded": "Возврат",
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
            logger.exception(
                "Cannot read the contest switch; skipping contest operations"
            )
            return False
    row = conn.execute(
        "SELECT value FROM bot_settings WHERE key=?", (ENABLED_SETTING,)
    ).fetchone()
    # Existing installations have no switch until the next settings initialization.
    return row is None or str(row[0]).strip().lower() in {"1", "true", "yes", "on"}


def buttons_hidden() -> bool:
    """Saved display preference, independent of whether contests are running."""
    value = str(database.get_setting(UI_HIDDEN_SETTING) or "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def ui_hidden() -> bool:
    return not module_enabled() or buttons_hidden()


def is_contest_callback(value) -> bool:
    text = str(value or "")
    return text == "contest" or text.startswith("contest:")


@contextmanager
def _db(write=False):
    conn = sqlite3.connect(database.DB_FILE, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        migrate(conn)
        if write:
            conn.execute("BEGIN IMMEDIATE")
        with conn:
            yield conn
    finally:
        conn.close()


def initialize():
    """Upgrade once at startup, before either UI or the retry worker runs."""
    with _db():
        pass


def _audit(conn, actor, action, cid=None, label=None, details=""):
    conn.execute(
        """INSERT INTO raffle_history(created_at,actor,action,contest_id,label,details)
           VALUES(?,?,?,?,?,?)""",
        (int(time.time()), actor, action, cid, label, details),
    )


def _ui_hidden(conn):
    row = conn.execute(
        "SELECT value FROM bot_settings WHERE key=?", (UI_HIDDEN_SETTING,)
    ).fetchone()
    return bool(row and str(row[0]).strip().lower() in {"1", "true", "yes", "on"})


def _setting(key, value, actor, action):
    with _db(write=True) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO bot_settings(key,value) VALUES (?,?)",
            (key, "true" if value else "false"),
        )
        _audit(conn, actor, action)


def set_module_enabled(enabled, *, actor="admin"):
    _setting(
        ENABLED_SETTING,
        enabled,
        actor,
        "Конкурсы включены" if enabled else "Общая пауза",
    )


def set_ui_hidden(hidden, *, actor="admin"):
    _setting(
        UI_HIDDEN_SETTING, hidden, actor, "Раздел скрыт" if hidden else "Раздел виден"
    )


def _running(conn):
    if not module_enabled(conn):
        raise ValueError("Конкурсы отключены. Доступны просмотр и выгрузка.")


def _decode_contest(row):
    data = dict(row)
    for field in ("sources", "hosts", "plans", "prize_places"):
        data[field] = json.loads(data[field])
    return data


def _check_revision(row, revision):
    if revision is not None and row["revision"] != revision:
        raise ValueError(
            "Данные уже изменены. Обновите страницу и проверьте изменения."
        )


def _contest(conn, cid, revision=None):
    row = conn.execute("SELECT * FROM raffle_contests WHERE id=?", (cid,)).fetchone()
    if not row:
        raise ValueError("Конкурс не найден.")
    _check_revision(row, revision)
    return _decode_contest(row)


def contest_phase(contest, now=None, *, running=True):
    now = int(time.time()) if now is None else now
    if contest["archived"]:
        return "archived", "Архив"
    if contest["cancelled"]:
        return "cancelled", "Отменён"
    if contest["drawn_at"]:
        return "drawn", "Итоги опубликованы"
    if not contest["enabled"]:
        return "off", "Приостановлен" if contest.get("ticket_count") else "Черновик"
    if not running:
        return "paused", "Общая пауза"
    if now < contest["starts_at"]:
        return "scheduled", "Запланирован"
    if now < contest["ends_at"]:
        return "open", "Идёт приём"
    return "due", "Ожидает результатов"


def _validate_schedule(conn, current, data, enabled, now):
    for field in ("starts_at", "ends_at", "draw_at"):
        value = int(data.get(field) or 0)
        # datetime-local forms have minute precision.
        if current and value // 60 == current[field] // 60:
            value = current[field]
        data[field] = value
    if not 0 < data["starts_at"] < data["ends_at"] <= data["draw_at"] < 253402290000:
        raise ValueError("Проверьте начало, окончание приёма и время эфира.")
    last = None
    if current:
        last = conn.execute(
            """SELECT MAX(ev.awarded_at) FROM raffle_entries e
                JOIN raffle_tickets t ON t.number=e.ticket_id
                JOIN raffle_events ev ON ev.payment_id=t.payment_id WHERE e.contest_id=?""",
            (current["id"],),
        ).fetchone()[0]
        if last is not None:
            if current["starts_at"] != data["starts_at"] or data["ends_at"] <= last:
                raise ValueError(
                    "Сроки не должны изменять уже состоявшиеся начисления."
                )
            if current["ends_at"] <= now and data["ends_at"] > now:
                raise ValueError("Нельзя повторно открыть завершённый приём билетов.")
    if enabled and not (current and current["enabled"]):
        _running(conn)
        if data["ends_at"] <= now and last is None:
            raise ValueError("Укажите окончание приёма билетов в будущем.")


def save(contest_id, data, enabled, *, now=None, actor="admin", revision=None):
    """Partial edits never rewrite the policy or previously granted entries."""
    now = int(time.time()) if now is None else now
    with _db(write=True) as conn:
        current = (
            _contest(conn, contest_id, revision) if contest_id is not None else None
        )
        if current and (
            current["drawn_at"] or current["cancelled"] or current["archived"]
        ):
            raise ValueError("Этот конкурс уже завершён.")
        item = {
            **DEFAULTS,
            "sources": ["new", "extend", "gift", "invite"],
            "hosts": [],
            "plans": [],
            **(current or {}),
            **data,
        }
        _validate_schedule(conn, current, item, enabled, now)
        for field, limit in TEXT_LIMITS.items():
            item[field] = item[field].strip()
            if field in data and len(item[field]) > limit:
                raise ValueError("Текст превышает допустимую длину.")
        if not item["title"] or "\r" in item["title"] or "\n" in item["title"]:
            raise ValueError("Укажите название конкурса.")
        if not item["sources"] or not set(item["sources"]) <= {
            "new",
            "extend",
            "gift",
            "invite",
        }:
            raise ValueError("Укажите источники билетов.")
        if "hosts" in data or "plans" in data:
            for host in item["hosts"]:
                if not conn.execute(
                    "SELECT 1 FROM xui_hosts WHERE trim(host_name)=?", (host,)
                ).fetchone():
                    raise ValueError("Пакет не найден.")
            for plan in item["plans"]:
                if not conn.execute(
                    "SELECT 1 FROM plans WHERE plan_id=?", (plan,)
                ).fetchone():
                    raise ValueError("Тариф не найден.")
        if "prize_places" not in item:
            count = int(item["winner_count"])
            if not 1 <= count <= 50:
                raise ValueError("Укажите от 1 до 50 призовых мест.")
            places = item["prizes"].splitlines()
            item["prize_places"] = (
                places
                if len(places) == count
                else [f"Приз за {p+1} место" for p in range(count)]
            )
        if "prize_places" in data:
            prizes = [p.strip() for p in data["prize_places"]]
            if not 1 <= len(prizes) <= 50 or any(not p or len(p) > 120 for p in prizes):
                raise ValueError("Укажите 1–50 призов, до 120 символов на место.")
            item.update(prizes="\n".join(prizes), prize_places=prizes)
        item["winner_count"] = len(item["prize_places"])
        if current:
            for row in conn.execute(
                "SELECT place FROM raffle_winners WHERE contest_id=?", (contest_id,)
            ):
                idx = row["place"] - 1
                if (
                    idx >= item["winner_count"]
                    or item["prize_places"][idx] != current["prize_places"][idx]
                ):
                    raise ValueError("Нельзя изменить занятое призовое место.")
        item["enabled"] = int(bool(enabled))
        fields = (
            *DEFAULTS,
            "starts_at",
            "ends_at",
            "draw_at",
            "enabled",
            "sources",
            "hosts",
            "plans",
            "prize_places",
        )
        values = [
            (
                json.dumps(item[k], ensure_ascii=False)
                if isinstance(item[k], list)
                else item[k]
            )
            for k in fields
        ]
        if current:
            conn.execute(
                "UPDATE raffle_contests SET revision=revision+1,"
                + ",".join(k + "=?" for k in fields)
                + " WHERE id=?",
                (*values, contest_id),
            )
        else:
            contest_id = conn.execute(
                "INSERT INTO raffle_contests(legacy_invites,"
                + ",".join(fields)
                + ") VALUES (0,"
                + ",".join("?" for _ in fields)
                + ")",
                values,
            ).lastrowid
        changes = {
            k: [current[k] if current else None, item[k]]
            for k in fields
            if not current or current[k] != item[k]
        }
        _audit(
            conn,
            actor,
            "Изменение конкурса" if current else "Создание конкурса",
            contest_id,
            details=json.dumps(changes, ensure_ascii=False),
        )
        return contest_id


def set_lifecycle(contest_id, action, *, actor="admin", revision=None):
    with _db(write=True) as conn:
        _running(conn)
        c = _contest(conn, contest_id, revision)
        if c["archived"]:
            raise ValueError("Конкурс в архиве.")
        if action == "archive" and (c["cancelled"] or c["drawn_at"]):
            if conn.execute(
                "SELECT 1 FROM raffle_winners WHERE contest_id=? AND issued_at IS NULL",
                (contest_id,),
            ).fetchone():
                raise ValueError("Сначала отметьте выдачу призов.")
            c["archived"] = 1
        elif c["cancelled"] or c["drawn_at"]:
            raise ValueError("Конкурс уже завершён.")
        elif action == "cancel":
            if conn.execute(
                "SELECT 1 FROM raffle_winners WHERE contest_id=?", (contest_id,)
            ).fetchone():
                raise ValueError("В конкурсе уже записаны выигрыши.")
            c.update(cancelled=1, enabled=0)
        elif action in ("pause", "resume"):
            _validate_schedule(conn, c, c, action == "resume", int(time.time()))
            c["enabled"] = int(action == "resume")
        else:
            raise ValueError("Недопустимая смена статуса.")
        conn.execute(
            """UPDATE raffle_contests SET enabled=:enabled,archived=:archived,
                        cancelled=:cancelled,revision=revision+1 WHERE id=:id""",
            c,
        )
        _audit(
            conn,
            actor,
            {
                "pause": "Пауза",
                "resume": "Запуск",
                "cancel": "Отмена",
                "archive": "Архив",
            }[action],
            contest_id,
        )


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
                raise ValueError("Укажите пакет для начисления билетов.")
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


def _rule_form(stored, rules_set, rule_all, all_tickets):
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
                        "plan_name": plan.get("plan_name")
                        or f"Тариф #{plan.get('plan_id')}",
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
        "legacy": not rules_set,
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
        if not plan:
            raise ValueError("Тариф не найден.")
        rules.append(
            {
                "scope": "plan",
                "host_name": str((plan or {}).get("host_name") or "").strip(),
                "plan_id": plan_id,
                "tickets": _ticket_count(raw),
            }
        )
    return rules


def _policy(conn):
    cursor = conn.cursor()
    cursor.row_factory = sqlite3.Row
    policy = dict(cursor.execute("SELECT * FROM raffle_policy WHERE id=1").fetchone())
    policy["rules"] = json.loads(policy["rules"])
    return policy


def global_rules():
    with _db() as conn:
        policy = _policy(conn)
    stored = {
        (r["scope"], r["host_name"], r["plan_id"]): r["tickets"]
        for r in policy["rules"]
    }
    default = stored.get(("all", "", 0))
    return {
        **policy,
        **_rule_form(
            stored,
            not policy["legacy"],
            default is not None,
            default if default is not None else "",
        ),
    }


def save_rules(
    ticket_rules,
    gift_tickets,
    invite_tickets,
    extend_tickets=None,
    *,
    actor="admin",
    revision=None,
):
    with _db(write=True) as conn:
        prev = _policy(conn)
        _check_revision(prev, revision)
        policy = {
            **prev,
            "gift_tickets": _ticket_count(gift_tickets),
            "invite_tickets": _ticket_count(invite_tickets),
            "extend_tickets": (
                None if extend_tickets in (None, "") else _ticket_count(extend_tickets)
            ),
        }
        if ticket_rules is not None:
            policy.update(legacy=0, rules=_normalize_ticket_rules(ticket_rules))
        policy["revision"] += 1
        conn.execute(
            """UPDATE raffle_policy SET revision=:revision,rules=:rules,legacy=:legacy,
                     gift_tickets=:gift_tickets,invite_tickets=:invite_tickets,extend_tickets=:extend_tickets
                     WHERE id=1""",
            {**policy, "rules": json.dumps(policy["rules"])},
        )
        _audit(
            conn,
            actor,
            "Правила начисления",
            details=json.dumps([prev, policy], ensure_ascii=False),
        )


def _eligible(contest, host, plan):
    return (
        not contest["hosts"]
        and not contest["plans"]
        or host in contest["hosts"]
        or plan in contest["plans"]
    )


def _rule_lines(conn, contest):
    policy = _policy(conn)
    lines = []
    sources = contest["sources"]
    if contest["hosts"] or contest["plans"]:
        allowed = [
            *contest["hosts"],
            *[_plan_rule_label(conn, p, "") for p in contest["plans"]],
        ]
        lines.append("Только пакеты и тарифы: " + ", ".join(allowed))
    actions = []
    if "new" in sources:
        actions.append("покупка")
    if "extend" in sources:
        actions.append("продление")
    if actions:
        prefix = " и ".join(actions).capitalize()
        for r in policy["rules"]:
            if r["scope"] == "all":
                title = "по умолчанию" if not policy["legacy"] else "ровно на 30 дней"
            elif r["scope"] == "host":
                if (
                    contest["hosts"]
                    and not contest["plans"]
                    and r["host_name"] not in contest["hosts"]
                ):
                    continue
                title = "пакет " + r["host_name"]
            else:
                if not _eligible(contest, r["host_name"], r["plan_id"]):
                    continue
                title = _plan_rule_label(conn, r["plan_id"], r["host_name"])
            lines.append(f"{prefix}, {title} — билетов: {r['tickets']}")
        if "extend" in sources and policy["extend_tickets"] is not None:
            lines.append(
                f"Отдельное правило продления по умолчанию — билетов: {policy['extend_tickets']}"
            )
    if "gift" in sources and policy["gift_tickets"]:
        lines.append(f"Покупка подарка — билетов: {policy['gift_tickets']}")
    if "invite" in sources and policy["invite_tickets"]:
        label = (
            "Оплата подписки рефералом"
            if contest["legacy_invites"]
            else "Первая платная подписка реферала"
        )
        lines.append(f"{label} — билетов: {policy['invite_tickets']}")
    return lines


def _purchase(policy, action, host, plan, days):
    counts = {
        (r["scope"], r["host_name"], r["plan_id"]): r["tickets"]
        for r in policy["rules"]
    }
    if plan:
        for key in (("plan", host, plan), ("plan", "", plan)):
            if key in counts:
                return counts[key], "plan"
    if ("host", host, 0) in counts:
        return counts[("host", host, 0)], "host"
    if action == "extend" and policy["extend_tickets"] is not None:
        return policy["extend_tickets"], "extend"
    if policy["legacy"] and days != MONTHLY_TICKET_DAYS:
        return 0, "legacy"
    return counts.get(("all", "", 0), 0), "all"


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
    """One decision per payment, one number per ticket, one entry per qualifying contest."""
    if (
        not payment_id
        or action not in {"new", "extend", "gift"}
        or not math.isfinite(amount)
        or amount <= 0
    ):
        return 0
    now = int(time.time()) if now is None else int(now)
    host = str(host_name or "").strip()
    plan = int(plan_id or 0)
    with _db(write=True) as conn:
        if conn.execute(
            "SELECT 1 FROM raffle_processed WHERE payment_id=?", (payment_id,)
        ).fetchone():
            return 0
        if (
            is_refunded(conn, payment_id)
            or conn.execute(
                "SELECT 1 FROM raffle_refunds WHERE payment_id=?", (payment_id,)
            ).fetchone()
        ):
            return 0
        running = module_enabled(conn)
        if (
            not running
            and conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='raffle_payment_jobs'"
            ).fetchone()
        ):
            if conn.execute(
                "SELECT 1 FROM raffle_payment_jobs WHERE payment_id=? AND state='pending'",
                (payment_id,),
            ).fetchone():
                return None
        snapshot = saved_admission(conn, payment_id)
        matches = []
        if running:
            for row in conn.execute(
                """SELECT * FROM raffle_contests WHERE enabled=1 AND drawn_at IS NULL
                   AND starts_at<=? AND ends_at>? AND cancelled=0 AND archived=0 ORDER BY id""",
                (now, now),
            ):
                c = _decode_contest(row)
                if snapshot:
                    original = snapshot["contests"].get(str(c["id"]))
                    if not original:
                        continue
                    c["sources"], c["hosts"], c["plans"] = original
                if _eligible(c, host, plan):
                    matches.append(c)
        policy = (snapshot and snapshot["policy"]) or _policy(conn)
        grants = []
        if action == "gift":
            count, scope = policy["gift_tickets"], "gift"
        else:
            count, scope = _purchase(policy, action, host, plan, subscription_days)
        ids = [c["id"] for c in matches if action in c["sources"]]
        if ids and count:
            grants.append(
                (buyer_id, "gift" if action == "gift" else "purchase", count, ids)
            )
        referrals = [c for c in matches if "invite" in c["sources"]]
        if referrals and action != "gift" and policy["invite_tickets"]:
            inviter = _inviter(conn, buyer_id)
            if inviter:
                first = is_first_subscription(conn, buyer_id, payment_id, now)
                ids = [c["id"] for c in referrals if first or c["legacy_invites"]]
                if ids:
                    grants.append((inviter, "invite", policy["invite_tickets"], ids))
        decision = "issued" if grants else ("ineligible" if running else "paused")
        details = json.dumps(
            dict(
                policy=policy["revision"],
                host=host,
                plan=plan,
                days=subscription_days,
                scope=scope,
                grants=grants,
            ),
            ensure_ascii=False,
        )
        conn.execute(
            "INSERT INTO raffle_processed VALUES (?,?,?,?,?,?)",
            (payment_id, buyer_id, action, now, decision, details),
        )
        if not grants:
            return 0
        conn.execute(
            "INSERT INTO raffle_events VALUES (?,?,?,?,?)",
            (payment_id, grants[0][3][0], buyer_id, action, now),
        )
        start = label = conn.execute(
            "SELECT coalesce(max(label),0) FROM raffle_ticket_numbers"
        ).fetchone()[0]
        for owner, reason, count, ids in grants:
            for _ in range(count):
                label += 1
                tid = conn.execute(
                    """INSERT INTO raffle_tickets(contest_id,user_id,payment_id,reason)
                                 VALUES(?,?,?,?)""",
                    (ids[0], owner, payment_id, reason),
                ).lastrowid
                conn.execute(
                    "INSERT INTO raffle_ticket_numbers VALUES(?,?,?)",
                    (tid, ids[0], label),
                )
                conn.executemany(
                    "INSERT INTO raffle_entries(contest_id,ticket_id) VALUES(?,?)",
                    [(cid, tid) for cid in ids],
                )
                _audit(
                    conn,
                    "system",
                    "Начисление",
                    ids[0],
                    label,
                    f"{payment_id} · {reason} · конкурсы: {ids} · правило {policy['revision']}",
                )
        return label - start


def export_tickets(contest_id):
    with _db() as conn:
        # A confirmed refund can still be waiting for reconciliation.
        pending = ""
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='raffle_payment_jobs'"
        ).fetchone():
            pending = """AND NOT EXISTS (SELECT 1 FROM raffle_payment_jobs j
                WHERE j.payment_id=t.payment_id AND j.state IN ('refund','refunded'))"""
        return [
            row[0]
            for row in conn.execute(
                f"""SELECT p.label FROM raffle_pool p JOIN raffle_tickets t ON t.number=p.ticket_id
                    WHERE p.contest_id=? AND p.status='participating' {pending} ORDER BY p.label""",
                (contest_id,),
            )
        ]


def _selected(ticket_ids):
    ids = list(dict.fromkeys(int(v) for v in ticket_ids))
    if not 1 <= len(ids) <= 100 or not all(0 < v < 2**63 for v in ids):
        raise ValueError("Выберите от 1 до 100 билетов.")
    return ids


def exclude_tickets(contest_id, ticket_ids, *, actor="admin"):
    ids = _selected(ticket_ids)
    with _db(write=True) as conn:
        _running(conn)
        _contest(conn, contest_id)
        for tid in ids:
            t = conn.execute(
                """SELECT label FROM raffle_pool WHERE contest_id=? AND ticket_id=?
                         AND status='participating'""",
                (contest_id, tid),
            ).fetchone()
            if not t:
                raise ValueError(
                    "В списке есть билет, который уже не участвует в этом конкурсе."
                )
            conn.execute(
                "UPDATE raffle_entries SET excluded=1 WHERE contest_id=? AND ticket_id=?",
                (contest_id, tid),
            )
            _audit(conn, actor, "Исключение из конкурса", contest_id, t["label"])
        return len(ids)


def delete_tickets(ticket_ids, *, actor="admin"):
    # Tombstones preserve the original number, results and idempotency of its payment.
    ids = _selected(ticket_ids)
    with _db(write=True) as conn:
        _running(conn)
        for tid in ids:
            t = conn.execute(
                """SELECT n.label,n.contest_id,t.status FROM raffle_ticket_numbers n
                JOIN raffle_tickets t ON t.number=n.ticket_id WHERE n.ticket_id=?""",
                (tid,),
            ).fetchone()
            if not t or t["status"] == "deleted":
                raise ValueError("Билет уже удалён или не найден.")
            conn.execute(
                "UPDATE raffle_tickets SET status='deleted' WHERE number=?", (tid,)
            )
            _audit(
                conn,
                actor,
                "Удаление билета",
                t["contest_id"],
                t["label"],
                f"ID {tid}: {t['status']} → deleted",
            )
        return len(ids)


def refund_payment(payment_id, *, actor="system", manual=False):
    """Record an already confirmed refund. No financial mutations."""
    with _db(write=True) as conn:
        if manual:
            _running(conn)
            if not conn.execute(
                "SELECT 1 FROM raffle_events WHERE payment_id=?", (payment_id,)
            ).fetchone():
                raise ValueError("Начисления по этой оплате не найдены.")
        if not conn.execute(
            "INSERT OR IGNORE INTO raffle_refunds VALUES (?,?)",
            (payment_id, int(time.time())),
        ).rowcount:
            return 0
        rows = conn.execute(
            """SELECT t.number,n.label,t.contest_id,t.status,
                EXISTS(SELECT 1 FROM raffle_entries e JOIN raffle_contests c ON c.id=e.contest_id
                       WHERE e.ticket_id=t.number AND (c.drawn_at IS NOT NULL OR
                        EXISTS(SELECT 1 FROM raffle_winners w WHERE w.contest_id=c.id))) AS review
                FROM raffle_tickets t JOIN raffle_ticket_numbers n ON n.ticket_id=t.number
                WHERE payment_id=?""",
            (payment_id,),
        ).fetchall()
        for row in rows:
            if row["status"] == "participating":
                conn.execute(
                    "UPDATE raffle_tickets SET status='refunded' WHERE number=?",
                    (row["number"],),
                )
            action = (
                "Возврат после розыгрыша · требуется проверка"
                if row["review"]
                else "Возврат оплаты"
            )
            _audit(conn, actor, action, row["contest_id"], row["label"], payment_id)
        return len(rows)


def _draw_ready(conn, c, now):
    _running(conn)
    if c["archived"] or c["cancelled"] or (not c["enabled"] and not c["drawn_at"]):
        raise ValueError("Конкурс недоступен для розыгрыша.")
    if now < c["ends_at"]:
        raise ValueError("Дождитесь закрытия приёма билетов.")


def _candidate(conn, cid, label):
    # Use the stored admission, not today's policy. A correction can use a
    # non-winning entrant even after publication has closed the export pool.
    ticket = conn.execute(
        """SELECT t.number,t.user_id,t.status,e.excluded,t.payment_id
           FROM raffle_entries e JOIN raffle_tickets t ON t.number=e.ticket_id
           JOIN raffle_ticket_numbers n ON n.ticket_id=t.number
           WHERE e.contest_id=? AND n.label=?""",
        (cid, label),
    ).fetchone()
    if ticket and ticket["status"] == "won":
        raise ValueError("Этот билет уже выиграл.")
    if (
        not ticket
        or ticket["excluded"]
        or ticket["status"] != "participating"
        or is_refunded(conn, ticket["payment_id"])
    ):
        raise ValueError("Билет не участвует в этом конкурсе.")
    return ticket


def preview_ticket(contest_id, label):
    with _db() as conn:
        conn.execute("BEGIN")
        _draw_ready(conn, _contest(conn, contest_id), int(time.time()))
        ticket = _candidate(conn, contest_id, label)
        user = conn.execute(
            "SELECT username FROM users WHERE telegram_id=?", (ticket["user_id"],)
        ).fetchone()
        return {"user_id": ticket["user_id"], "username": user[0] if user else ""}


def _win(conn, c, place, label, actor, reason=None):
    cid = c["id"]
    if not 1 <= place <= c["winner_count"]:
        raise ValueError("Такого призового места нет.")
    previous = conn.execute(
        """SELECT w.*,n.label FROM raffle_winners w
                  JOIN raffle_ticket_numbers n ON n.ticket_id=w.ticket
                  WHERE w.contest_id=? AND w.place=?""",
        (cid, place),
    ).fetchone()
    if reason is None:
        if previous or c["drawn_at"]:
            raise ValueError("Место занято или итоги уже опубликованы.")
    elif not previous or previous["issued_at"]:
        raise ValueError("Нет результата для исправления или приз уже выдан.")
    ticket = _candidate(conn, cid, label)
    tid = ticket["number"]
    prize = c["prize_places"][place - 1]
    details = (
        f"{place} место · {prize} · ID билета {tid} · владелец {ticket['user_id']}"
    )
    if previous:
        notice = conn.execute(
            "SELECT * FROM raffle_winner_notices WHERE ticket=?", (previous["ticket"],)
        ).fetchone()
        if (
            notice
            and notice["retry_at"] > int(time.time())
            and not (notice["bot_done"] and notice["email_done"])
        ):
            raise ValueError("Уведомление отправляется. Повторите исправление позже.")
        details = json.dumps(
            {
                "причина": reason,
                "было": dict(previous),
                "уведомление": dict(notice) if notice else None,
                "стало": details,
            },
            ensure_ascii=False,
        )
        conn.execute(
            "DELETE FROM raffle_winner_notices WHERE ticket=?", (previous["ticket"],)
        )
        conn.execute("DELETE FROM raffle_winners WHERE ticket=?", (previous["ticket"],))
        conn.execute(
            "UPDATE raffle_tickets SET status='not_participating' WHERE number=? AND status='won'",
            (previous["ticket"],),
        )
        _audit(
            conn, actor, "Исправлен прежний результат", cid, previous["label"], details
        )
    conn.execute(
        """INSERT INTO raffle_winners(contest_id,place,ticket,user_id,prize)
                 VALUES(?,?,?,?,?)""",
        (cid, place, tid, ticket["user_id"], prize),
    )
    conn.execute("UPDATE raffle_tickets SET status='won' WHERE number=?", (tid,))
    conn.execute("UPDATE raffle_contests SET revision=revision+1 WHERE id=?", (cid,))
    if c["drawn_at"]:
        conn.execute(
            "INSERT INTO raffle_winner_notices(contest_id,user_id,place,ticket) VALUES (?,?,?,?)",
            (cid, ticket["user_id"], place, tid),
        )
    _audit(
        conn,
        actor,
        "Исправление выигрыша" if previous else "Выигрыш",
        cid,
        label,
        details,
    )


def record_winner(contest_id, place, label, *, actor="admin", revision=None, now=None):
    with _db(write=True) as conn:
        c = _contest(conn, contest_id, revision)
        _draw_ready(conn, c, int(time.time()) if now is None else now)
        _win(conn, c, place, label, actor)


def correct_winner(
    contest_id, place, label, *, reason, actor="admin", revision=None, now=None
):
    reason = (reason or "").strip()
    if not 1 <= len(reason) <= 500:
        raise ValueError("Укажите причину исправления (до 500 символов).")
    with _db(write=True) as conn:
        c = _contest(conn, contest_id, revision)
        _draw_ready(conn, c, int(time.time()) if now is None else now)
        _win(conn, c, place, label, actor, reason)


def publish_results(contest_id, *, actor="admin", revision=None, now=None):
    now = int(time.time()) if now is None else now
    with _db(write=True) as conn:
        c = _contest(conn, contest_id, revision)
        _draw_ready(conn, c, now)
        if c["drawn_at"]:
            raise ValueError("Итоги уже опубликованы.")
        winners = _winners(conn, contest_id)
        if (
            len(winners) < c["winner_count"]
            and conn.execute(
                "SELECT 1 FROM raffle_pool WHERE contest_id=? AND status='participating' LIMIT 1",
                (contest_id,),
            ).fetchone()
        ):
            raise ValueError(
                "Запишите результаты для свободных мест перед публикацией."
            )
        conn.execute(
            "UPDATE raffle_contests SET drawn_at=?,enabled=0,revision=revision+1 WHERE id=?",
            (now, contest_id),
        )
        conn.execute(
            """INSERT INTO raffle_winner_notices(contest_id,user_id,place,ticket)
            SELECT contest_id,user_id,place,ticket FROM raffle_winners WHERE contest_id=?""",
            (contest_id,),
        )
        conn.execute(
            "INSERT INTO raffle_draw_notices(contest_id,retry_at) VALUES(?,?)",
            (contest_id, now),
        )
        _audit(
            conn,
            actor,
            "Публикация итогов",
            contest_id,
            details=f"Призов: {len(winners)}",
        )


def issue_prize(contest_id, place, ticket_id, *, actor="admin"):
    with _db(write=True) as conn:
        _running(conn)
        c = _contest(conn, contest_id)
        if (
            not c["drawn_at"]
            or not conn.execute(
                """UPDATE raffle_winners SET issued_at=?
               WHERE contest_id=? AND place=? AND ticket=? AND issued_at IS NULL""",
                (int(time.time()), contest_id, place, ticket_id),
            ).rowcount
        ):
            raise ValueError(
                "Приз уже выдан или результат не опубликован либо изменён."
            )
        label = conn.execute(
            "SELECT label FROM raffle_ticket_numbers WHERE ticket_id=?", (ticket_id,)
        ).fetchone()[0]
        _audit(conn, actor, "Выдача приза", contest_id, label, f"{place} место")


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
    if not await asyncio.to_thread(module_enabled) or not controller.get_status().get(
        "is_running"
    ):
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
        lines.extend(("", "Остальные места не разыграны."))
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
                      c.title, num.label,w.prize
               FROM raffle_winner_notices n
               JOIN raffle_contests c ON c.id=n.contest_id
               JOIN raffle_winners w ON w.ticket=n.ticket AND w.user_id=n.user_id
                   AND w.contest_id=n.contest_id AND w.place=n.place
               JOIN raffle_ticket_numbers num ON num.ticket_id=n.ticket
               WHERE (n.bot_done=0 OR n.email_done=0) AND c.drawn_at IS NOT NULL AND n.retry_at<=?
               ORDER BY n.retry_at, n.contest_id, n.place LIMIT 100""",
            (int(time.time()),),
        ).fetchall()


def _lease_notice(row):
    # Only one process may deliver this exact version of a pending notice.
    now = int(time.time())
    with _db(write=True) as conn:
        if not module_enabled(conn):
            return False
        return conn.execute(
            """UPDATE raffle_winner_notices SET retry_at=?
                WHERE ticket=? AND retry_at<=? AND bot_done=? AND email_done=?""",
            (now + 180, row["ticket"], now, row["bot_done"], row["email_done"]),
        ).rowcount


def _release_notice(ticket):
    with _db(write=True) as conn:
        conn.execute(
            "UPDATE raffle_winner_notices SET retry_at=? WHERE ticket=?",
            (int(time.time()) if module_enabled(conn) else 0, ticket),
        )


def _mark_winner_notice(contest_id, ticket, *, bot_done=None, email_done=None):
    with _db(write=True) as conn:
        if bot_done is not None:
            conn.execute(
                "UPDATE raffle_winner_notices SET bot_done=? WHERE contest_id=? AND ticket=?",
                (1 if bot_done else 0, contest_id, ticket),
            )
        if email_done is not None:
            conn.execute(
                "UPDATE raffle_winner_notices SET email_done=? WHERE contest_id=? AND ticket=?",
                (1 if email_done else 0, contest_id, ticket),
            )


def _winner_notice_text(title, place, label):
    return (
        "🏆 <b>Ваш билет выиграл</b>\n\n"
        f"Конкурс: {escape(title)}\n"
        f"Место: {place}\n"
        f"Билет: <code>#{label}</code>"
    )


async def send_winner_notices(controller):
    if not await asyncio.to_thread(module_enabled):
        return
    bot = None
    if controller.get_status().get("is_running"):
        bot = controller.get_bot_instance()
    rows = await asyncio.to_thread(_pending_winner_notices)
    for row in rows:
        if not await asyncio.to_thread(_lease_notice, row):
            continue
        try:
            await _deliver_winner(bot, row)
        except Exception:
            logger.exception("Raffle delivery failed for ticket %s", row["ticket"])
        finally:
            await asyncio.to_thread(_release_notice, row["ticket"])


async def _deliver_winner(bot, row):
    from shop_bot.data_manager.db.users import is_email_only_user
    from shop_bot.modules.email_sender import send_plain_email
    from shop_bot.modules import telegram_reachability

    user = await asyncio.to_thread(database.get_user, row["user_id"]) or {}
    if not await asyncio.to_thread(module_enabled):
        return
    text = (
        _winner_notice_text(row["title"], row["place"], row["label"])
        + "\nПриз: "
        + escape(row["prize"])
    )
    if not row["bot_done"]:
        if is_email_only_user(row["user_id"]):
            await asyncio.to_thread(
                _mark_winner_notice, row["contest_id"], row["ticket"], bot_done=True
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
                    _mark_winner_notice, row["contest_id"], row["ticket"], bot_done=True
                )
            except Exception as exc:
                if telegram_reachability.handle_send_exception(
                    int(row["user_id"]), exc
                ):
                    await asyncio.to_thread(
                        _mark_winner_notice,
                        row["contest_id"],
                        row["ticket"],
                        bot_done=True,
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
                _mark_winner_notice, row["contest_id"], row["ticket"], email_done=True
            )
        else:
            plain = (
                "Ваш билет выиграл\n\n"
                f"Конкурс: {row['title']}\n"
                f"Место: {row['place']}\n"
                f"Билет: #{row['label']}\nПриз: {row['prize']}"
            )
            sent = await asyncio.to_thread(
                send_plain_email,
                email,
                f"Выигрыш в конкурсе «{row['title']}»",
                plain,
            )
            if sent:
                await asyncio.to_thread(
                    _mark_winner_notice,
                    row["contest_id"],
                    row["ticket"],
                    email_done=True,
                )


async def draw_worker(controller):
    """Retry payment side effects and deliver publications. Never select winners."""
    while True:
        try:
            await asyncio.to_thread(retry_pending)
        except Exception:
            logger.exception("Raffle payment retry failed")
        try:
            if await asyncio.to_thread(module_enabled):
                await send_draw_notice(controller)
                await send_winner_notices(controller)
        except Exception:
            logger.exception("Raffle notification worker failed")
        await asyncio.sleep(15)
