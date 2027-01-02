"""Очередь поддержки и справочники. Все даты в БД — UTC."""

import sqlite3
from collections.abc import Mapping
from contextlib import closing, contextmanager

from shop_bot.data_manager import database


_KINDS = ("region", "operator", "program")
PAGE_SIZE = 10


def _clean(value) -> str:
    return " ".join(str(value or "").split())


def _fold(value) -> str:
    # Встроенные SQLite lower/NOCASE без ICU не учитывают регистр кириллицы.
    return _clean(value).casefold()


@contextmanager
def _db(*, write=False):
    with closing(sqlite3.connect(database.DB_FILE, timeout=15)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.create_function("fold", 1, _fold, deterministic=True)
        # Число результатов и страница должны относиться к одному снимку.
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn


# Запрос в существующем обращении может сохранить исходную категорию.
_REFUND = "(category = 'refund' OR refund_requested_at IS NOT NULL)"

# Как и в карточке, учитываем выплаты по тому же платежу этого пользователя
# в других тикетах. Решение относится к текущему тикету. Здесь только статус
# журнала, не проверка права на исполнение или доступности API.
_REFUND_STATUS = f"""
CASE WHEN {_REFUND} THEN (
    SELECT CASE WHEN count(*) FILTER (WHERE o.mode='yookassa_test') THEN 'Тест · ' ELSE '' END ||
    CASE
        WHEN count(*) FILTER (WHERE o.state = 'unknown') THEN 'Нужна сверка'
        WHEN count(*) FILTER (WHERE o.state = 'pending') THEN 'В обработке'
        WHEN sum(o.amount) FILTER (WHERE o.state = 'succeeded') = max(o.total)
            THEN 'Возвращено полностью'
        WHEN d.choice = 'approve' AND d.id > coalesce(max(o.decision_id), 0)
            THEN 'Ожидает исполнения'
        WHEN max(o.id) FILTER (WHERE o.state = 'failed') = max(o.id) THEN 'Ошибка'
        WHEN count(*) FILTER (WHERE o.state = 'succeeded') THEN 'Возвращено частично'
        ELSE 'Нет выплат'
    END
    FROM support_refund_operations o
    WHERE o.payment_id = q.payment_id AND o.user_id = q.user_id
) END
"""


def ticket(ticket_id: int) -> dict | None:
    """В карточке и списке один и тот же таймер ожидания."""
    with _db() as conn:
        row = conn.execute("""
            SELECT t.*, u.username FROM support_tickets t
            LEFT JOIN users u ON u.telegram_id = t.user_id WHERE t.ticket_id = ?
        """, (ticket_id,)).fetchone()
        return dict(row) if row else None


def _counts(conn) -> dict:
    # Отдельные индексные подсчёты в одном запросе. Из закрытого архива
    # не нужны ни строки тикетов, ни пользователи, ни история переписки.
    result = dict(conn.execute(f"""
        SELECT (SELECT count(*) FROM support_tickets) AS "all",
               (SELECT count(*) FROM support_tickets WHERE status = 'open') AS open,
               (SELECT count(*) FROM support_tickets WHERE status = 'open' AND waiting_since IS NOT NULL) AS waiting,
               (SELECT count(*) FROM support_tickets WHERE category = 'idea') AS idea,
               (SELECT count(*) FROM support_tickets WHERE {_REFUND}) AS refund
    """).fetchone())
    result["closed"] = result["all"] - result["open"]
    return result


def counts() -> dict:
    with _db() as conn:
        return _counts(conn)


def history(user_id: int, ticket_id: int, page: int) -> tuple[list[dict], bool]:
    with _db() as conn:
        rows = conn.execute("""
            SELECT ticket_id, category, subject, status, created_at FROM support_tickets
            WHERE user_id = ? AND ticket_id != ?
            ORDER BY updated_at DESC, ticket_id DESC LIMIT ? OFFSET ?
        """, (user_id, ticket_id, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
        return [dict(row) for row in rows[:PAGE_SIZE]], len(rows) > PAGE_SIZE


def _where(filters: Mapping) -> tuple[str, list]:
    clauses = []
    params = []
    status = filters.get("status")
    if status in ("open", "closed"):
        clauses.append("status = ?")
        params.append(status)
    elif status == "waiting":
        clauses.append("status = 'open' AND waiting_since IS NOT NULL")
    category = filters.get("category")
    if category == "refund":
        clauses.append(_REFUND)
    elif category == "legacy":
        clauses.append("COALESCE(NULLIF(category, ''), 'legacy') = 'legacy'")
    elif category and category != "all":
        clauses.append("category = ?")
        params.append(category)
    for kind in _KINDS:
        value = _fold(filters.get(kind))
        if value:
            clauses.append(f"{kind} IS NOT NULL AND fold({kind}) = ?")
            params.append(value)

    q = _fold(filters.get("q"))
    if q.startswith("#"):
        clauses.append("ticket_id = ?")
        params.append(q[1:].strip())
    elif q.startswith("@") and len(q) > 1:
        clauses.append("EXISTS (SELECT 1 FROM users WHERE telegram_id = q.user_id AND instr(fold(username), ?) > 0)")
        params.append(q[1:])
    elif q:
        # IN, а не JOIN: несколько возвратов не должны размножить строку.
        clauses.append("""(
            ticket_id = ? OR user_id = ?
            OR EXISTS (SELECT 1 FROM users WHERE telegram_id = q.user_id AND instr(fold(username), ?) > 0)
            OR instr(fold(payment_id), ?) > 0 OR instr(fold(provider_id), ?) > 0
            OR (ticket_id, user_id) IN (
                SELECT ticket_id, user_id FROM support_refund_operations
                WHERE instr(fold(refund_id), ?) > 0 OR instr(fold(operation_id), ?) > 0
            )
        )""")
        params.extend([q] * 7)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


def _order(filters: Mapping) -> str:
    sort = filters.get("sort")
    direction = "DESC" if filters.get("dir") == "desc" else "ASC"
    if sort in ("region", "operator", "category"):
        return f"NULLIF(fold(q.{sort}), '') {direction} NULLS LAST, q.ticket_id"
    if sort == "updated_at":
        return f"q.updated_at {direction}, q.ticket_id"
    # Направление меняет порядок внутри групп, не перемешивая открытые с
    # закрытыми. При одинаковом времени подачи дописывание не меняет порядок.
    return f"""
        q.status DESC, q.waiting_since IS NULL, q.waiting_since {direction},
        CASE WHEN q.waiting_since IS NULL THEN q.updated_at END DESC, q.ticket_id
    """


def _page(conn, filters, page, per_page, *, navigation=None, clamp=False):
    where, params = _where(filters)
    section = {k: v for k, v in filters.items() if k not in ("sort", "dir") and v}
    total = None
    if navigation:
        if not section:
            total = navigation["all"]
        elif len(section) == 1:
            if section.get("status") in ("open", "closed", "waiting"):
                total = navigation[section["status"]]
            elif section.get("category") in ("idea", "refund"):
                total = navigation[section["category"]]
    if total is None:
        total = conn.execute("SELECT count(*) FROM support_tickets q" + where, params).fetchone()[0]
    per_page = min(PAGE_SIZE, max(1, int(per_page)))
    offset = (max(1, int(page)) - 1) * per_page
    if offset >= total:
        if not clamp or not total:
            return [], total
        offset = ((total - 1) // per_page) * per_page
    # Только идентификаторы до LIMIT: ни снимки платежа, ни текст сообщений
    # не участвуют в сортировке. Связанные данные — только для этой страницы.
    # CROSS JOIN фиксирует порядок обхода в SQLite: при LIMIT ? планировщик
    # иначе может повторно обойти индекс всей очереди для внешнего ORDER BY.
    order = _order(filters)
    rows = conn.execute(f"""
        WITH visible AS (
            SELECT q.ticket_id FROM support_tickets q {where}
            ORDER BY {order} LIMIT ? OFFSET ?
        )
        SELECT q.ticket_id, q.user_id, q.status, q.category, q.subject, q.updated_at,
               q.waiting_since, q.region, q.operator, q.refund_requested_at, u.username,
               (SELECT max(ticket_id) FROM support_tickets) AS latest_ticket_id,
               {_REFUND_STATUS} AS refund_status,
               (SELECT substr(m.content, 1, 256) FROM support_messages m
                WHERE m.ticket_id = q.ticket_id AND m.sender IN ('user', 'admin')
                ORDER BY m.message_id DESC LIMIT 1) AS last_message,
               EXISTS (SELECT 1 FROM support_messages m
                       WHERE m.ticket_id = q.ticket_id AND m.sender IN ('user', 'admin')
                         AND m.media IS NOT NULL AND m.media != '') AS has_media
        FROM visible v CROSS JOIN support_tickets q ON q.ticket_id = v.ticket_id
        LEFT JOIN users u ON u.telegram_id = q.user_id
        LEFT JOIN support_refund_decisions d ON d.id = (
            SELECT r.id FROM support_refund_decisions r
            WHERE {_REFUND} AND r.ticket_id = q.ticket_id
            ORDER BY r.id DESC LIMIT 1
        )
        ORDER BY {order}
    """, (*params, per_page, offset))
    return [dict(row) for row in rows], total


def page(filters: Mapping, page: int = 1, per_page: int = PAGE_SIZE) -> tuple[list[dict], int]:
    with _db() as conn:
        return _page(conn, filters, page, per_page)


def admin_page(filters: Mapping, page: int, *, partial=False):
    """Счётчики, границы страницы и список из одного снимка БД."""
    with _db() as conn:
        navigation = None if partial else _counts(conn)
        rows, total = _page(conn, filters, page, PAGE_SIZE, navigation=navigation, clamp=True)
        return rows, total, navigation


def bulk_action(action: str, filters: Mapping, ids: list[int], *, through=None, total=None) -> dict:
    """Снимок выбора в SQLite. Ни один пустой набор не означает «все»."""
    if action not in ("close", "delete") or not 1 <= len(ids) <= PAGE_SIZE or len(set(ids)) != len(ids):
        raise ValueError("Проверьте выбранные тикеты.")
    where, params = _where(filters)
    where += " AND " if where else " WHERE "
    placeholders = ",".join("?" for _ in ids)
    if through is None:
        where += f"q.ticket_id IN ({placeholders})"
        params.extend(ids)
        total = len(ids)
    else:
        # Новые обращения, появившиеся после показа списка, не затрагиваем.
        where += "q.ticket_id <= ?"
        params.append(through)
    with _db(write=True) as conn:
        # Удаление сообщений само меняет статус ожидания: фиксируем ID один
        # раз до записи. Для всех страниц не передаём список ID в браузер.
        conn.execute("CREATE TEMP TABLE chosen(ticket_id INTEGER PRIMARY KEY)")
        size = conn.execute("INSERT INTO chosen SELECT q.ticket_id FROM support_tickets q" + where, params).rowcount
        if size != total:
            raise ValueError("Список обращений изменился. Проверьте выбор и повторите действие.")
        if through is not None:
            visible = conn.execute(f"SELECT count(*) FROM chosen WHERE ticket_id IN ({placeholders})", ids)
            if visible.fetchone()[0] != len(ids):
                raise ValueError("Состав страницы изменился. Обновите список и повторите действие.")
        selected = "ticket_id IN (SELECT ticket_id FROM chosen)"
        if action == "close":
            sql = f"UPDATE support_tickets SET status='closed', updated_at=CURRENT_TIMESTAMP WHERE status='open' AND {selected}"
        else:
            conn.execute(f"DELETE FROM support_messages WHERE {selected}")
            sql = f"DELETE FROM support_tickets WHERE {selected}"
        targets, media_ids = [], []
        count = 0
        for row in conn.execute(sql + " RETURNING ticket_id, user_id, forum_chat_id, message_thread_id"):
            count += 1
            if action == "delete":
                media_ids.append(row["ticket_id"])
            if target := database._ticket_forum_target(dict(row)):
                targets.append(target)
        return {"count": count, "forum_targets": targets, "ticket_ids": media_ids}


def filter_options() -> dict:
    """Только снимки из тикетов, включая ручные и уже удалённые из справочников."""
    query = " UNION ALL ".join(
        f"SELECT '{kind}', {kind} FROM (SELECT DISTINCT {kind} FROM support_tickets WHERE {kind} IS NOT NULL)"
        for kind in _KINDS
    )
    values = {kind: {} for kind in _KINDS}
    with _db() as conn:
        for kind, value in conn.execute(query):
            key = _fold(value)
            if key:
                values[kind][key] = min(value, values[kind].get(key, value))
    return {kind: [items[key] for key in sorted(items)] for kind, items in values.items()}


def profile(user_id: int) -> dict:
    with _db() as conn:
        row = conn.execute("SELECT * FROM support_profiles WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else {}


def _catalog(conn, kind: str) -> list[dict]:
    if kind not in _KINDS:
        raise ValueError("Неизвестный справочник.")
    return [dict(row) for row in conn.execute(
        "SELECT * FROM support_catalog WHERE kind = ? ORDER BY position, id", (kind,)
    )]


def catalog(kind: str) -> list[dict]:
    """Полный список для администратора, включая отключённые варианты."""
    with _db() as conn:
        return _catalog(conn, kind)


def edit_catalog(kind: str, action: str, entry_id=None, name=None) -> None:
    """Валидация, проверка дублей и правка атомарны даже из разных процессов."""
    if action not in ("add", "rename", "up", "down", "toggle", "delete"):
        raise ValueError("Неизвестное действие со справочником.")
    with _db(write=True) as conn:
        rows = _catalog(conn, kind)
        if action != "add":
            try:
                index = [row["id"] for row in rows].index(int(entry_id))
            except (ValueError, TypeError):
                raise ValueError("Запись в этом справочнике не найдена.") from None
            entry_id = rows[index]["id"]
        if action in ("add", "rename"):
            name = _clean(name)
            if not name or len(name) > 100 or "\x00" in name:
                raise ValueError("Введите название длиной от 1 до 100 символов.")
            if any(
                _fold(row["name"]) == name.casefold() and (action == "add" or row["id"] != entry_id)
                for row in rows
            ):
                raise ValueError("Такое название уже есть в справочнике.")
            if action == "add":
                position = (rows[-1]["position"] or 0) + 1 if rows else 1
                conn.execute(
                    "INSERT INTO support_catalog(kind, name, position, enabled) VALUES (?, ?, ?, 1)",
                    (kind, name, position),
                )
            else:
                conn.execute("UPDATE support_catalog SET name = ? WHERE id = ?", (name, entry_id))
        elif action == "toggle":
            conn.execute("UPDATE support_catalog SET enabled = NOT enabled WHERE id = ?", (entry_id,))
        elif action == "delete":
            conn.execute("DELETE FROM support_catalog WHERE id = ?", (entry_id,))
        else:
            other = index + (-1 if action == "up" else 1)
            if 0 <= other < len(rows):
                rows[index], rows[other] = rows[other], rows[index]
                # Выравниваем в том числе совпавшие позиции импортированных записей.
                conn.executemany(
                    "UPDATE support_catalog SET position = ? WHERE id = ?",
                    [(i, row["id"]) for i, row in enumerate(rows, 1) if row["position"] != i],
                )
