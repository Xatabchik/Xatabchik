"""Массовые действия с выбранными тикетами: быстрый SQL, Telegram не в HTTP."""
from __future__ import annotations

import threading
import time

from conftest import temp_db  # noqa: F401


class _PanelBot:
    def get_status(self):
        return {"is_running": False}

    def get_loop(self):
        return None

    def get_bot_instance(self):
        return None


def _client(temp_db, monkeypatch, *, sync: bool = True):
    from shop_bot.webhook_server import app as wh_mod

    flask_app = wh_mod.create_webhook_app(_PanelBot())
    flask_app.config["WTF_CSRF_ENABLED"] = False
    flask_app.config["TESTING"] = True
    flask_app.config["BULK_TICKETS_SYNC"] = sync
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess["logged_in"] = True
        sess["username"] = "admin"
    return client, flask_app, wh_mod


def _make_tickets(database, n: int, *, open_n: int | None = None, with_forum: bool = False):
    if open_n is None:
        open_n = n
    ids = []
    for i in range(n):
        tid = database.create_support_ticket(300000 + i, f"Тема {i}")
        database.add_support_message(tid, "user", f"Сообщение {i}")
        if with_forum:
            database.update_ticket_thread_info(tid, "1001", 2000 + i)
        if i >= open_n:
            database.set_ticket_status(tid, "closed")
        ids.append(tid)
    return ids


def test_list_page_shows_bulk_actions(temp_db, monkeypatch):
    _make_tickets(temp_db, 2)
    client, _, _ = _client(temp_db, monkeypatch)
    html = client.get("/support").get_data(as_text=True)
    assert 'formaction="/support/bulk-close?' in html
    assert 'formaction="/support/bulk-delete?' in html
    assert 'data-action="close" disabled' in html and 'data-action="delete" disabled' in html
    assert 'id="sp-page-all"' in html and html.count('name="ticket_id"') == 2
    assert 'name="scope" value="selected"' in html


def _selection(ids):
    return {"scope": "selected", "ticket_id": ids}


def test_bulk_close_updates_only_open_tickets(temp_db, monkeypatch):
    ids = _make_tickets(temp_db, 4, open_n=3)
    client, _, _ = _client(temp_db, monkeypatch)

    resp = client.post("/support/bulk-close", data=_selection(ids), follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert (resp.headers.get("Location") or "").endswith("/support")

    assert temp_db.get_open_tickets_count() == 0
    assert temp_db.get_closed_tickets_count() == 4
    assert temp_db.get_all_tickets_count() == 4
    for tid in ids:
        row = temp_db.get_ticket(tid)
        assert row is not None
        assert row["status"] == "closed"


def test_bulk_delete_removes_tickets_messages_and_media(temp_db, tmp_path, monkeypatch):
    from shop_bot.data_manager import database
    from shop_bot.support_bot.ticket_media import save_ticket_media_bytes

    media_root = tmp_path / "ticket_files"
    monkeypatch.setattr(database, "get_ticket_media_root", lambda: str(media_root))

    ids = _make_tickets(temp_db, 3, open_n=1)
    rel = save_ticket_media_bytes(b"\xff\xd8\xff\xe0tiny", ids[0])
    assert rel
    temp_db.add_support_message(ids[0], "user", "файл", media=rel)
    assert (media_root / str(ids[0])).is_dir()

    client, _, _ = _client(temp_db, monkeypatch, sync=True)
    resp = client.post("/support/bulk-delete", data=_selection(ids), follow_redirects=False)
    assert resp.status_code in (302, 303)

    assert temp_db.get_all_tickets_count() == 0
    assert temp_db.get_ticket(ids[0]) is None
    assert temp_db.get_ticket_messages(ids[0]) == []
    leftover = [p for p in media_root.rglob("*") if p.is_file()] if media_root.exists() else []
    assert leftover == []
    assert not (media_root / str(ids[0])).exists()


def test_bulk_delete_http_does_not_wait_for_followup(temp_db, monkeypatch):
    ids = _make_tickets(temp_db, 8)
    started = threading.Event()
    released = threading.Event()

    def slow_followup(**kwargs):
        started.set()
        released.wait(timeout=5)

    from shop_bot.webhook_server import app as wh_mod

    monkeypatch.setattr(wh_mod, "run_bulk_ticket_followup", slow_followup)
    client, _, _ = _client(temp_db, monkeypatch, sync=False)

    t0 = time.monotonic()
    resp = client.post("/support/bulk-delete", data=_selection(ids), follow_redirects=False)
    elapsed = time.monotonic() - t0

    assert resp.status_code in (302, 303)
    assert elapsed < 0.75
    assert temp_db.get_all_tickets_count() == 0
    assert started.wait(timeout=2)
    released.set()


def test_bulk_close_http_does_not_wait_for_forum(temp_db, monkeypatch):
    ids = _make_tickets(temp_db, 5, with_forum=True)
    started = threading.Event()
    released = threading.Event()

    def slow_followup(**kwargs):
        started.set()
        released.wait(timeout=5)

    from shop_bot.webhook_server import app as wh_mod

    monkeypatch.setattr(wh_mod, "run_bulk_ticket_followup", slow_followup)
    client, _, _ = _client(temp_db, monkeypatch, sync=False)

    t0 = time.monotonic()
    resp = client.post("/support/bulk-close", data=_selection(ids), follow_redirects=False)
    elapsed = time.monotonic() - t0

    assert resp.status_code in (302, 303)
    assert elapsed < 0.75
    assert temp_db.get_open_tickets_count() == 0
    assert started.wait(timeout=2)
    released.set()


def test_bulk_routes_require_login(temp_db, monkeypatch):
    _make_tickets(temp_db, 1)
    from shop_bot.webhook_server import app as wh_mod

    flask_app = wh_mod.create_webhook_app(_PanelBot())
    flask_app.config["WTF_CSRF_ENABLED"] = False
    client = flask_app.test_client()

    close = client.post("/support/bulk-close", follow_redirects=False)
    delete = client.post("/support/bulk-delete", follow_redirects=False)
    assert close.status_code in (302, 303)
    assert delete.status_code in (302, 303)
    assert "/login" in (close.headers.get("Location") or "")
    assert "/login" in (delete.headers.get("Location") or "")
    assert temp_db.get_all_tickets_count() == 1


def test_bulk_close_empty_is_noop(temp_db, monkeypatch):
    client, _, _ = _client(temp_db, monkeypatch)
    resp = client.post("/support/bulk-close", follow_redirects=False)
    assert resp.status_code == 400
    assert temp_db.get_all_tickets_count() == 0


def test_invalid_selection_never_falls_back_to_every_ticket(temp_db, monkeypatch):
    ids = _make_tickets(temp_db, 12)
    client, _, _ = _client(temp_db, monkeypatch)
    for action in ("close", "delete"):
        for data in ({}, {"scope": "selected"}, {"scope": "all"}, _selection(["bad"]), _selection([0]),
                     _selection([ids[0]] * 2), _selection(ids), {"scope": "matching", "ticket_id": ids[:1]}):
            assert client.post("/support/bulk-" + action, data=data).status_code == 400
    assert temp_db.get_open_tickets_count() == len(ids)


def test_only_selected_tickets_receive_forum_and_media_actions(temp_db, monkeypatch):
    ids = _make_tickets(temp_db, 5, open_n=4, with_forum=True)
    client, _, mod = _client(temp_db, monkeypatch)
    actions = []
    monkeypatch.setattr(mod, "run_bulk_ticket_followup", lambda **kw: actions.append(kw))
    result = client.post("/support/bulk-close?status=open&page=2", data=_selection([ids[1], ids[3]]))
    assert result.location == "/support?status=open&page=2"
    assert [temp_db.get_ticket(i)["status"] for i in ids] == ["open", "closed", "open", "closed", "closed"]
    assert {t["ticket_id"] for t in actions[0]["forum_targets"]} == {ids[1], ids[3]}
    assert actions[0]["media_ticket_ids"] == []
    client.post("/support/bulk-delete", data=_selection([ids[1]]))
    assert actions[1]["media_ticket_ids"] == [ids[1]]
    assert [t["ticket_id"] for t in actions[1]["forum_targets"]] == [ids[1]]
    assert not temp_db.get_ticket_messages(ids[1]) and temp_db.get_ticket(ids[1]) is None
    assert all(temp_db.get_ticket_messages(i) for i in ids if i != ids[1])


def test_all_matching_across_pages_respects_filter_and_cutoff(temp_db, monkeypatch):
    ids = _make_tickets(temp_db, 17, open_n=13)
    client, _, _ = _client(temp_db, monkeypatch)
    data = dict(scope="matching", total=13, through=ids[-1], ticket_id=ids[:10])
    new = temp_db.create_support_ticket(7777)
    assert client.post("/support/bulk-delete?status=waiting", data=data).status_code == 302
    assert temp_db.get_all_tickets_count() == 5 and temp_db.get_ticket(new)
    assert all(temp_db.get_ticket(i) for i in ids[13:])
    assert not any(temp_db.get_ticket(i) for i in ids[:13])


def test_select_all_from_last_page_only_closes_matching_tickets(temp_db, monkeypatch):
    ids = _make_tickets(temp_db, 13)
    temp_db.add_support_message(ids[0], "admin", "Уже ответили")
    client, _, _ = _client(temp_db, monkeypatch)
    url = "/support/bulk-close?status=waiting&page=2"
    data = dict(scope="matching", total=12, through=ids[-1], ticket_id=ids[-1:])
    assert client.post(url, data=data).status_code == 400
    assert temp_db.get_open_tickets_count() == 13
    data["ticket_id"] = ids[-2:]
    assert client.post(url, data=data).status_code == 302
    assert temp_db.get_open_tickets_count() == 1
    assert temp_db.get_ticket(ids[0])["status"] == "open"


def test_changed_filter_membership_aborts_the_entire_selection(temp_db, monkeypatch):
    ids = _make_tickets(temp_db, 15)
    client, _, _ = _client(temp_db, monkeypatch)
    temp_db.set_ticket_status(ids[-1], "closed")
    for data in (_selection([ids[0], ids[-1]]), dict(scope="matching", total=15, through=ids[-1], ticket_id=ids[:10])):
        assert client.post("/support/bulk-delete?status=open", data=data).status_code == 302
        assert temp_db.get_all_tickets_count() == 15


def test_followup_paces_forum_calls(temp_db, monkeypatch):
    from shop_bot.webhook_server import app as wh_mod

    calls = []

    def fake_wait(loop, coro, timeout):
        calls.append(timeout)
        try:
            coro.close()
        except Exception:
            pass

    class _Loop:
        def is_running(self):
            return True

    class _Bot:
        async def close_forum_topic(self, chat_id, message_thread_id):
            return None

    monkeypatch.setattr(wh_mod, "_forum_coro_wait", fake_wait)
    targets = [
        {"ticket_id": 1, "forum_chat_id": "10", "message_thread_id": 11},
        {"ticket_id": 2, "forum_chat_id": "10", "message_thread_id": 12},
        {"ticket_id": 3, "forum_chat_id": "10", "message_thread_id": 13},
    ]
    t0 = time.monotonic()
    wh_mod.run_bulk_ticket_followup(
        action="close",
        forum_targets=targets,
        bot=_Bot(),
        loop=_Loop(),
        gap_sec=0.05,
        call_timeout=1,
    )
    elapsed = time.monotonic() - t0
    assert len(calls) == 3
    assert elapsed >= 0.08
