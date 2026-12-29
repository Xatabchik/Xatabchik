"""Рассылка уходит на почту, если адрес указан."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from conftest import insert_user, temp_db  # noqa: F401


def test_cabinet_notifications_include_broadcast(temp_db):
    from fastapi.testclient import TestClient
    from shop_bot.data_manager import database
    from shop_bot.webapp.site import app
    from conftest import issue_auth_token

    insert_user(database.DB_FILE, telegram_id=44001, username="cabinet")
    insert_user(database.DB_FILE, telegram_id=44002, username="other")
    note_id = database.add_cabinet_notification(44001, "Проверка", "Текст рассылки")
    assert note_id
    token = issue_auth_token(44001)
    site = TestClient(app, base_url="https://shop.example")
    assert site.get("/api/site/notifications").status_code == 401
    site.cookies.set("auth_token", token)
    payload = site.get("/api/site/notifications").json()
    assert payload["notifications"][0]["id"] == f"broadcast-{note_id}"
    assert payload["notifications"][0]["title"] == "Проверка"
    assert payload["notifications"][0]["message"] == "Текст рассылки"
    other = TestClient(app, base_url="https://shop.example")
    other.cookies.set("auth_token", issue_auth_token(44002))
    assert other.get("/api/site/notifications").json() == {"notifications": []}
    from shop_bot.webapp.handlers import app as mini_app

    mini = TestClient(mini_app)
    assert mini.get("/api/site/notifications").status_code == 401
    mini.cookies.set("auth_token", token)
    mini_payload = mini.get("/api/site/notifications").json()
    assert mini_payload["notifications"][0]["id"] == f"broadcast-{note_id}"
    assert mini_payload["notifications"][0]["message"] == "Текст рассылки"


def test_html_broadcast_becomes_plain_email():
    from shop_bot.broadcast_delivery import bot_broadcast_email_body, html_to_plain

    assert html_to_plain('<b>Привет</b> <a href="https://example.com">сайт</a>') == (
        "Привет сайт (https://example.com)"
    )
    message = SimpleNamespace(
        text=None,
        caption="<i>Новость</i>",
        photo=[object()],
        video=None,
        animation=None,
        document=None,
        audio=None,
        voice=None,
        sticker=None,
    )
    body = bot_broadcast_email_body(message, button_text="Открыть", button_url="https://example.com")
    assert "Новость" in body
    assert "Открыть: https://example.com" in body


def test_campaign_send_emails_users_with_address(temp_db, monkeypatch):
    from shop_bot.data_manager import database
    from shop_bot.data_manager import scheduler

    insert_user(database.DB_FILE, telegram_id=41001, username="both", auth_email="both@example.com")
    insert_user(database.DB_FILE, telegram_id=41002, username="bot_only")
    insert_user(
        database.DB_FILE,
        telegram_id=999000000410,
        username="mail_only",
        auth_email="mail@example.com",
    )
    insert_user(
        database.DB_FILE,
        telegram_id=41003,
        username="blocked",
        is_unreachable=1,
        auth_email="blocked@example.com",
    )
    campaign_id = database.create_broadcast_campaign("Новости", "<b>Текст</b>", 72, "all")

    telegram_ids = []
    emails = []

    class _Bot:
        async def send_message(self, user_id, text, parse_mode=None):
            telegram_ids.append(int(user_id))

    def _email(user, subject, body):
        emails.append((user.get("auth_email"), subject, body))
        return True

    monkeypatch.setattr(scheduler, "send_broadcast_email", _email)
    asyncio.run(scheduler.check_broadcast_campaigns(_Bot()))

    assert 41001 in telegram_ids
    assert 41002 in telegram_ids
    assert 999000000410 not in telegram_ids
    assert 41003 not in telegram_ids
    assert ("both@example.com", "Новости", "Текст") in emails
    assert ("mail@example.com", "Новости", "Текст") in emails
    assert ("blocked@example.com", "Новости", "Текст") in emails
    pending = database.get_pending_broadcast_recipients(campaign_id, 72)
    assert 41001 not in pending
    assert 999000000410 not in pending
    assert 41003 not in pending
    for uid in (41001, 41002, 999000000410, 41003):
        notes = database.list_cabinet_notifications(uid)
        assert notes and notes[0]["title"] == "Новости"
        assert notes[0]["message"] == "Текст"


def test_admin_send_now_emails_and_skips_telegram_for_email_only(temp_db, monkeypatch):
    import re
    from shop_bot.webhook_server import app as app_module

    database = temp_db
    insert_user(database.DB_FILE, telegram_id=42001, username="tg", auth_email="tg@example.com")
    insert_user(
        database.DB_FILE,
        telegram_id=999000000420,
        username="mail",
        auth_email="mail@example.com",
    )
    campaign_id = database.create_broadcast_campaign("Акция", "<b>Скидка</b>", 72, "all")

    bot_ids = []
    emails = []

    def _bot(user_id, text):
        bot_ids.append(int(user_id))
        return True

    def _email(user, subject, body):
        emails.append(user.get("auth_email"))
        return True

    monkeypatch.setattr(app_module, "_send_bot_message_now", _bot)
    monkeypatch.setattr("shop_bot.broadcast_delivery.send_plain_email", lambda *args, **kwargs: True)
    monkeypatch.setattr("shop_bot.broadcast_delivery.send_broadcast_email", _email)

    app = app_module.create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get(f"/analytics/broadcasts?view=preview&campaign_id={campaign_id}")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        preview = re.search(rb'name="preview" value="([^"]+)"', page.data).group(1).decode()
        response = client.post(
            f"/analytics/broadcasts/{campaign_id}/send-now",
            data={"csrf_token": token, "preview": preview},
            follow_redirects=True,
        )
    assert response.status_code == 200
    assert bot_ids == [42001]
    assert "tg@example.com" in emails
    assert "mail@example.com" in emails
    assert "Вручную".encode() in response.data
    run, = database.get_broadcast_runs(campaign_id)
    assert run["source"] == "manual"
    assert (run["telegram"], run["email"], run["cabinet"], run["sent"]) == (1, 2, 2, 2)
    assert database.list_cabinet_notifications(42001)[0]["message"] == "Скидка"
    assert database.list_cabinet_notifications(999000000420)[0]["title"] == "Акция"


def test_bot_broadcast_emails_when_address_is_set(temp_db, monkeypatch):
    import json
    from shop_bot.bot.admin_handlers import get_admin_router
    from shop_bot.bot.admin_router import mailing

    database = temp_db
    insert_user(database.DB_FILE, telegram_id=43001, username="tg", auth_email="tg@example.com")
    insert_user(
        database.DB_FILE,
        telegram_id=999000000430,
        username="mail",
        auth_email="mail@example.com",
    )
    insert_user(
        database.DB_FILE,
        telegram_id=43002,
        username="banned",
        is_banned=1,
        auth_email="banned@example.com",
    )

    telegram_ids = []
    emails = []

    def _email(user, subject, body):
        emails.append((user.get("auth_email"), body))
        return True

    monkeypatch.setattr("shop_bot.broadcast_delivery.send_broadcast_email", _email)
    monkeypatch.setattr(mailing, "show_admin_menu", AsyncMock())

    handler = None
    for observer in get_admin_router().callback_query.handlers:
        if observer.callback.__name__ == "confirm_broadcast_handler":
            handler = observer.callback
            break
    assert handler is not None

    message = SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock())
    state = SimpleNamespace(
        get_data=AsyncMock(
            return_value={
                "message_to_send": json.dumps(
                    {
                        "message_id": 7,
                        "date": 1,
                        "chat": {"id": 1, "type": "private"},
                        "text": "Привет всем",
                    }
                )
            }
        ),
        clear=AsyncMock(),
    )
    callback = SimpleNamespace(message=message)
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=lambda **kwargs: telegram_ids.append(int(kwargs["chat_id"]))))

    asyncio.run(handler(callback, state, bot))

    assert 43001 in telegram_ids
    assert 999000000430 not in telegram_ids
    assert 43002 not in telegram_ids
    assert ("tg@example.com", "Привет всем") in emails
    assert ("mail@example.com", "Привет всем") in emails
    assert all(item[0] != "banned@example.com" for item in emails)
    assert database.list_cabinet_notifications(43001)[0]["message"] == "Привет всем"
    assert database.list_cabinet_notifications(999000000430)[0]["message"] == "Привет всем"
    assert database.list_cabinet_notifications(43002) == []
