"""Flask integration: queue state, private notes, snapshots and catalog forms."""
from __future__ import annotations

import html
import json
import re
import sqlite3
from concurrent.futures import Future
from datetime import datetime, timezone
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import insert_user


class _Panel:
    def get_status(self):
        return {"is_running": False}

    def get_loop(self):
        return None

    def get_bot_instance(self):
        return None


@pytest.fixture
def client(temp_db, monkeypatch):
    from shop_bot.webhook_server import app

    monkeypatch.setattr(app, "_support_bot_controller", _Panel())
    panel = app.create_webhook_app(_Panel())
    panel.config.update(TESTING=True, WTF_CSRF_ENABLED=True)
    client = panel.test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
        session["username"] = "admin"
    return client


def _csrf(client, path):
    response = client.get(path)
    assert response.status_code == 200
    return re.search('name="csrf_token" value="([^"]+)"', response.text).group(1)


def _ticket(db, user_id, category, **fields):
    tid = db.create_support_ticket(user_id, "Тема обращения")
    with sqlite3.connect(db.DB_FILE) as conn:
        assignments = ", ".join(f"{key} = ?" for key in ("category", *fields))
        conn.execute(f"UPDATE support_tickets SET {assignments} WHERE ticket_id = ?",
                     (category, *fields.values(), tid))
    return tid


def test_panel_authentication_and_csrf(client, temp_db):
    tid = _ticket(temp_db, 7001, "idea")
    card = f"/support/{tid}"
    catalog = "/support/catalog/region"
    assert client.post(card, data={"action": "close"}).status_code == 400
    assert client.post(catalog, data={"action": "add", "name": "Казань"}).status_code == 400
    token = _csrf(client, card)
    with client.session_transaction() as session:
        session.pop("logged_in")
    for url in ("/support", "/support/table.partial", "/support/filter-options", card, f"{card}/messages.json", catalog,
                "/support/problems", "/support/problems/data"):
        response = client.get(url)
        assert response.status_code == 302 and "/login" in response.location
    for path, action in ((card, "close"), (catalog, "add")):
        response = client.post(path, data={"action": action, "name": "Казань", "csrf_token": token})
        assert response.status_code == 302 and "/login" in response.location
    assert temp_db.get_ticket(tid)["status"] == "open"


def test_problem_map_and_private_aggregates(client, temp_db):
    from shop_bot.data_manager.db.support_catalog import REGIONS

    path = "/support/problems"
    assert f'href="{path}"' in client.get("/support").text
    html = client.get(path).text
    assert sorted(re.findall('data-region="([^"]+)"', html)) == sorted(REGIONS)
    endpoint = path + "/data"
    for query in ("days=31", "days=bad", "start=2025-01-01", "start=x&end=y",
                  "start=2010-01-01&end=2010-01-03", "start=2099-01-01&end=2099-01-02"):
        assert client.get(f"{endpoint}?{query}").status_code == 400
    assert client.get(endpoint).json["rows"] == []
    tid = _ticket(temp_db, 715499900, "connection", region="Москва", operator=" мегафон ", program="HAPP")
    temp_db.add_support_message(tid, "user", "Скрытый текст")
    temp_db.add_support_message(tid, "note", "Приватно")
    _ticket(temp_db, 715499901, "idea", region="Москва", operator="МТС", program="Happ")
    response = client.get(endpoint)
    assert "no-store" in response.headers["Cache-Control"]
    data = response.json
    assert len(data["labels"]) == 7
    assert data["rows"] == [dict(bucket=6, region="Москва", operator="МегаФон", program="Happ", count=1, open=1)]
    assert all(text not in str(data) for text in ("Скрытый текст", "Приватно", "715499900"))
    assert client.get(endpoint, query_string={"start": data["today"], "end": data["earliest"]}).status_code == 400


def test_optional_map_regions_only_follow_manual_catalog_entries(client, temp_db):
    from shop_bot import support_queue, smart_support
    from shop_bot.data_manager.db.support_catalog import LEGACY_REGIONS

    path = "/support/problems"
    catalog = "/support/catalog/region"
    token = _csrf(client, catalog)
    _ticket(temp_db, 7363, "connection", region="ДНР", operator="МТС", program="Happ")
    assert client.get(path + "/data").json["rows"][0]["region"] == "Другие регионы"
    assert "ДНР" not in smart_support.options(7363)["catalogs"]["region"]
    for original, label in zip(LEGACY_REGIONS, ("Донецкая область", "Запорожская область", "Луганская область",
                                               "Крым", "Севастополь", "Херсонская область")):
        assert client.post(catalog, data=dict(csrf_token=token, action="add", name=label)).status_code == 302
        regions = re.findall('data-region="([^"]+)"', client.get(path).text)
        assert len(regions) == 84 and label in regions, original
        assert label in smart_support.options(7363)["catalogs"]["region"]
        if label == "Донецкая область":
            assert client.get(path + "/data").json["rows"][0]["region"] == label
        entry = next(r for r in support_queue.catalog("region") if r["name"] == label)
        support_queue.edit_catalog("region", "toggle", entry["id"])
        assert f'data-region="{label}"' not in client.get(path).text


def test_problem_window_moscow_midnight_and_converted_tickets(temp_db):
    from shop_bot.support_problems import report

    now = datetime(2027, 1, 2, 11, 30, tzinfo=timezone.utc)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany("""
            INSERT INTO support_tickets(user_id, category, status, created_at, region, operator, program)
            VALUES (?, ?, ?, ?, ?, 'МТС', 'Happ')
        """, [
            (1, "connection", "closed", "2026-12-03 20:59:59", "Вне периода"),
            (2, "connection", "closed", "2026-12-03 21:00:00", "Свой регион"),
            (3, "connection", "closed", "2027-01-01 20:59:59", "МОСКВА"),
            (4, "connection", "open", "2027-01-01 21:00:00", "Москва"),
            (5, "refund", "closed", "2027-01-01 21:05:00", "москва"),
            (6, "refund", "closed", "2027-01-01 21:06:00", None),
            (7, "connection", "open", "2027-01-02 11:30:01", "Будущее"),
        ])
    month = report(days=30, now=now)
    assert month["earliest"] == "2026-12-04" and len(month["labels"]) == 30
    assert [r["bucket"] for r in month["rows"]] == [0, 28, 29]
    assert month["rows"][0]["region"] == "Свой регион"
    yesterday = report("2027-01-01", "2027-01-01", now=now)
    assert len(yesterday["labels"]) == 24 and [r["bucket"] for r in yesterday["rows"]] == [23]
    today = report(days=1, now=now)
    assert today["labels"][-1] == "14:00"
    assert today["rows"] == [dict(bucket=0, region="Москва", operator="МТС", program="Happ", count=2, open=1)]
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert conn.execute("SELECT count(*) FROM support_tickets").fetchone()[0] == 7


def test_queue_preserves_filters_page_and_return_anchor(client, temp_db):
    from shop_bot.webhook_server.support_admin import PER_PAGE

    fields = dict(region="Свой регион", operator="Оператор", program="Программа")
    for index in range(PER_PAGE + 1):
        tid = _ticket(temp_db, 7100 + index, "connection", **fields)
        temp_db.add_support_message(tid, "user", f"Вопрос {index}")
    temp_db.add_support_message(tid, "note", "Скрытая заметка")
    _ticket(temp_db, 7299, "idea")
    params = dict(fields, category="connection", status="waiting", sort="region", dir="asc", page="2")
    for path in ("/support", "/support/table.partial"):
        response = client.get(path, query_string=params)
        assert response.status_code == 200
        assert "Скрытая заметка" not in response.text
        assert f"Вопрос {PER_PAGE}" in response.text
        card = html.unescape(re.search(rf'href="(/support/{tid}\?[^"]+)"', response.text).group(1))
        assert parse_qs(urlsplit(card).query) == {k: [v] for k, v in params.items()}
    assert f"#ticket-{tid}" in client.get(card).text
    result = client.post(card + "&next=https://example.org", data={
        "csrf_token": _csrf(client, card), "action": "note", "message": "Ещё заметка",
    })
    assert result.location == card
    assert "Ещё заметка" in client.get(card).text
    assert f"#{tid}" in client.get("/support", query_string={"q": f"#{tid}"}).text


def test_queue_is_bounded_and_reuses_counts(client, temp_db, monkeypatch):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany("""
            INSERT INTO support_tickets(user_id, category, region, status)
            VALUES (?, 'connection', 'Ручной регион', 'closed')
        """, [(uid,) for uid in range(1000, 1233)])
    queries = []
    connect = sqlite3.connect

    def trace(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(lambda sql: queries.append(sql) if "support_tickets" in sql else None)
        return conn

    monkeypatch.setattr(sqlite3, "connect", trace)
    for path in ("/support", "/support/table.partial"):
        queries.clear()
        result = client.get(path + "?status=closed&page=12&per_page=9999").text
        assert len(queries) == 2
        assert "support_messages" not in queries[0] and "LIMIT 10 OFFSET 110" in queries[1]
        assert result.count('class="sp-ticket"') == 10
        assert result.index('class="sp-ticket"') < result.index('class="sp-pages"')
        assert 'aria-current="page">12</span>' in result
        assert "Страница 12 из 24" in result
        if path == "/support":
            assert "Ручной регион" not in result.split('id="support-tbody"')[0]
            assert result.index("Массовые действия") < result.index('id="support-tbody"')
        links = re.findall('href="([^"]+)"', result.split('class="sp-pages"')[1].split("</nav>")[0])
        parsed = [parse_qs(urlsplit(html.unescape(link)).query) for link in links]
        assert {q["page"][0] for q in parsed} == {"1", "11", "13", "24"}
        assert all(q["status"] == ["closed"] for q in parsed)
        queries.clear()
        last = client.get(path + "?page=99999").text
        assert len(queries) == 2 and last.count('class="sp-ticket"') == 3
        assert "Страница 24 из 24" in last and 'rel="next"' not in last
    queries.clear()
    assert client.get("/support/filter-options").json["region"] == ["Ручной регион"]
    assert len(queries) == 1


def test_owner_ticket_history_is_paged_separately(client, temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany("INSERT INTO support_tickets(user_id,status,subject) VALUES (77,'closed',?)",
                         [(f"Архив {i}",) for i in range(13)])
    current = _ticket(temp_db, 77, "connection")
    path = f"/support/{current}?page=3&status=open"
    first = client.get(path).text
    assert first.count("Архив ") == 10 and "Архив 12" in first
    second_url = html.unescape(re.search('href="([^"]*history=2[^"]*)"', first).group(1))
    assert parse_qs(urlsplit(second_url).query) == {"history": ["2"], "page": ["3"], "status": ["open"]}
    second = client.get(second_url).text
    assert second.count("Архив ") == 3 and "Архив 0" in second and "Архив 12" not in second


def test_profile_and_diagnostic_snapshot_are_distinct(client, temp_db):
    uid = 7300
    insert_user(temp_db.DB_FILE, uid, username="test_username")
    old = _ticket(temp_db, uid, None)
    temp_db.set_ticket_status(old, "closed")
    tid = _ticket(temp_db, uid, "connection", region="Старый регион", operator="Провод", program="Клиент")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("INSERT INTO support_profiles(user_id,region,operator,program) VALUES(?,?,?,?)",
                     (uid, "Новый регион", "<script>evil()</script>", "Свой клиент"))
        for kind in ("settings", "ping"):
            conn.execute("INSERT INTO support_messages(ticket_id,sender,content,media,attachment_kind) "
                         "VALUES(?, 'user', '', ?, ?)", (tid, f"{tid}/private_{kind}.png", kind))
    response = client.get(f"/support/{tid}")
    assert "Старый регион" in response.text and "Новый регион" in response.text
    assert "<script>evil()" not in response.text and "&lt;script&gt;evil()" in response.text
    assert "private_" not in response.text
    assert f'href="/support/{old}"' in response.text
    assert 'alt="Пинг"' in response.text and 'alt="Настройки программы"' in response.text
    messages = client.get(f"/support/{tid}/messages.json").json["messages"]
    assert [m["attachment_label"] for m in messages] == ["Настройки программы", "Пинг"]
    assert all("media" not in m for m in messages)
    profile = client.get(f"/users/{uid}/details.json").json["user"]["support_profile"]
    assert profile == {"region": "Новый регион", "operator": "<script>evil()</script>", "program": "Свой клиент"}
    for page in (response.text, client.get("/users").text):
        for key in profile:
            assert page.count(f'data-ud-support="{key}"') == 1
        assert "el.textContent = u.support_profile" in page


def test_card_shows_latest_key_and_three_journal_rows_for_ticket_owner(client, temp_db):
    tid = _ticket(temp_db, 7373, "connection")
    path = f"/support/{tid}"
    empty = client.get(path).text
    assert "Ключей нет" in empty and "Транзакций нет" in empty
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany("""
            INSERT INTO vpn_keys (user_id, host_name, user_key_name, created_at, expire_at, subscription_url)
            VALUES (?, ?, 'Мой <ключ>', ?, '2025-10-10 23:30', 'vless://hidden')
        """, [(7373, "Последний сервер", "2025-02-02"), (7373, "Старый сервер", "2025-02-01"),
              (7374, "Чужой сервер", "2025-02-03")])
        conn.executemany("""
            INSERT INTO transactions (user_id, payment_id, amount_rub, status, created_date, payment_method, metadata)
            VALUES (?, ?, ?, ?, ?, 'Balance', '{"action":"extend","private":"hidden-metadata"}')
        """, [(7373, "A", 111, "paid", "2025-03-01"), (7373, "B", 222, "pending", "2025-03-02"),
              (7373, "C", 333, "refunded", "2025-03-02"), (7373, "D", 444, "paid", "2025-01-01"),
              (7374, "E", 555, "paid", "2025-03-03")])
    card = client.get(path).text
    assert "Последний сервер" in card and "Мой &lt;ключ&gt;" in card
    assert "Истёк 11.10.2025 02:30 МСК" in card
    assert card.index("333.00 ₽") < card.index("222.00 ₽") < card.index("111.00 ₽")
    assert "Возвращен" in card and "Ожидает оплаты" in card and "Оплачен" in card
    assert "Продление ключа" in card and "02.03.2025 03:00 МСК" in card
    for hidden in ("444.00 ₽", "555.00 ₽", "Старый сервер", "Чужой сервер", "vless://hidden", "hidden-metadata"):
        assert hidden not in card


def test_card_uses_snapshot_and_never_labels_internal_id_as_provider(client, temp_db):
    provider_id = "remote-" + "9" * 170
    payment = dict(amount="720.00 ₽", method="ЮKassa", status="Оплачен", date="11.01.2025 12:30 МСК",
                   action="Продление", key_id=42, provider_id=provider_id)
    tid = _ticket(temp_db, 7400, "renewal", payment_id="internal-123", payment_snapshot=json.dumps(payment))
    response = client.get(f"/support/{tid}")
    assert f'id="sp-provider-id">{provider_id}</code>' in response.text
    for key in ("amount", "method", "status", "date", "action"):
        assert payment[key] in response.text
    assert "internal-123" in response.text and "#42" in response.text
    tid = _ticket(temp_db, 7401, "missing", payment_id="internal-only", payment_snapshot="{")
    response = client.get(f"/support/{tid}")
    assert "Требует проверки" in response.text and 'id="sp-provider-id"' not in response.text
    assert "internal-only" in response.text


def test_refund_context_precedes_chat_and_preserves_queue_filter(client, temp_db):
    tid = _ticket(temp_db, 7402, "refund", refund_requested_at="2026-01-16 11:30:00",
                  refund_reason="no_access")
    response = client.get(f"/support/{tid}?category=refund")
    assert "Доступ не предоставлен" in response.text
    assert "16.01.2026 14:30 МСК" in response.text
    assert response.text.index('id="refund"') < response.text.index('id="chat-box"')
    assert f'/support/{tid}/refund/decision?category=refund' in response.text
    assert "Деньги:" in client.get("/support?category=refund").text


def test_panel_invites_once_without_approving_a_refund(client, temp_db, monkeypatch):
    from shop_bot.webhook_server import support_admin

    tid = _ticket(temp_db, 7488, "connection")
    temp_db.update_ticket_thread_info(tid, "-112233", 36)
    bot, loop = Mock(), Mock()
    monkeypatch.setattr(_Panel, "get_bot_instance", lambda self: bot)
    monkeypatch.setattr(_Panel, "get_loop", lambda self: loop)
    delivered = Future()
    delivered.set_result(True)
    monkeypatch.setattr(support_admin.asyncio, "run_coroutine_threadsafe", Mock(return_value=delivered))
    card = f"/support/{tid}"
    assert "Пользователь хочет возврат" in client.get(card).text
    data = {"action": "invite_refund"}
    assert client.post(card, data=data).status_code == 400
    data["csrf_token"] = _csrf(client, card)
    for _ in range(2):
        assert client.post(card, data=data).status_code == 302
    updated = temp_db.get_ticket(tid)
    assert updated["refund_invited_by"] == "panel:admin" and updated["refund_invited_at"]
    assert not updated["refund_requested_at"] and updated["category"] == "connection"
    assert len(temp_db.get_ticket_messages(tid)) == 1
    public, forum = bot.send_message.call_args_list
    assert public.kwargs["chat_id"] == 7488
    assert public.kwargs["reply_markup"].inline_keyboard[0][0].callback_data == f"support_refund_{tid}"
    assert forum.kwargs["message_thread_id"] == 36
    assert "Форма возврата открыта" in client.get(card).text
    assert "Пользователь хочет возврат" not in client.get(card).text
    poll = client.get(f"{card}/messages.json").json
    assert poll["refund_invited"] and not poll["refund_requested"]
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("UPDATE support_tickets SET category='refund', refund_requested_at=refund_invited_at "
                     "WHERE ticket_id=?", (tid,))
    poll = client.get(f"{card}/messages.json").json
    assert not poll["refund_invited"] and poll["refund_requested"]
    idea = _ticket(temp_db, 7489, "idea")
    client.post(f"/support/{idea}", data=data)
    assert not temp_db.get_ticket(idea)["refund_invited_at"]


def test_telegram_reply_is_mirrored_and_partial_failure_is_reported(client, temp_db, monkeypatch):
    from shop_bot.webhook_server import support_admin

    tid = _ticket(temp_db, 7499, "balance")
    temp_db.update_ticket_thread_info(tid, "-112233", 36)
    bot, loop = Mock(), Mock()
    monkeypatch.setattr(_Panel, "get_bot_instance", lambda self: bot)
    monkeypatch.setattr(_Panel, "get_loop", lambda self: loop)
    delivered, failed = Future(), Future()
    delivered.set_result(True)
    failed.set_exception(RuntimeError("Telegram unavailable"))
    monkeypatch.setattr(support_admin.asyncio, "run_coroutine_threadsafe", Mock(side_effect=[delivered, failed]))
    card = f"/support/{tid}"
    token = _csrf(client, card)
    client.post(card, data={"csrf_token": token, "action": "note", "message": "Скрыто"})
    bot.send_message.assert_not_called()
    client.post(card, data={"csrf_token": token, "action": "reply", "message": "Проверяем <ID>"})
    public, forum = bot.send_message.call_args_list
    assert public.kwargs["chat_id"] == 7499 and public.kwargs["parse_mode"] is None
    assert forum.kwargs["chat_id"] == -112233 and forum.kwargs["message_thread_id"] == 36
    assert "Проверяем <ID>" in forum.kwargs["text"] and forum.kwargs["parse_mode"] is None
    with client.session_transaction() as session:
        assert any(level == "warning" and "форум" in msg for level, msg in session["_flashes"])


def test_reply_failure_notes_and_reopen_conflict(client, temp_db):
    tid = _ticket(temp_db, 7500, "idea")
    temp_db.add_support_message(tid, "user", "Хочу тёмную тему")
    card = f"/support/{tid}"
    token = _csrf(client, card)

    def post(action, message=""):
        return client.post(card, data={"action": action, "message": message, "csrf_token": token})

    assert "Оплата на момент обращения" not in client.get(card).text
    post("note", "На обсуждение")
    assert temp_db.get_ticket(tid)["waiting_since"]
    assert "На обсуждение" not in client.get("/support").text
    post("reply", "Спасибо!")
    assert not temp_db.get_ticket(tid)["waiting_since"]
    with client.session_transaction() as session:
        assert any(category == "warning" and "Telegram" in message for category, message in session["_flashes"])
    post("close")
    post("reply", "Нельзя отправить")
    assert [m["sender"] for m in temp_db.get_ticket_messages(tid)] == ["user", "note", "admin"]
    other = _ticket(temp_db, 7500, "idea")
    post("open")
    assert temp_db.get_ticket(tid)["status"] == "closed"
    temp_db.set_ticket_status(other, "closed")
    post("open")
    assert temp_db.get_ticket(tid)["status"] == "open"


def test_catalog_search_order_state_and_validation(client, temp_db):
    from shop_bot import support_queue

    path = "/support/catalog/region"
    assert "Москва" in client.get(path).text
    assert "МегаФон" in client.get("/support/catalog/operator").text
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("DELETE FROM support_catalog WHERE kind = 'region'")
    token = _csrf(client, path)

    def edit(action, **params):
        return client.post(path, data={"csrf_token": token, "action": action, **params})

    assert client.get("/support/catalog/unknown").status_code == 404
    assert edit("unexpected").status_code == 400
    assert edit("delete", entry_id=-1).status_code == 400
    for name in ("Север", "Юг", "  сЕВЕР "):
        assert edit("add", name=name).status_code == 302
    entries = support_queue.catalog("region")
    assert [entry["name"] for entry in entries] == ["Север", "Юг"]
    assert all(entry["name"] != "Север" for entry in support_queue.catalog("operator"))
    key = entries[0]["id"]
    edit("down", entry_id=key)
    assert support_queue.catalog("region")[1]["id"] == key
    edit("up", entry_id=key)
    edit("rename", entry_id=key, name="Северо-Запад")
    edit("toggle", entry_id=key)
    response = client.get(path, query_string={"q": "запад"})
    assert "Северо-Запад" in response.text and "Юг" not in response.text
    assert "Отключено" in response.text and 'data-confirm="Удалить' in response.text
    edit("delete", entry_id=key)
    assert [entry["name"] for entry in support_queue.catalog("region")] == ["Юг"]
