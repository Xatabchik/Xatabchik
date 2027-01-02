"""Порядок очереди обновляется при записи, а не при каждом чтении списка."""
import sqlite3


# До первого ответа ждём с момента создания, затем — с первой реплики
# пользователя после последнего ответа. Время имеет точность до секунды:
# порядок сообщений определяет message_id, а не дата.
_WAITING = """
CASE WHEN status = 'open' THEN
    CASE WHEN NOT EXISTS (
        SELECT 1 FROM support_messages
        WHERE ticket_id = support_tickets.ticket_id AND sender = 'admin'
    ) THEN created_at ELSE (
        SELECT created_at FROM support_messages
        WHERE ticket_id = support_tickets.ticket_id AND sender = 'user'
          AND message_id > (
              SELECT max(message_id) FROM support_messages
              WHERE ticket_id = support_tickets.ticket_id AND sender = 'admin'
          )
        ORDER BY message_id LIMIT 1
    ) END
END
"""


def ensure_queue_index(cursor: sqlite3.Cursor) -> None:
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_support_sender
        ON support_messages(ticket_id, sender, message_id)
    """)
    if not any(row[1] == "waiting_since" for row in cursor.execute("PRAGMA table_info(support_tickets)")):
        cursor.execute("ALTER TABLE support_tickets ADD COLUMN waiting_since TIMESTAMP")
        cursor.execute(f"UPDATE support_tickets SET waiting_since = {_WAITING} WHERE status = 'open'")

    # Все каналы, включая Telegram и массовое закрытие, пишут в одни таблицы.
    # Не трогаем таймер при обновлении updated_at, заметках и очистке вложений.
    for name, event, target in (
        ("new", "INSERT ON support_tickets", "= NEW.ticket_id"),
        ("status", "UPDATE OF status, created_at ON support_tickets", "= NEW.ticket_id"),
        ("message", "INSERT ON support_messages WHEN NEW.sender IN ('user','admin')", "= NEW.ticket_id"),
        ("edit", "UPDATE OF ticket_id, sender, created_at ON support_messages", "IN (NEW.ticket_id, OLD.ticket_id)"),
        ("remove", "DELETE ON support_messages WHEN OLD.sender IN ('user','admin')", "= OLD.ticket_id"),
    ):
        cursor.execute(f"""
            CREATE TRIGGER IF NOT EXISTS support_queue_{name} AFTER {event}
            BEGIN
                UPDATE support_tickets SET waiting_since = {_WAITING} WHERE ticket_id {target};
            END
        """)

    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_support_queue ON support_tickets(
            status DESC, waiting_since IS NULL, waiting_since,
            CASE WHEN waiting_since IS NULL THEN updated_at END DESC, ticket_id
        )
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_support_refund_tickets ON support_tickets(ticket_id)
        WHERE category = 'refund' OR refund_requested_at IS NOT NULL
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_support_history ON support_tickets(user_id, updated_at DESC, ticket_id DESC)
    """)
    for kind in ("region", "operator", "program"):
        cursor.execute(f"""
            CREATE INDEX IF NOT EXISTS idx_support_filter_{kind}
            ON support_tickets({kind}) WHERE {kind} IS NOT NULL
        """)
