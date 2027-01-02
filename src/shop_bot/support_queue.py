"""Очередь поддержки и справочники. Все даты в БД — UTC."""

import sqlite3
from collections.abc import Mapping
from contextlib import closing, contextmanager

from shop_bot.data_manager import database


_KINDS = ("region", "operator", "program")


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


# Источник очереди — сама переписка, в том числе до миграции. Время SQLite
# имеет точность в секунду, поэтому порядок реплик определяет message_id.
# До первого ответа поддержки ждём с подачи, далее — с первой реплики
# пользователя после последнего ответа. Заметки и следующие файлы не участвуют.
_QUEUE = """
WITH queue AS (
    SELECT t.*, u.username,
           CASE
             WHEN t.status != 'open' THEN NULL
             WHEN a.message_id IS NULL THEN t.created_at
             ELSE (
                SELECT m.created_at
                FROM support_messages m
                WHERE m.ticket_id = t.ticket_id AND m.sender = 'user'
                  AND m.message_id > a.message_id
                ORDER BY m.message_id LIMIT 1
             )
           END AS waiting_since
    FROM support_tickets t
    LEFT JOIN users u ON u.telegram_id = t.user_id
    LEFT JOIN support_messages a ON a.message_id = (
        SELECT m.message_id FROM support_messages m
        WHERE m.ticket_id = t.ticket_id AND m.sender = 'admin'
        ORDER BY m.message_id DESC LIMIT 1
    )
)
"""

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
        row = conn.execute(_QUEUE + "SELECT * FROM queue WHERE ticket_id = ?", (ticket_id,)).fetchone()
        return dict(row) if row else None


def counts() -> dict:
    with _db() as conn:
        return dict(conn.execute(_QUEUE + f"""
            SELECT count(*) AS "all",
                   count(*) FILTER (WHERE status = 'open') AS open,
                   count(*) FILTER (WHERE status = 'closed') AS closed,
                   count(waiting_since) AS waiting,
                   count(*) FILTER (WHERE category = 'idea') AS idea,
                   count(*) FILTER (WHERE {_REFUND}) AS refund
            FROM queue
        """).fetchone())


def _where(filters: Mapping) -> tuple[str, list]:
    clauses = []
    params = []
    status = filters.get("status")
    if status in ("open", "closed"):
        clauses.append("status = ?")
        params.append(status)
    elif status == "waiting":
        clauses.append("waiting_since IS NOT NULL")
    category = filters.get("category")
    if category == "refund":
        clauses.append(_REFUND)
    elif category and category != "all":
        clauses.append("COALESCE(NULLIF(category, ''), 'legacy') = ?")
        params.append(category)
    for kind in _KINDS:
        value = _fold(filters.get(kind))
        if value:
            clauses.append(f"fold({kind}) = ?")
            params.append(value)

    q = _fold(filters.get("q"))
    if q.startswith("#"):
        clauses.append("ticket_id = ?")
        params.append(q[1:].strip())
    elif q.startswith("@") and len(q) > 1:
        clauses.append("instr(fold(username), ?) > 0")
        params.append(q[1:])
    elif q:
        # IN, а не JOIN: несколько возвратов не должны размножить строку.
        clauses.append("""(
            ticket_id = ? OR user_id = ? OR instr(fold(username), ?) > 0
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
        return f"NULLIF(fold({sort}), '') {direction} NULLS LAST, q.ticket_id"
    if sort == "updated_at":
        return f"updated_at {direction}, q.ticket_id"
    # Направление меняет порядок внутри групп, не перемешивая открытые с
    # закрытыми. При одинаковом времени подачи дописывание не меняет порядок.
    return f"""
        status != 'open', waiting_since {direction} NULLS LAST,
        CASE WHEN waiting_since IS NULL THEN updated_at END DESC, q.ticket_id
    """


def page(filters: Mapping, page: int = 1, per_page: int = 20) -> tuple[list[dict], int]:
    """Отбор и сортировка по всей базе; в превью только публичные сообщения."""
    per_page = max(1, int(per_page))
    offset = (max(1, int(page)) - 1) * per_page
    with _db() as conn:
        where, params = _where(filters)
        total = conn.execute(_QUEUE + "SELECT count(*) FROM queue" + where, params).fetchone()[0]
        if offset >= total:
            return [], total
        order = _order(filters)
        rows = conn.execute(_QUEUE + f"""
            , visible AS (
                SELECT * FROM queue q {where}
                ORDER BY {order} LIMIT ? OFFSET ?
            )
            SELECT q.*, {_REFUND_STATUS} AS refund_status,
                   (SELECT m.content FROM support_messages m
                    WHERE m.ticket_id = q.ticket_id AND m.sender IN ('user', 'admin')
                    ORDER BY m.message_id DESC LIMIT 1) AS last_message,
                   EXISTS (SELECT 1 FROM support_messages m
                           WHERE m.ticket_id = q.ticket_id AND m.sender IN ('user', 'admin')
                             AND m.media IS NOT NULL AND m.media != '') AS has_media
            FROM visible q
            LEFT JOIN support_refund_decisions d ON d.id = (
                SELECT r.id FROM support_refund_decisions r
                WHERE {_REFUND} AND r.ticket_id = q.ticket_id
                ORDER BY r.id DESC LIMIT 1
            )
            ORDER BY {order}
        """, (*params, per_page, offset))
        return [dict(row) for row in rows], total


def filter_options() -> dict:
    """Только снимки из тикетов, включая ручные и уже удалённые из справочников."""
    with _db() as conn:
        return {
            kind: [
                row[0] for row in conn.execute(f"""
                    SELECT min({kind}) FROM support_tickets
                    WHERE fold({kind}) != '' GROUP BY fold({kind}) ORDER BY fold({kind})
                """)
            ]
            for kind in _KINDS
        }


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
