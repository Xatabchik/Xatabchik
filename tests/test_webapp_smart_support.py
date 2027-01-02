"""Both web entry points share the same authenticated support intake."""
import sqlite3

import pytest

from conftest import insert_user, issue_auth_token, make_telegram_init_data
from shop_bot import smart_support


PNG = ("screen.png", b"\x89PNG\r\n\x1a\n" + bytes(20), "image/png")
PDF = ("proof.pdf", b"%PDF-1.7\n", "application/pdf")
UID = 93901
OTHER = 93902


@pytest.fixture(params=["miniapp", "cabinet"])
def browser(request, temp_db, app_client, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from shop_bot.webapp import site

    monkeypatch.setattr(temp_db, "get_ticket_media_root", lambda: str(tmp_path / "files"))
    insert_user(temp_db.DB_FILE, UID, "web")
    insert_user(temp_db.DB_FILE, OTHER, "other")
    temp_db.update_setting("webapp_enabled", "true")
    if request.param == "miniapp":
        client = app_client
        client.headers["Authorization"] = "Bearer " + issue_auth_token(UID)
    else:
        client = TestClient(site.app)
        client.cookies.set("auth_token", issue_auth_token(UID))
    client.headers["Origin"] = "http://testserver"
    return client


def test_native_support_entry_points(browser, temp_db):
    temp_db.update_setting("support_bot_username", "must_not_appear")
    html = browser.get("/cabinet" if browser.cookies else "/").text
    assert "/static/js/support.js?v=" in html
    page = html.split('id="support-page"', 1)[1].split('id="bottom-nav"', 1)[0]
    assert "t.me" not in page and "support-subject-input" not in page
    assert "support-history" in page and "support-refund" in page
    assert page.count("data-support-category=") == 5
    assert 'data-support-category="refund"' not in page and "Запросить возврат" not in page
    response = browser.post("/api/support/options", json={})
    assert "no-store" in response.headers["cache-control"]
    data = response.json()
    assert data["ok"] and len(data["categories"]) == 5 and "reasons" not in data
    for category in data["categories"]:
        assert f'data-support-category="{category}"' in page


@pytest.mark.parametrize("category,fields,files", [
    ("missing", {}, {"receipt": PDF}),
    ("renewal", {}, {"receipt": PNG}),
    ("balance", {}, {"receipt": PDF}),
    ("connection", {"region": "<Москва>", "operator": "Мой", "program": "Своя"},
     {"ping": PNG, "settings": PNG}),
    ("idea", {"text": "<b>Идея</b>"}, {}),
])
def test_public_categories(browser, temp_db, category, fields, files):
    result = browser.post("/api/support/create", data={"user_id": OTHER, "category": category, **fields},
                          files=files).json()
    assert result["ok"], result
    ticket_id = result["ticket_id"]
    ticket = temp_db.get_ticket(ticket_id)
    assert ticket["user_id"] == UID and ticket["category"] == category
    assert not temp_db.get_user_tickets(OTHER)
    status = browser.post("/api/support/status", json={}).json()
    assert status["ticket_id"] == ticket_id
    assert status["category"] == status["tickets"][0]["category"] == category
    assert "payment_snapshot" not in status
    assert len(status["messages"]) == len(files) + 1
    for msg in status["messages"][1:]:
        assert msg["has_media"] and "media" not in msg
        attachment = browser.get(f"/api/support/ticket-file/{msg['message_id']}")
        assert attachment.status_code == 200
        assert attachment.headers["X-Content-Type-Options"] == "nosniff"
        assert attachment.headers["Cache-Control"] == "private, no-store"
        if msg["media_kind"] == "pdf":
            assert attachment.headers["content-type"] == "application/pdf"
            assert attachment.headers["content-disposition"].startswith("attachment;")
            assert attachment.content == PDF[1]
    if category == "connection":
        options = browser.post("/api/support/options", json={}).json()
        assert options["profile"] == fields
        assert fields["region"] not in options["catalogs"]["region"]
        assert [msg["content"] for msg in status["messages"][1:]] == ["Пинг", "Настройки программы"]
    if category == "idea":
        assert status["messages"][0]["content"] == fields["text"]
    duplicate = browser.post("/api/support/create", data={"category": "idea", "text": "Ещё"}).json()
    assert not duplicate["ok"] and len(temp_db.get_user_tickets(UID)) == 1


def test_reject_missing_or_conflicting_ping_evidence(browser, temp_db):
    data = {"category": "connection", "region": "Москва", "operator": "МТС", "program": "Happ"}
    assert not browser.post("/api/support/create", data=data, files={"settings": PNG}).json()["ok"]
    data["skip_ping"] = "true"
    for files in ({}, {"settings": PDF}, {"settings": PNG, "ping": PNG}):
        assert not browser.post("/api/support/create", data=data, files=files).json()["ok"]
    assert not browser.post("/api/support/create", data={"category": "missing", "skip_ping": "true"}).json()["ok"]
    assert not temp_db.get_user_tickets(UID)


def test_skip_ping_with_settings_only(browser, temp_db):
    options = browser.post("/api/support/options", json={}).json()
    assert {"uxway", "dodo app", "incy", "happ", "default"} <= options["ping_guides"].keys()
    data = {"category": "connection", "region": "Москва", "operator": "МТС", "program": "Happ", "skip_ping": "true"}
    result = browser.post("/api/support/create", data=data, files={"settings": PNG}).json()
    assert result["ok"], result
    message, settings = temp_db.get_ticket_messages(result["ticket_id"])
    assert "пропустил проверку пинга" in message["content"]
    assert settings["attachment_kind"] == "settings"
    assert "skip_ping" not in browser.post("/api/support/options", json={}).json()["profile"]


def test_validation_leaves_no_ticket_or_files(browser, temp_db, tmp_path):
    assert not browser.post("/api/support/create", json={"subject": "Legacy"}).json()["ok"]
    assert not browser.post("/api/support/create", data={"category": "idea", "text": "  "}).json()["ok"]
    assert not browser.post("/api/support/create", data={"category": "missing"}).json()["ok"]
    assert not browser.post("/api/support/create", data={"category": "refund", "reason": "auto"},
                            files={"receipt": PDF}).json()["ok"]
    connection = {"category": "connection", "region": "Москва", "operator": "А", "program": "Б"}
    assert not browser.post("/api/support/create", data=connection, files={"ping": PNG, "settings": PDF}).json()["ok"]
    assert not temp_db.get_user_tickets(UID)
    assert not (tmp_path / "files").exists()
    assert not browser.post("/api/support/options", json={}).json()["profile"]


def test_payment_options_and_ownership(browser, temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany("""
            INSERT INTO transactions(payment_id,user_id,status,amount_rub,payment_method,created_date)
            VALUES (?, ?, 'paid', 124, ?, ?)
        """, [
            ("other", OTHER, "Balance", "2025-02-04"),
            ("debit", UID, "Balance", "2025-02-03"),
            ("card", UID, "YooKassa", "2025-02-02"),
            ("older", UID, "YooKassa", "2025-02-01"),
        ])
    first = browser.post("/api/support/options", json={"user_id": OTHER}).json()
    assert [p["payment_id"] for p in first["payments"]] == ["debit", "card"]
    assert first["has_more"] and first["payments"][0]["verified_debit"]
    second = browser.post("/api/support/options", json={"offset": 2}).json()
    assert not second["has_more"] and [p["payment_id"] for p in second["payments"]] == ["older"]
    for pid in ("other", "card"):
        invalid = browser.post("/api/support/create", data={
            "category": "missing", "payment_id": pid, "verified_debit": "true",
        }).json()
        assert not invalid["ok"] and not temp_db.get_user_tickets(UID)
    valid = browser.post("/api/support/create", data={"category": "missing", "payment_id": "debit"}).json()
    assert valid["ok"] and temp_db.get_ticket(valid["ticket_id"])["payment_id"] == "debit"
    linked = {"existing_ticket_id": valid["ticket_id"]}
    assert smart_support.invite_refund(temp_db.get_ticket(valid["ticket_id"]), "panel:test")
    selected = browser.post("/api/support/options", json=linked).json()
    assert selected["selected_payment"]["payment_id"] == "debit"
    assert "provider_id" not in str(selected)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("UPDATE transactions SET user_id=? WHERE payment_id='debit'", (OTHER,))
    denied = browser.post("/api/support/options", json=linked).json()
    assert not denied["ok"] and "debit" not in str(denied)


def test_web_ticket_gets_a_forum_card_with_refund_action(browser, temp_db, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from shop_bot.webapp import handlers

    temp_db.update_setting("support_bot_token", "local")
    temp_db.update_setting("support_forum_chat_id", "-100123")
    bot = AsyncMock()
    bot.get_chat.return_value = SimpleNamespace(username="web")
    bot.create_forum_topic.return_value = SimpleNamespace(message_thread_id=33)
    monkeypatch.setattr(handlers, "Bot", Mock(return_value=bot))
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("INSERT INTO vpn_keys(user_id,host_name) VALUES (?, 'EU-91')", (UID,))
        conn.execute("""INSERT INTO transactions(user_id,payment_id,amount_rub,status,payment_method)
                        VALUES (?, 'web-card', 603, 'paid', 'YooKassa')""", (UID,))
    result = browser.post("/api/support/create", data={"category": "missing"}, files={"receipt": PDF}).json()
    tid = result["ticket_id"]
    assert temp_db.get_ticket(tid)["message_thread_id"] == 33
    card = bot.send_message.await_args.kwargs
    assert card["chat_id"] == -100123 and card["message_thread_id"] == 33
    assert "EU-91" in card["text"] and "603.00 ₽" in card["text"]
    public = browser.post("/api/support/status", json={}).text
    assert "EU-91" not in public and "603.00" not in public
    assert any(b.callback_data == f"admin_refund_{tid}" for row in card["reply_markup"].inline_keyboard for b in row)
    assert smart_support.invite_refund(temp_db.get_ticket(tid), "telegram:1")
    result = browser.post("/api/support/create", data={
        "category": "refund", "existing_ticket_id": tid, "reason": "no_access",
    }, files={"receipt": PDF}).json()
    assert result["ok"]
    bot.create_forum_topic.assert_awaited_once()
    assert bot.send_message.await_count == 2
    card = bot.send_message.await_args.kwargs
    assert not any(b.callback_data == f"admin_refund_{tid}" for row in card["reply_markup"].inline_keyboard for b in row)


def test_request_refund_inside_own_ticket_only(browser, temp_db):
    own = temp_db.create_support_ticket(UID, "Старый тикет")
    other = temp_db.create_support_ticket(OTHER, "Чужой тикет")
    assert smart_support.invite_refund(temp_db.get_ticket(other), "panel:test")
    assert not browser.post("/api/support/options", json={"existing_ticket_id": other}).json()["ok"]
    data = {"category": "refund", "reason": "no_access"}
    linked = {"existing_ticket_id": own}
    assert not browser.post("/api/support/status", json={}).json()["can_request_refund"]
    assert not browser.post("/api/support/options", json=linked).json()["ok"]
    assert not browser.post("/api/support/create", data={**data, **linked}, files={"receipt": PDF}).json()["ok"]
    assert smart_support.invite_refund(temp_db.get_ticket(own), "panel:test")
    assert browser.post("/api/support/status", json={}).json()["can_request_refund"]
    assert browser.post("/api/support/ticket", json={"ticket_id": own}).json()["can_request_refund"]
    assert browser.post("/api/support/options", json=linked).json()["reasons"] == smart_support.REASONS
    for tid, expected in [(other, False), (own, True), (own, False)]:
        result = browser.post("/api/support/create", data={**data, "existing_ticket_id": tid},
                              files={"receipt": PDF}).json()
        assert result["ok"] is expected, result
        if expected:
            assert result["ticket_id"] == own
    assert len(temp_db.get_user_tickets(UID)) == 1
    assert temp_db.get_ticket(own)["category"] == "refund"
    assert not browser.post("/api/support/status", json={}).json()["can_request_refund"]
    assert temp_db.get_ticket(other)["category"] != "refund"


def test_reuse_receipt_only_for_same_payment_in_same_open_ticket(browser, temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("""
            INSERT INTO transactions(payment_id,user_id,status,amount_rub,payment_method,created_date)
            VALUES ('bound', ?, 'paid', 180, 'YooKassa', '2025-01-01')
        """, (UID,))
    result = browser.post("/api/support/create", data={"category": "missing", "payment_id": "bound"},
                          files={"receipt": PDF}).json()
    tid = result["ticket_id"]
    linked = {"existing_ticket_id": tid}
    assert smart_support.invite_refund(temp_db.get_ticket(tid), "panel:test")
    options = browser.post("/api/support/options", json=linked).json()
    assert options["selected_payment"]["receipt_on_file"] is True
    assert "receipt_on_file" not in options["payments"][0]
    refund = {"category": "refund", "reason": "no_access", "payment_id": "bound"}
    converted = browser.post("/api/support/create", data={**linked, **refund}).json()
    assert converted["ok"] and converted["ticket_id"] == tid
    assert sum(bool(m.get("media")) for m in temp_db.get_ticket_messages(tid)) == 1
    assert browser.post("/api/support/close", json={"ticket_id": tid}).json()["ok"]
    assert not browser.post("/api/support/create", data={**refund, "receipt_on_file": True}).json()["ok"]


def test_session_guards_and_no_note_attachments(browser, temp_db, tmp_path):
    tid = temp_db.create_support_ticket(UID, "Private")
    path = tmp_path / "files" / str(tid) / "note.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(PNG[1])
    mid = temp_db.add_support_message(tid, "note", "secret", media=f"{tid}/note.png")
    assert browser.get(f"/api/support/ticket-file/{mid}").status_code == 404
    assert not browser.post("/api/support/ticket", json={"ticket_id": tid}).json()["messages"]
    foreign_tid = temp_db.create_support_ticket(OTHER, "Private")
    foreign_file = path.parent.parent / str(foreign_tid) / "private.png"
    foreign_file.parent.mkdir()
    foreign_file.write_bytes(PNG[1])
    wrong_msg = temp_db.add_support_message(tid, "user", "wrong", media=f"{foreign_tid}/private.png")
    assert browser.get(f"/api/support/ticket-file/{wrong_msg}").status_code == 404
    assert browser.post("/api/support/options", json={"expected_user_id": OTHER}).status_code == 401
    for endpoint in ("send", "create", "upload", "close"):
        assert browser.post(f"/api/support/{endpoint}", headers={"Origin": "https://elsewhere.test"},
                            data={"ticket_id": tid}).status_code == 403
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("UPDATE users SET is_banned=1 WHERE telegram_id=?", (UID,))
    for endpoint in ("status", "options", "create", "send", "ticket", "close"):
        result = browser.post(f"/api/support/{endpoint}",
                              json={"ticket_id": tid, "category": "idea", "text": "x", "message": "x"})
        assert result.status_code == 401, endpoint
    assert browser.post("/api/support/upload", data={"ticket_id": tid}, files={"file": PNG}).status_code == 401


def test_close_during_upload_does_not_leave_orphan(browser, temp_db, tmp_path, monkeypatch):
    from shop_bot.support_bot import ticket_media

    tid = temp_db.create_support_ticket(UID, "Вложение")
    save = ticket_media.save_ticket_media_bytes

    def save_then_close(payload, ticket_id):
        result = save(payload, ticket_id)
        assert result and temp_db.set_ticket_status(ticket_id, "closed")
        return result

    monkeypatch.setattr(ticket_media, "save_ticket_media_bytes", save_then_close)
    response = browser.post("/api/support/upload", data={"ticket_id": tid}, files={"file": PNG})
    assert response.json()["ok"] is False
    assert not temp_db.get_ticket_messages(tid)
    assert not list((tmp_path / "files").rglob("*"))


def test_cookie_post_without_origin_requires_ajax_header(app_client, temp_db):
    insert_user(temp_db.DB_FILE, UID)
    app_client.cookies.set("auth_token", issue_auth_token(UID))
    fields = {"category": "idea", "text": "Предложение"}
    assert app_client.post("/api/support/create", data=fields).status_code == 403
    headers = {"X-Requested-With": "XMLHttpRequest"}
    assert app_client.post("/api/support/create", data=fields, headers={
        **headers, "Sec-Fetch-Site": "cross-site",
    }).status_code == 403
    assert not temp_db.get_user_tickets(UID)
    assert app_client.post("/api/support/create", data=fields, headers=headers).json()["ok"]


def test_authenticated_init_data_and_limits(app_client, temp_db, monkeypatch):
    from shop_bot.webapp import handlers

    insert_user(temp_db.DB_FILE, UID)
    assert app_client.post("/api/support/options", json={"user_id": UID}).status_code == 401
    assert app_client.post("/api/support/create", json={"user_id": UID, "subject": "bad"}).status_code == 401
    auth = {"init_data": make_telegram_init_data(UID)}
    assert app_client.post("/api/support/options", json=auth).json()["ok"]
    monkeypatch.setattr(handlers, "SUPPORT_CREATE_PER_HOUR", 1)
    data = {"category": "idea", "text": "Идея", **auth}
    assert app_client.post("/api/support/create", data=data).json()["ok"]
    assert app_client.post("/api/support/create", data=data).status_code == 429


def test_declared_sizes_checked_before_read(browser, temp_db, monkeypatch):
    from starlette.datastructures import UploadFile
    from shop_bot.support_bot.ticket_media import TICKET_MEDIA_MAX_BYTES

    reads = []

    async def reject_read(*args, **kwargs):
        reads.append(True)
        raise AssertionError("read called before size check")

    monkeypatch.setattr(UploadFile, "read", reject_read)
    huge = ("too-big.png", b"x" * (TICKET_MEDIA_MAX_BYTES + 1), "image/png")
    result = browser.post("/api/support/create", data={"category": "connection"},
                          files={"ping": PNG, "settings": huge})
    assert not result.json()["ok"] and "10 МБ" in result.json()["error"]
    tid = temp_db.create_support_ticket(UID, "Test")
    result = browser.post("/api/support/upload", data={"ticket_id": tid}, files={"file": huge})
    assert not result.json()["ok"] and "10 МБ" in result.json()["error"]
    assert not reads
    assert browser.post("/api/support/create", headers={"Content-Length": str(30 * 1024**2)},
                        files={"receipt": PDF}).status_code == 413
