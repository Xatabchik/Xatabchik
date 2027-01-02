"""Очередь, совместимость старой переписки и сериализация записей SQLite."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from shop_bot import support_queue as queue
from shop_bot.data_manager import database


def _concurrent(*actions):
    gate = Barrier(len(actions), timeout=10)

    def run(action):
        gate.wait()
        return action()

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        return list(pool.map(run, actions))


def test_parallel_create_and_reopen(temp_db):
    def submit():
        return database.get_or_create_open_ticket(55, "Тема")

    results = _concurrent(*([submit] * 8))
    first = results[0][0]
    assert first and {tid for tid, _ in results} == {first}
    assert sum(created for _, created in results) == 1
    assert database.create_support_ticket(55, "Не менять") == first
    assert database.get_ticket(first)["subject"] == "Тема"
    assert database.set_ticket_status(first, "closed")
    second = database.create_support_ticket(55)
    assert second != first
    assert not database.set_ticket_status(first, "open")
    assert database.set_ticket_status(second, "closed")

    def reopen(tid):
        return lambda: database.set_ticket_status(tid, "open")

    results = _concurrent(reopen(first), reopen(second), submit, lambda: database.create_support_ticket(55))
    rows = database.get_user_tickets(55, status="open")
    assert len(rows) == 1
    assert rows[0]["ticket_id"] == results[2][0] == results[3]
    assert sum(results[:2]) == int(rows[0]["ticket_id"] in (first, second))


def test_stale_writes_do_not_send_twice_or_create_orphans(temp_db):
    tid = database.create_support_ticket(99)

    def close():
        return database.set_ticket_status(tid, "closed")

    assert sum(_concurrent(close, close)) == 1
    assert not database.set_ticket_status(tid, "bad-status")
    assert database.add_support_message(tid, "user", "опоздал") is None
    assert database.add_support_message(tid, "admin", "опоздал") is None
    assert database.add_support_message(tid, "note", "только для коллег")
    assert database.delete_ticket(tid)
    assert not database.add_support_message(tid, "note", "удалён")
    assert database.get_ticket_messages(tid) == []


def test_idea_submission_and_reopen_cannot_both_succeed(temp_db):
    from shop_bot import smart_support

    previous = database.create_support_ticket(99)
    assert database.set_ticket_status(previous, "closed")

    def idea():
        try:
            return smart_support.submit(99, {"category": "idea", "text": "Предложение"}, {})
        except ValueError as exc:
            assert "открытое обращение" in str(exc)
            return None

    created, reopened = _concurrent(idea, lambda: database.set_ticket_status(previous, "open"))
    assert bool(created) != reopened
    assert database.get_open_tickets_count() == 1
    assert database.create_support_ticket(99) == (created or previous)


def test_upgrade_preserves_duplicate_open_threads_and_messages(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_FILE", tmp_path / "old.db")
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.executescript("""
            CREATE TABLE support_tickets(
                ticket_id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, status TEXT DEFAULT 'open',
                subject TEXT, forum_chat_id TEXT, message_thread_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE support_messages(
                message_id INTEGER PRIMARY KEY, ticket_id INTEGER, sender TEXT,
                content TEXT, media TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO support_tickets(ticket_id,user_id,subject,forum_chat_id,message_thread_id)
                VALUES (7,123,'Первый','-11',456), (8,123,'Второй','-11',457);
            INSERT INTO support_messages VALUES
                (3,7,'admin','Ответ',NULL,'2025-01-12 12:00:00'),
                (4,7,'user','Снова вопрос','7/old.jpg','2025-01-12 12:00:00'),
                (5,7,'note','Заметка',NULL,'2025-01-14 12:00:00');
        """)
    database.initialize_db()
    database.run_migration()
    assert database.get_or_create_open_ticket(123) == (8, False)
    assert database.create_support_ticket(123) == 8
    assert database.get_ticket_by_thread("-11", 456)["subject"] == "Первый"
    assert database.get_ticket_by_thread("-11", 457)["subject"] == "Второй"
    assert database.get_support_message(4)["media"] == "7/old.jpg"
    rows, total = queue.page({"category": "legacy", "status": "open"})
    assert total == 2 and rows[0]["waiting_since"] == "2025-01-12 12:00:00"
    assert rows[0]["last_message"] == "Снова вопрос"
    assert database.set_ticket_status(8, "closed")
    assert not database.set_ticket_status(8, "open")
    with sqlite3.connect(database.DB_FILE) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO support_tickets(user_id) VALUES (123)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE support_tickets SET status = 'open' WHERE ticket_id = 8")
    assert database.set_ticket_status(7, "closed")
    assert database.set_ticket_status(8, "open")
    assert len(database.get_ticket_messages(7)) == 3


def test_queue_uses_public_conversation_before_pagination(temp_db):
    old, new, answered, closed = [database.create_support_ticket(uid) for uid in range(4)]
    database.add_support_message(old, "user", "Первый")
    database.add_support_message(answered, "admin", "Ответ")
    database.set_ticket_status(closed, "closed")
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.executemany(
            "UPDATE support_tickets SET created_at = ?, updated_at = '2025-01-01' WHERE ticket_id = ?",
            [("2025-01-01 12:00:00", old), ("2025-01-01 12:20:00", new)],
        )
    database.add_support_message(old, "user", "Дополнение", "1/a.jpg")
    database.add_support_message(old, "note", "Не показывать в очереди")
    database.add_support_message(new, "note", "Внутреннее", "2/private.jpg")
    database.add_support_message(answered, "note", "Не ответ")

    rows, total = queue.page({})
    assert total == 4
    assert [row["ticket_id"] for row in rows] == [old, new, answered, closed]
    assert rows[0]["waiting_since"] == "2025-01-01 12:00:00"
    assert rows[0]["last_message"] == "Дополнение" and rows[0]["has_media"]
    assert rows[1]["last_message"] is None and not rows[1]["has_media"]
    assert rows[1]["updated_at"] == "2025-01-01"
    assert rows[2]["last_message"] == "Ответ"
    assert rows[2]["waiting_since"] is rows[3]["waiting_since"] is None
    newest, _ = queue.page({"sort": "queue", "dir": "desc"})
    assert [row["ticket_id"] for row in newest] == [new, old, answered, closed]
    assert database.get_tickets_paginated(2, 1, "waiting") == ([rows[1]], 2)
    assert queue.page({"status": "waiting"}, page=3, per_page=1) == ([], 2)
    assert queue.counts() == dict(all=4, waiting=2, open=3, closed=1, idea=0, refund=0)

    database.add_support_message(old, "admin", "Ответ через форум")
    assert database.get_ticket(old)["waiting_since"] is None
    mid = database.add_support_message(old, "user", "", "1/b.jpg")
    database.add_support_message(old, "user", "Ещё один вопрос")
    assert database.get_ticket(old)["waiting_since"] == database.get_support_message(mid)["created_at"]
    assert database.set_ticket_status(old, "closed")
    assert database.get_ticket(old)["waiting_since"] is None


def test_combined_filters_search_and_stable_sort(temp_db):
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute("INSERT INTO users(telegram_id, username) VALUES (110, 'Анна_1')")
        conn.executemany(
            """INSERT INTO support_tickets
               (user_id,category,region,operator,program,payment_id,provider_id)
               VALUES (?,?,?,?,?,?,?)""",
            [
                (110, "connection", "Ямал", "Мой оператор", "Клиент", "pay-42", "ext-987"),
                (111, "connection", "Адыгея", "Другой", "Клиент", None, None),
                (112, "connection", "Ямал", "Другой", "Клиент", None, None),
                (113, "idea", None, None, None, None, None),
                (114, "refund", None, None, None, None, None),
            ],
        )
        conn.execute("UPDATE support_tickets SET refund_requested_at=CURRENT_TIMESTAMP WHERE user_id=111")
    filters = dict(category="connection", status="waiting", region="ямал",
                   operator="Мой  Оператор", program="Клиент")
    for query in ("110", "#1", "@Анна", "а_1", "PAY-42", "ext-987"):
        rows, total = queue.page({**filters, "q": query})
        assert total == 1 and rows[0]["username"] == "Анна_1"
    assert queue.page({"q": "%' OR 1=1 --"}) == ([], 0)
    assert queue.page({**filters, "operator": "Неизвестный"}) == ([], 0)
    assert queue.counts()["refund"] == queue.page({"category": "refund"})[1] == 2
    assert queue.counts()["idea"] == queue.page({"category": "idea"})[1] == 1
    for direction, expected in (("asc", [111, 110, 112]), ("desc", [110, 112, 111])):
        args = dict(category="connection", sort="region", dir=direction)
        assert [queue.page(args, i, 1)[0][0]["user_id"] for i in range(1, 4)] == expected


def test_first_page_does_not_walk_closed_archive(temp_db, monkeypatch):
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.executemany("INSERT INTO support_tickets(user_id,status) VALUES (?, 'closed')",
                         ((i,) for i in range(10000)))
    connect = sqlite3.connect

    def bounded_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        # Достаточно для схемы, счётчиков и десяти превью. Повторный проход
        # по архиву во внешнем JOIN потребовал бы > 50 000 инструкций SQLite.
        conn.set_progress_handler(lambda: 1, 20000)
        return conn

    monkeypatch.setattr(sqlite3, "connect", bounded_connect)
    rows, total, counts = queue.admin_page({}, 1)
    assert len(rows) == 10 and total == counts["closed"] == 10000


def test_queue_page_limit_and_indexed_wait_after_reopen(temp_db):
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.executemany("INSERT INTO support_tickets(user_id, payment_snapshot) VALUES (?, 'private')",
                         [(i,) for i in range(38)])
        conn.execute("""INSERT INTO support_messages(ticket_id,sender,content,created_at)
                        VALUES(1,'admin','Ответ','2024-12-31 23:59:59')""")
        conn.execute("""INSERT INTO support_messages(ticket_id,sender,content,created_at)
                        VALUES(1,'user',?,'2025-01-01 00:00:00')""", ("а" * 4000,))
        conn.execute("UPDATE support_tickets SET status='closed' WHERE ticket_id=1")
        assert conn.execute("SELECT waiting_since FROM support_tickets WHERE ticket_id=1").fetchone() == (None,)
        conn.execute("UPDATE support_tickets SET status='open' WHERE ticket_id=1")
        plan = conn.execute("EXPLAIN QUERY PLAN SELECT q.ticket_id FROM support_tickets q ORDER BY "
                            + queue._order({}) + " LIMIT 10").fetchall()
        assert any("idx_support_queue" in row[3] for row in plan)
        assert not any("TEMP B-TREE" in row[3] for row in plan)
    temp_db.run_migration()
    rows, total = queue.page({}, per_page=100000)
    assert total == 38 and len(rows) == 10
    assert rows[0]["ticket_id"] == 1 and rows[0]["waiting_since"] == "2025-01-01 00:00:00"
    assert rows[0]["last_message"] == "а" * 256 and "payment_snapshot" not in rows[0]
    assert len(database.get_ticket_messages(1)[-1]["content"]) == 4000
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute("DELETE FROM support_messages WHERE ticket_id=1 AND sender='user'")
    assert queue.ticket(1)["waiting_since"] is None


def test_catalog_defaults_and_replay(temp_db):
    from shop_bot.smart_support import options

    catalogs = options(100)["catalogs"]
    regions = catalogs["region"]
    assert len(regions) == len(set(regions)) == 83
    assert regions == sorted(regions, key=str.casefold)
    assert {"Москва", "Московская область", "Санкт-Петербург", "Чеченская Республика",
            "Республика Дагестан", "Республика Саха (Якутия)", "Ямало-Ненецкий автономный округ"} <= set(regions)
    assert {"МТС", "МегаФон", "Билайн", "T2 (Tele2)", "Yota", "Ростелеком", "Дом.ру"} <= set(catalogs["operator"])
    assert catalogs["program"] == ["UXWay", "DoDo APP", "INCY", "Happ"]

    first, second, third = queue.catalog("region")[:3]
    queue.edit_catalog("region", "delete", first["id"])
    queue.edit_catalog("region", "toggle", second["id"])
    queue.edit_catalog("region", "rename", third["id"], "Свой регион")
    before = queue.catalog("region")
    temp_db.run_migration()
    assert queue.catalog("region") == before
    assert options(100)["catalogs"]["region"] == ["Свой регион", *regions[3:]]


def test_catalog_upgrade_preserves_custom_order_and_disabled_names(temp_db):
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute("DROP TABLE support_catalog_migrations")
        conn.execute("DELETE FROM support_catalog")
        conn.executemany("INSERT INTO support_catalog(kind,name,position,enabled) VALUES(?,?,?,?)", [
            ("operator", "мтс", 7, 0), ("operator", "Своя сеть", 2, 1),
            ("region", "Московская   область", 5, 1), ("program", "Клиент", 1, 1),
        ])
    temp_db.run_migration()
    temp_db.run_migration()
    operators = queue.catalog("operator")
    assert [(row["name"], row["enabled"]) for row in operators[:2]] == [("Своя сеть", 1), ("мтс", 0)]
    assert not any(row["name"] == "МТС" for row in operators)
    assert len(queue.catalog("region")) == 83
    assert [r["name"] for r in queue.catalog("program")] == ["Клиент", "UXWay", "DoDo APP", "INCY", "Happ"]


def test_region_upgrade_removes_only_previous_defaults_once(temp_db):
    from shop_bot.data_manager.db.support_catalog import LEGACY_REGIONS
    from shop_bot.smart_support import options

    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute("DELETE FROM support_catalog_migrations WHERE version=3")
        conn.executemany("INSERT INTO support_catalog(kind,name,position) VALUES('region',?,100)",
                         [(name,) for name in LEGACY_REGIONS])
        conn.execute("INSERT INTO support_catalog(kind,name,position) VALUES('region','Свой регион',105)")
        conn.execute("INSERT INTO support_profiles(user_id,region,operator,program) VALUES(801,'Севастополь','МТС','Happ')")
        conn.execute("INSERT INTO support_tickets(user_id,region) VALUES(801,'Севастополь')")
    temp_db.run_migration()
    assert not set(LEGACY_REGIONS).intersection(row["name"] for row in queue.catalog("region"))
    assert "Свой регион" in options(801)["catalogs"]["region"]
    assert queue.profile(801)["region"] == temp_db.get_user_tickets(801)[0]["region"] == "Севастополь"
    queue.edit_catalog("region", "add", name="Севастополь")
    temp_db.run_migration()
    assert options(801)["catalogs"]["region"].count("Севастополь") == 1


def test_program_upgrade_from_v1_preserves_admin_changes(temp_db):
    from shop_bot.smart_support import options

    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute("DELETE FROM support_catalog_migrations WHERE version=2")
        conn.execute("DELETE FROM support_catalog WHERE kind='program' OR name='Москва'")
        conn.execute("INSERT INTO support_catalog(kind,name,position,enabled) VALUES('program','dodo   app',7,0)")
    temp_db.run_migration()
    assert "Москва" not in options(100)["catalogs"]["region"]
    assert options(100)["catalogs"]["program"] == ["UXWay", "INCY", "Happ"]
    programs = queue.catalog("program")
    assert [r["name"] for r in programs] == ["dodo   app", "UXWay", "INCY", "Happ"]
    queue.edit_catalog("program", "delete", programs[-1]["id"])
    temp_db.run_migration()
    assert options(100)["catalogs"]["program"] == ["UXWay", "INCY"]


def test_catalog_order_normalization_and_history(temp_db):
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute("DELETE FROM support_catalog")
        conn.execute("""INSERT INTO support_tickets(user_id,region,operator,program)
                        VALUES (100,'Новый город','Ручной ввод','Клиент')""")
        conn.execute("""INSERT INTO support_profiles(user_id,region,operator,program)
                        VALUES (100,'Новый город','Ручной ввод','Клиент')""")
    queue.edit_catalog("region", "add", name="  Новый  город ")
    queue.edit_catalog("region", "add", name="Второй")
    queue.edit_catalog("program", "add", name="Новый город")
    first, second = queue.catalog("region")
    assert first["name"] == "Новый город"
    queue.edit_catalog("region", "toggle", first["id"])
    assert not queue.catalog("region")[0]["enabled"]
    with pytest.raises(ValueError, match="уже есть"):
        queue.edit_catalog("region", "rename", second["id"], "Новый\tГОРОД")
    with pytest.raises(ValueError, match="не найдена"):
        queue.edit_catalog("operator", "delete", first["id"])
    with pytest.raises(ValueError):
        queue.edit_catalog("program", "add", name="   ")
    queue.edit_catalog("region", "up", second["id"])
    assert queue.catalog("region")[0]["id"] == second["id"]
    queue.edit_catalog("region", "down", second["id"])
    assert queue.catalog("region")[1]["id"] == second["id"]
    queue.edit_catalog("region", "rename", first["id"], "Город")
    queue.edit_catalog("region", "delete", first["id"])
    assert [entry["name"] for entry in queue.catalog("region")] == ["Второй"]
    assert queue.profile(100)["region"] == "Новый город" and not queue.profile(101)
    assert queue.catalog("operator") == []
    assert queue.filter_options() == dict(region=["Новый город"], operator=["Ручной ввод"], program=["Клиент"])


def test_search_refund_and_operation_ids_without_duplicates(temp_db):
    tid = database.create_support_ticket(123)
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute("UPDATE support_tickets SET category='refund', payment_id='pay' WHERE ticket_id=?", (tid,))
        conn.executemany("""
            INSERT INTO support_refund_operations(
                operation_id,decision_id,ticket_id,user_id,payment_id,provider,provider_id,
                merchant,refund_id,actor,mode,amount,currency,total,returned,state,retry_at
            ) VALUES (?,?,?,?,'pay','test','provider','test',?,'admin','manual',1,'RUB',3,0,'succeeded',0)
        """, [
            ("local-a", 1, tid, 123, "external-a"),
            ("local-b", 2, tid, 123, "external-b"),
            ("old-id", 3, tid, 456, "other-user"),
        ])
    for query in ("local-a", "external-b", "EXTERNAL"):
        rows, total = queue.page({"q": query})
        assert total == 1 and rows[0]["ticket_id"] == tid
        assert rows[0]["refund_status"] == "Возвращено частично"
    assert queue.page({"q": "other-user"}) == ([], 0)


def test_refund_status_for_current_page_in_one_query(temp_db, monkeypatch):
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.executemany(
            "INSERT INTO support_tickets(ticket_id,user_id,category,payment_id) VALUES (?,?, 'refund', ?)",
            [(i, i, f"pay{i}") for i in range(1, 9)],
        )
        conn.executemany("""
            INSERT INTO support_refund_decisions(
                id,ticket_id,payment_id,actor,choice,ground,reason,version,facts,snapshot
            ) VALUES (?,?,?,'admin',?,'law','test','1','{}','{}')
        """, [(i, i, f"pay{i}", "approve") for i in range(2, 9)] + [
            (9, 6, "pay6", "approve"), (10, 8, "pay8", "deny"),
        ])
        conn.executemany("""
            INSERT INTO support_refund_operations(
                operation_id,decision_id,ticket_id,user_id,payment_id,provider,provider_id,
                merchant,actor,mode,amount,currency,total,returned,state,retry_at
            ) VALUES (?,?,?,?,?,'test','remote','store','admin','api',1,'RUB',2,0,?,0)
        """, [
            ("a", 3, 3, 3, "pay3", "pending"),
            ("b", 4, 4, 4, "pay4", "unknown"),
            ("c", 5, 5, 5, "pay5", "failed"),
            ("d", 6, 6, 6, "pay6", "succeeded"),
            ("e", 9, 6, 6, "pay6", "succeeded"),
            ("f", 7, 7, 7, "pay7", "succeeded"),
        ])
    statements = []
    connect = sqlite3.connect

    def trace(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(sqlite3, "connect", trace)
    rows, total = queue.page({"category": "refund"})
    assert total == 8
    assert [row["refund_status"] for row in rows] == [
        "Нет выплат", "Ожидает исполнения", "В обработке", "Нужна сверка",
        "Ошибка", "Возвращено полностью", "Возвращено частично", "Нет выплат",
    ]
    assert len([s for s in statements if "support_refund_" in s]) == 1
    assert queue.page({"category": "refund"}, page=3, per_page=3) == (rows[6:], total)


def test_catalog_parallel_add(temp_db):
    initial = len(queue.catalog("operator"))

    def add(name):
        def submit():
            try:
                queue.edit_catalog("operator", "add", name=name)
                return True
            except ValueError:
                return False
        return submit

    assert sum(_concurrent(add("Моя  сеть"), add("моя СЕТЬ"), add("Моя\tсеть"))) == 1
    assert len(queue.catalog("operator")) == initial + 1
