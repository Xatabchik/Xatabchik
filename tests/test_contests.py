import concurrent.futures
import asyncio
import re
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from shop_bot import contests


def test_admin_creates_a_draft_with_csrf(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert client.get("/contests").status_code == 302
        assert client.get("/contests/tickets.xlsx?id=1").status_code == 302
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get("/contests?new=1")
        assert page.status_code == 200
        assert b'href="/contests"' in page.data
        token = (
            re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
            .group(1)
            .decode()
        )
        assert client.post("/contests").status_code == 400
        data = {
            **contests.DEFAULTS,
            "title": "Проверка конкурса",
            "starts_at": "2036-01-01T10:00",
            "ends_at": "2036-01-02T10:00",
            "csrf_token": token,
        }
        response = client.post("/contests", data=data)
        assert response.status_code == 303
        _, contest, counts, _ = contests.admin_state()
        assert contest["title"] == data["title"]
        assert not contest["enabled"]
        assert contest["draw_at"] == contest["ends_at"]
        assert tuple(counts) == (0, 0)


def test_admin_can_hide_contest_buttons_and_pages(temp_db):
    from shop_bot.bot.keyboards import create_dynamic_main_menu_keyboard
    from shop_bot.webhook_server.app import create_webhook_app

    temp_db.create_button_config(
        "main_menu",
        "contest",
        "🎟 Конкурс",
        callback_data="contest",
        row_position=20,
    )
    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get("/contests")
        assert page.status_code == 200
        assert "Скрыть кнопки и страницы конкурса".encode() in page.data
        token = (
            re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
            .group(1)
            .decode()
        )
        assert client.post("/contests/visibility").status_code == 400
        response = client.post(
            "/contests/visibility",
            data={"csrf_token": token, "hidden": "1"},
        )
        assert response.status_code == 303
        assert contests.ui_hidden() is True
        hidden_menu = create_dynamic_main_menu_keyboard([], False, False)
        hidden_callbacks = [
            button.callback_data
            for row in hidden_menu.inline_keyboard
            for button in row
        ]
        assert "contest" not in hidden_callbacks

        page = client.get("/contests")
        token = (
            re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
            .group(1)
            .decode()
        )
        response = client.post("/contests/visibility", data={"csrf_token": token})
        assert response.status_code == 303
        assert contests.ui_hidden() is False
        shown_menu = create_dynamic_main_menu_keyboard([], False, False)
        shown_callbacks = [
            button.callback_data
            for row in shown_menu.inline_keyboard
            for button in row
        ]
        assert "contest" in shown_callbacks


def test_admin_pause_and_confirm_overdue_draw(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    assert temp_db.get_setting("contests_enabled") == "true"
    now = int(time.time())
    data = {**contests.DEFAULTS, "starts_at": now - 300, "ends_at": now - 180, "draw_at": now - 60}
    cid = contests.save(None, data, True, now=now - 300)
    temp_db.register_user_if_not_exists(89001, "participant", None)
    assert contests.award("paid", 89001, "new", 100, subscription_days=30, now=now - 240) == 1
    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get("/contests")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        url = f"/contests/switch?id={cid}&tab=tickets&tickets_q=participant"
        assert client.post(url, data={"enabled": "0"}).status_code == 400
        assert client.post(url, data={"csrf_token": token}).status_code == 400
        response = client.post(url, data={"enabled": "0", "csrf_token": token})
        assert response.status_code == 303
        assert response.location == url.replace("/switch", "")
        temp_db.initialize_db()
        assert not contests.module_enabled()
        page = client.get(response.location).get_data(as_text=True)
        assert "Общая пауза" in page and "Подтверждаю розыгрыш" in page
        assert "Статус ВСЕМ" not in page and "Удалить ВСЕ</button>" not in page
        assert "participant" in page and "Участвует" in page
        assert client.get(f"/contests/tickets.xlsx?id={cid}").status_code == 200
        client.post("/contests/visibility", data={"hidden": "1", "csrf_token": token})
        for old in ("", f"{cid}:{now - 61}"):
            client.post(url, data={"enabled": "1", "csrf_token": token, "confirm_draw": old})
            assert not contests.module_enabled()
        client.post(url, data={"enabled": "1", "csrf_token": token, "confirm_draw": f"{cid}:{now - 60}"})
        assert contests.module_enabled() and contests.ui_hidden()
        assert contests.draw_due() == cid
        assert contests.draw_due() is None
        contests.set_module_enabled(False)
        assert "Разыгран" in client.get(f"/contests?id={cid}&tab=results").get_data(as_text=True)
        assert len(contests.admin_state(cid)[3]) == 1


def test_old_contest_phone_buttons_and_pending_contact_are_disabled(temp_db):
    from aiogram import Router
    from shop_bot.bot import phone_ui
    from shop_bot.bot.contest_ui import contest_screen_for

    temp_db.register_user_if_not_exists(89002, "visitor", None)
    contests.set_module_enabled(False)
    text, _ = asyncio.run(contest_screen_for(89002))
    assert "Сейчас конкурсов нет" in text
    router = Router()
    phone_ui.register_phone(router)
    handler = next(h.callback for h in router.callback_query.handlers if h.callback.__name__ == "contest_phone")
    callback = SimpleNamespace(answer=AsyncMock())
    state = AsyncMock()
    state.get_data.return_value = {"phone_back": "contest"}
    asyncio.run(handler(callback, state))
    callback.answer.assert_awaited_once_with("Конкурсы сейчас недоступны.")
    state.set_state.assert_not_awaited()
    message = SimpleNamespace(from_user=SimpleNamespace(id=89002), answer=AsyncMock())
    asyncio.run(phone_ui._save_contact(message, state))
    state.clear.assert_awaited_once()
    assert temp_db.get_user_phone(89002) == ""
    state.get_data.return_value = {"phone_back": "show_profile"}
    asyncio.run(phone_ui._save_phone_message(message, state, "89001112233"))
    assert temp_db.get_user_phone(89002) == "+79001112233"


@pytest.mark.parametrize("running", [True, False])
def test_mini_app_purchase_awards_ticket_after_key_is_saved(temp_db, monkeypatch, running):
    from test_fulfillment_unreachable_chat import (
        _buy_with_balance,
        _fake_bot_class,
        _stub_panel,
    )

    now = int(time.time())
    contests.save(
        None,
        {
            **contests.DEFAULTS,
            "starts_at": now - 60,
            "ends_at": now + 60,
            "draw_at": now + 60,
        },
        True,
    )
    contests.set_module_enabled(running)
    _fake_bot_class(monkeypatch, send_raises=False)
    _stub_panel(monkeypatch, email_marker="raffle")
    response = _buy_with_balance(
        monkeypatch, user_id=4343, host_name="RaffleHost", username="raffler"
    )
    assert response.json().get("paid") is True
    assert len(temp_db.get_user_keys(4343)) == 1
    assert contests.admin_state()[2][0] == int(running)
    assert contests.public_state(4343)[4] == ([1] if running else [])


class ContestTest(unittest.TestCase):
    def award(self, payment_id, buyer_id, action, amount, *, now):
        return contests.award(
            payment_id, buyer_id, action, amount, subscription_days=30, now=now
        )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "raffle.db"
        mock = patch.object(contests.database, "DB_FILE", path)
        mock.start()
        self.addCleanup(mock.stop)
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript("""
                CREATE TABLE bot_settings(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE users(telegram_id INTEGER PRIMARY KEY,referred_by INTEGER);
                INSERT INTO users VALUES (1,NULL),(2,1),(3,4),(4,NULL),(5,5),(6,1);
            """)
        self.data = {
            **contests.DEFAULTS,
            "starts_at": 1000,
            "ends_at": 2000,
            "draw_at": 2100,
            "winner_count": 5,
        }
        self.id = contests.save(None, self.data, True, now=900)

    def test_global_pause_is_independent_of_visibility_and_individual_schedule(self):
        self.assertTrue(contests.module_enabled())  # legacy DB without setting
        contests.set_ui_hidden(True)
        self.assertEqual(self.award("before", 2, "new", 189, now=1100), 3)
        contests.set_module_enabled(False)
        contests.set_ui_hidden(False)
        self.assertTrue(contests.ui_hidden())
        self.assertFalse(contests.buttons_hidden())
        for action in ("new", "extend", "gift"):
            self.assertEqual(self.award(action, 2, action, 189, now=1200), 0)
        self.assertEqual(contests.public_state(2), (None, 0, 0, 1, [], []))
        self.assertIsNone(contests.draw_due(now=2200))
        with contests._db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM raffle_events").fetchone()[0], 1)
        _, original, counts, winners = contests.admin_state(self.id)
        self.assertTrue(original["enabled"])
        self.assertEqual(tuple(counts), (3, 2))
        self.assertFalse(winners)
        with self.assertRaises(ValueError):
            contests.save(None, self.data, True, now=1300)
        draft = contests.save(None, self.data, False, now=1300)
        with self.assertRaises(ValueError):
            contests.save(draft, self.data, True, now=1300)
        with self.assertRaises(ValueError):
            contests.set_ticket_statuses(self.id, [], "won", all_tickets=True)
        with self.assertRaises(ValueError):
            contests.delete_tickets(self.id, [], all_tickets=True)
        contests.save(self.id, {**self.data, "draw_at": 2500}, True, now=2200)
        with patch.object(contests.time, "time", return_value=2200):
            contests.set_module_enabled(True)
        self.assertFalse(contests.ui_hidden())
        self.assertEqual(contests.public_state(2)[1], 1)
        self.assertIsNone(contests.draw_due(now=2200))
        self.assertEqual(contests.draw_due(now=2500), self.id)

    def test_pause_between_read_and_write_prevents_award_and_draw(self):
        original_db = contests._db

        def pause_before_lock(write=False):
            if write:
                with original_db(write=True) as conn:
                    conn.execute("INSERT OR REPLACE INTO bot_settings VALUES ('contests_enabled', 'false')")
            return original_db(write=write)

        with patch.object(contests, "_db", pause_before_lock):
            self.assertEqual(self.award("late", 2, "new", 10, now=1100), 0)
        with patch.object(contests.time, "time", return_value=1200):
            contests.set_module_enabled(True)
        with patch.object(contests, "_db", pause_before_lock):
            self.assertIsNone(contests.draw_due(now=2200))
        self.assertIsNone(contests.admin_state()[1]["drawn_at"])

    def test_paid_events_and_referral_attribution(self):
        self.assertEqual(self.award("old", 2, "new", 189, now=999), 0)
        self.assertEqual(self.award("purchase", 2, "new", 189, now=1000), 3)
        self.assertEqual(self.award("purchase", 2, "new", 189, now=1100), 0)
        self.assertEqual(self.award("renewal", 3, "extend", 189, now=1300), 3)
        self.assertEqual(contests.award("gift", 2, "gift", 189, now=1300), 2)
        self.assertEqual(self.award("self", 5, "new", 189, now=1400), 1)
        for key, action, amount, ts in (
            ("late", "new", 189, 2000),
            ("free", "extend", 0, 1300),
            ("deposit", "top_up", 189, 1300),
            ("nan", "new", float("nan"), 1300),
        ):
            self.assertEqual(self.award(key, 2, action, amount, now=ts), 0)
        self.assertEqual(
            [contests.public_state(x)[1] for x in range(1, 7)], [2, 3, 1, 2, 1, 0]
        )
        self.assertEqual(tuple(contests.admin_state(self.id)[2]), (9, 5))

    def test_concurrent_award_and_draw(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(
                pool.map(
                    lambda _: self.award("one", 2, "new", 189, now=1100), range(12)
                )
            )
        self.assertEqual(sum(results), 3)
        self.assertEqual(contests.award("gift", 2, "gift", 189, now=1200), 2)
        self.assertIsNone(contests.draw_due(now=2099))
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: contests.draw_due(now=2100), range(10)))
        self.assertEqual(results.count(self.id), 1)
        winners = contests.admin_state(self.id)[3]
        self.assertEqual({row["user_id"] for row in winners}, {1, 2})
        self.assertEqual(len(winners), 2)
        for row in winners:
            self.assertIn(row["ticket"], contests.public_state(row["user_id"])[4])
        with self.assertRaises(ValueError):
            contests.save(self.id, self.data, True, now=2101)

    def test_pause_resume_and_next_contest(self):
        self.assertEqual(self.award("a", 3, "new", 1, now=1100), 3)
        contests.save(self.id, self.data, False, now=1200)
        self.assertEqual(contests.public_state(3)[1], 1)
        self.assertEqual(self.award("paused", 3, "new", 1, now=1300), 0)
        self.assertIsNone(contests.draw_due(now=2200))
        contests.save(self.id, self.data, True, now=2201)
        self.assertEqual(contests.draw_due(now=2201), self.id)
        next_data = {**self.data, "starts_at": 2300, "ends_at": 2400, "draw_at": 2400}
        contests.save(None, next_data, False, now=2202)
        self.assertEqual(contests.public_state(3)[0]["id"], self.id)
        contests.save(None, next_data, True, now=2202)
        self.assertEqual(self.award("a", 3, "new", 1, now=2360), 0)
        self.assertEqual(self.award("new-payment", 3, "new", 1, now=2360), 3)
        self.assertEqual(contests.public_state(3)[4], [1])
        self.assertEqual(contests.public_state(4)[4], [2, 3])

    def test_notice_to_admin_with_placed_ticket_numbers(self):
        self.award("new", 3, "new", 189, now=1100)
        for owner in (8, 9, 10):
            contests.award(f"gift-{owner}", owner, "gift", 189, now=1100)
        contests.draw_due(now=2100)
        bot = SimpleNamespace(send_message=AsyncMock())
        controller = SimpleNamespace(
            get_status=lambda: {"is_running": True}, get_bot_instance=lambda: bot
        )
        with patch.object(contests.database, "get_setting", return_value="123456"):
            contests.set_module_enabled(False)
            asyncio.run(contests.send_draw_notice(controller))
            bot.send_message.assert_not_awaited()
            contests.set_module_enabled(True)
            asyncio.run(contests.send_draw_notice(controller))
            asyncio.run(contests.send_draw_notice(controller))
        bot.send_message.assert_awaited_once()
        recipient, message = bot.send_message.await_args.args
        self.assertEqual(recipient, 123456)
        winners = contests.admin_state()[3]
        self.assertEqual([row["place"] for row in winners], [1, 2, 3, 4, 5])
        for winner in winners:
            self.assertIn(
                f"{winner['place']}. Билет <code>#{winner['ticket']}</code>", message
            )

    def test_failed_notice_retried_without_drawing_again(self):
        contests.award("gift", 8, "gift", 189, now=1100)
        contests.draw_due(now=2100)
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=[RuntimeError("test offline"), None])
        )
        controller = SimpleNamespace(
            get_status=lambda: {"is_running": True}, get_bot_instance=lambda: bot
        )
        before = [tuple(row) for row in contests.admin_state()[3]]
        with patch.object(contests.database, "get_setting", return_value="123456"):
            with patch.object(
                contests.time, "time", return_value=2101
            ), self.assertLogs(contests.logger, level="ERROR"):
                asyncio.run(contests.send_draw_notice(controller))
                asyncio.run(contests.send_draw_notice(controller))
            with patch.object(contests.time, "time", return_value=2281):
                asyncio.run(contests.send_draw_notice(controller))
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertEqual(before, [tuple(row) for row in contests.admin_state()[3]])

    def test_validation_and_ticket_pagination(self):
        with self.assertRaises(ValueError):
            contests.save(None, self.data, True, now=1100)
        contests.save(self.id, {**self.data, "gift_tickets": 20}, True, now=1100)
        contests.award("gift-a", 3, "gift", 1, now=1101)
        contests.award("gift-b", 3, "gift", 1, now=1102)
        state = contests.public_state(3, 999)
        self.assertEqual(state[1:4], (40, 1, 2))
        self.assertEqual(len(state[4]), 20)
        self.assertFalse(contests.public_state(4, 1)[4])
        with self.assertRaises(ValueError):
            contests.save(self.id, {**self.data, "starts_at": 1100}, True, now=1103)

    def test_only_exact_month_but_each_distinct_payment_counts(self):
        for days in (None, 7, 14, 29, 31, 60, 90, 365):
            self.assertEqual(
                contests.award(
                    f"short-long-{days}",
                    4,
                    "new",
                    100,
                    subscription_days=days,
                    now=1100,
                ),
                0,
            )
        # A referred friend's non-monthly payment does not give the buyer a ticket,
        # but the separately configured invitation reward still applies.
        self.assertEqual(
            contests.award(
                "ref-short", 3, "extend", 100, subscription_days=14, now=1100
            ),
            2,
        )
        self.assertEqual(contests.public_state(3)[1], 0)
        for i in range(12):
            self.assertEqual(
                self.award(
                    f"payment-{i}", 6, "new" if i == 0 else "extend", 100, now=1100
                ),
                3,
            )
            self.assertEqual(self.award(f"payment-{i}", 6, "extend", 100, now=1100), 0)
        self.assertEqual(contests.public_state(6)[1], 12)


def test_admin_manages_ticket_status_and_bulk_actions(temp_db):
    from conftest import insert_user
    from shop_bot.webhook_server.app import create_webhook_app

    insert_user(temp_db.DB_FILE, telegram_id=88001, username="ticket-owner")
    insert_user(temp_db.DB_FILE, telegram_id=88002, username="ticket-other")
    temp_db.set_user_phone(88001, "89001112233")
    now = int(time.time())
    contest_id = contests.save(
        None,
        {
            **contests.DEFAULTS,
            "title": "Билеты",
            "starts_at": now - 60,
            "ends_at": now + 3600,
            "draw_at": now + 7200,
            "winner_count": 1,
        },
        True,
    )
    assert contests.award("pay-a", 88001, "new", 100, subscription_days=30, now=now) == 1
    assert contests.award("pay-b", 88002, "new", 100, subscription_days=30, now=now) == 1
    table = contests.list_tickets(contest_id)
    assert table["total"] == 2
    assert table["tickets"][0]["phone"] == "+79001112233"
    first_id = table["tickets"][0]["id"]
    second_id = table["tickets"][1]["id"]

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get(f"/contests?id={contest_id}")
        assert page.status_code == 200
        assert "Все конкурсы".encode() in page.data
        assert "Выбрано билетов на этой странице".encode() in page.data
        assert "Статус ВСЕМ".encode() in page.data
        assert b'id="tickets-select-all"' in page.data
        assert b'name="tickets_status"' in page.data
        assert "Выгрузить в Excel".encode() in page.data
        assert "+79001112233".encode() in page.data
        assert client.get("/contests/tickets.xlsx").status_code == 404
        export = client.get(f"/contests/tickets.xlsx?id={contest_id}")
        assert export.status_code == 200
        assert export.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        assert "contest-" in export.headers.get("Content-Disposition", "")
        import zipfile
        from io import BytesIO
        with zipfile.ZipFile(BytesIO(export.data)) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()
        assert "Билет" in sheet
        assert "+79001112233" in sheet
        assert "Участвует" in sheet
        assert "ticket-owner" in sheet
        filtered_export = client.get(
            f"/contests/tickets.xlsx?id={contest_id}&tickets_status=won"
        )
        with zipfile.ZipFile(BytesIO(filtered_export.data)) as archive:
            filtered_sheet = archive.read("xl/worksheets/sheet1.xml").decode()
        assert "+79001112233" not in filtered_sheet
        filtered = contests.list_tickets(contest_id, status="not_participating")
        assert filtered["total"] == 0
        assert contests.list_tickets(contest_id, status="participating")["total"] == 2
        token = (
            re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
            .group(1)
            .decode()
        )
        assert client.post("/contests/tickets").status_code == 400
        changed = client.post(
            "/contests/tickets",
            data={
                "csrf_token": token,
                "contest_id": contest_id,
                "action": "status",
                "scope": "selected",
                "status": "not_participating",
                "ticket_ids": str(first_id),
            },
        )
        assert changed.status_code == 303
        assert contests.user_ticket_statuses(88001, contest_id)["1"] == "Не участвует"

        bulk = client.post(
            "/contests/tickets",
            data={
                "csrf_token": token,
                "contest_id": contest_id,
                "action": "status",
                "scope": "selected",
                "status": "participating",
                "ticket_ids": [str(first_id), str(second_id)],
            },
        )
        assert bulk.status_code == 303
        assert contests.list_tickets(contest_id)["tickets"][0]["status"] == "participating"

        deleted = client.post(
            "/contests/tickets",
            data={
                "csrf_token": token,
                "contest_id": contest_id,
                "action": "delete",
                "scope": "selected",
                "ticket_ids": str(second_id),
            },
        )
        assert deleted.status_code == 303
        assert contests.list_tickets(contest_id)["total"] == 1

    contests.set_ticket_statuses(contest_id, [first_id], "not_participating")
    assert contests.award("pay-c", 88002, "new", 100, subscription_days=30, now=now) == 1
    assert contests.draw_due(now=now + 8000) == contest_id
    winners = contests.admin_state(contest_id)[3]
    assert len(winners) == 1
    assert winners[0]["user_id"] == 88002


def test_bot_asks_for_phone_before_contest(temp_db):
    from conftest import insert_user
    from shop_bot.bot.contest_ui import contest_screen_for

    insert_user(temp_db.DB_FILE, telegram_id=88003, username="no-phone")
    now = int(time.time())
    contests.save(
        None,
        {
            **contests.DEFAULTS,
            "starts_at": now - 60,
            "ends_at": now + 3600,
            "draw_at": now + 7200,
        },
        True,
    )
    text, keyboard = asyncio.run(contest_screen_for(88003))
    assert "Укажите телефон" in text
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "contest:phone" in callbacks
    temp_db.set_user_phone(88003, "+7 900 111-22-33")
    text, _keyboard = asyncio.run(contest_screen_for(88003))
    assert "Укажите телефон" not in text
    assert temp_db.get_user_phone(88003) == "+79001112233"
    temp_db.clear_user_phone(88003)
    assert temp_db.get_user_phone(88003) == ""
    text, keyboard = asyncio.run(contest_screen_for(88003))
    assert "Укажите телефон" in text
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "contest:phone" in callbacks
    from aiogram.types import ReplyKeyboardMarkup
    from shop_bot.bot.phone_ui import phone_request_keyboard

    request_keyboard = phone_request_keyboard()
    assert isinstance(request_keyboard, ReplyKeyboardMarkup)
    assert request_keyboard.keyboard[0][0].request_contact is True
    assert request_keyboard.keyboard[0][0].text == "Отправить мой телефон"
    assert request_keyboard.keyboard[1][0].text == "🏠 Главное меню"
    assert request_keyboard.one_time_keyboard is False
    assert request_keyboard.is_persistent is True

    from shop_bot.bot.phone_ui import prompt_phone_request

    message = Mock()
    message.answer = AsyncMock()
    shown = asyncio.run(prompt_phone_request(message, 88003))
    assert shown is True
    markup = message.answer.await_args.kwargs["reply_markup"]
    assert isinstance(markup, ReplyKeyboardMarkup)
    assert markup.keyboard[0][0].request_contact is True
    assert markup.keyboard[1][0].text == "🏠 Главное меню"
    temp_db.set_user_phone(88003, "+79001112233")
    message.answer.reset_mock()
    assert asyncio.run(prompt_phone_request(message, 88003)) is False
    message.answer.assert_not_awaited()

    temp_db.clear_user_phone(88003)
    temp_db.update_setting("phone_request_enabled", "false")
    text, keyboard = asyncio.run(contest_screen_for(88003))
    assert "Укажите телефон" not in text
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "contest:phone" not in callbacks
    message.answer.reset_mock()
    assert asyncio.run(prompt_phone_request(message, 88003)) is False
    message.answer.assert_not_awaited()

    from shop_bot.bot.phone_ui import (
        dismiss_phone_keyboard,
        mark_phone_keyboard,
        phone_keyboard_was_shown,
    )
    from shop_bot.bot import keyboards

    mark_phone_keyboard(88003)
    message.answer.reset_mock()
    assert asyncio.run(dismiss_phone_keyboard(message, 88003)) is True
    dismissed = message.answer.await_args
    assert dismissed.args[0] == "Кнопка «🏠 Главное меню» снова внизу чата."
    assert "Запрос телефона сейчас выключен." not in dismissed.args
    assert dismissed.kwargs["reply_markup"] is keyboards.main_reply_keyboard
    assert phone_keyboard_was_shown(88003) is False
    message.answer.reset_mock()
    assert asyncio.run(dismiss_phone_keyboard(message, 88003)) is False
    message.answer.assert_not_awaited()

    from shop_bot.bot.phone_ui import clear_phone_keyboard_mark

    clear_phone_keyboard_mark(88003)
    message.answer.reset_mock()
    assert asyncio.run(dismiss_phone_keyboard(message, 88004)) is True
    assert message.answer.await_args.args[0] == "Кнопка «🏠 Главное меню» снова внизу чата."

    temp_db.update_setting("phone_request_enabled", "true")
    mark_phone_keyboard(88003)
    message.answer.reset_mock()
    assert asyncio.run(dismiss_phone_keyboard(message, 88003)) is False
    message.answer.assert_not_awaited()
    assert phone_keyboard_was_shown(88003) is True
    from shop_bot.bot.phone_ui import clear_phone_keyboard_mark

    clear_phone_keyboard_mark(88003)


def test_admin_ticket_pagination_is_visible(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    now = int(time.time())
    contest_id = contests.save(
        None,
        {
            **contests.DEFAULTS,
            "title": "Страницы",
            "starts_at": now - 60,
            "ends_at": now + 3600,
            "draw_at": now + 7200,
            "winner_count": 1,
        },
        True,
    )
    for index in range(11):
        user_id = 88100 + index
        temp_db.register_user_if_not_exists(user_id, f"pager{index}", None)
        assert contests.award(
            f"pager-{index}", user_id, "new", 100, subscription_days=30, now=now
        ) == 1
    first = contests.list_tickets(contest_id, page=1)
    second = contests.list_tickets(contest_id, page=2)
    assert first["pages"] == 2
    assert len(first["tickets"]) == 10
    assert len(second["tickets"]) == 1

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get(f"/contests?id={contest_id}&tab=tickets")
        assert page.status_code == 200
        assert "Билеты 1 / 2".encode() in page.data
        assert "tickets_page=2".encode() in page.data
        next_page = client.get(f"/contests?id={contest_id}&tab=tickets&tickets_page=2")
        assert next_page.status_code == 200
        assert "Билеты 2 / 2".encode() in next_page.data


def test_winner_notice_reaches_bot_and_email(temp_db, monkeypatch):
    now = int(time.time())
    contest_id = contests.save(
        None,
        {
            **contests.DEFAULTS,
            "title": "Финал",
            "starts_at": now - 120,
            "ends_at": now + 60,
            "draw_at": now + 120,
            "winner_count": 1,
        },
        True,
    )
    temp_db.register_user_if_not_exists(88201, "lucky", None)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute(
            "UPDATE users SET auth_email=? WHERE telegram_id=?",
            ("lucky@example.test", 88201),
        )
    assert contests.award("win-pay", 88201, "new", 100, subscription_days=30, now=now) == 1
    assert contests.draw_due(now=now + 120) == contest_id

    sent = []

    def fake_email(to_email, subject, body):
        sent.append((to_email, subject, body))
        return True

    monkeypatch.setattr(
        "shop_bot.modules.email_sender.send_plain_email", fake_email
    )
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=lambda *a, **kw: contests.set_module_enabled(False)))
    controller = SimpleNamespace(
        get_status=lambda: {"is_running": True}, get_bot_instance=lambda: bot
    )
    contests.set_module_enabled(False)
    asyncio.run(contests.send_winner_notices(controller))
    bot.send_message.assert_not_awaited()
    assert not sent
    contests.set_module_enabled(True)
    asyncio.run(contests.send_winner_notices(controller))
    bot.send_message.assert_awaited_once()
    assert not sent  # switched off while the Telegram delivery was in flight
    contests.set_module_enabled(True)
    asyncio.run(contests.send_winner_notices(controller))
    asyncio.run(contests.send_winner_notices(controller))
    bot.send_message.assert_awaited_once()
    recipient, message = bot.send_message.await_args.args
    assert recipient == 88201
    assert "Ваш билет выиграл" in message
    assert sent == [
        (
            "lucky@example.test",
            "Выигрыш в конкурсе «Финал»",
            sent[0][2],
        )
    ]
    assert "Финал" in sent[0][2]


def test_telegram_phone_link_only_for_real_telegram_user(temp_db):
    assert temp_db.telegram_phone_link(88202, "+79001112233") == "https://t.me/+79001112233"
    assert temp_db.telegram_phone_link(999000000001, "+79001112233") == ""
    assert temp_db.telegram_phone_link(88202, "") == ""


def test_admin_can_message_user_by_bot_and_email(temp_db, monkeypatch):
    from shop_bot.webhook_server.app import create_webhook_app

    temp_db.register_user_if_not_exists(88203, "writer", None)
    temp_db.set_user_phone(88203, "+79005556677")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute(
            "UPDATE users SET auth_email=? WHERE telegram_id=?",
            ("writer@example.test", 88203),
        )

    sent_bot = []
    sent_email = []

    def fake_bot(user_id, text):
        sent_bot.append((user_id, text))
        return True

    def fake_email(to_email, subject, body):
        sent_email.append((to_email, subject, body))
        return True

    monkeypatch.setattr("shop_bot.webhook_server.app._send_bot_message_now", fake_bot)
    monkeypatch.setattr("shop_bot.modules.email_sender.send_plain_email", fake_email)

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        details = client.get("/users/88203/details.json")
        assert details.status_code == 200
        payload = details.get_json()["user"]
        assert payload["phone"] == "+79005556677"
        assert payload["telegram_phone_url"] == "https://t.me/+79005556677"
        assert payload["auth_email"] == "writer@example.test"

        page = client.get("/users")
        token = re.search(
            rb'name="csrf-token" content="([^"]+)"', page.data
        ) or re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
        assert token
        response = client.post(
            "/users/88203/message",
            data={"csrf_token": token.group(1).decode(), "text": "Привет <друг>"},
            headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
        )
        assert response.status_code == 200
        assert response.get_json()["ok"] is True
    assert sent_bot[0][0] == 88203
    assert "Привет &lt;друг&gt;" in sent_bot[0][1]
    assert sent_email == [("writer@example.test", "Сообщение от администратора", "Привет <друг>")]


def test_save_keeps_start_seconds_when_form_posts_the_same_minute(temp_db):
    now = int(time.time())
    starts_at = now - 50
    contest_id = contests.save(
        None,
        {
            **contests.DEFAULTS,
            "starts_at": starts_at,
            "ends_at": now + 3600,
            "draw_at": now + 7200,
            "invite_tickets": 0,
        },
        True,
    )
    assert contests.award("minute-pay", 901, "new", 100, subscription_days=30, now=now) == 1
    contests.save(
        contest_id,
        {
            **contests.DEFAULTS,
            "starts_at": starts_at - (starts_at % 60),
            "ends_at": (now + 3600) - ((now + 3600) % 60),
            "draw_at": (now + 7200) - ((now + 7200) % 60),
            "invite_tickets": 0,
        },
        True,
        ticket_rules=[{"scope": "all", "tickets": 1}],
    )
    saved = contests.admin_state(contest_id)[1]
    assert saved["starts_at"] == starts_at
    assert saved["ticket_rules_set"] == 1


def test_ticket_rules_inherit_host_and_plan(temp_db):
    from shop_bot.data_manager import database

    database.create_host("Alpha", "https://panel.test", "user", "pass", 1)
    database.create_host("Beta", "https://panel.test", "user", "pass", 1)
    database.create_plan("Alpha", "Alpha месяц", 1, 100.0)
    database.create_plan("Alpha", "Alpha год", 12, 900.0)
    database.create_plan("Beta", "Beta месяц", 1, 200.0)
    alpha_month = database.get_plans_for_host("Alpha")[0]["plan_id"]
    alpha_year = database.get_plans_for_host("Alpha")[1]["plan_id"]
    beta_month = database.get_plans_for_host("Beta")[0]["plan_id"]
    now = int(time.time())
    contest_id = contests.save(
        None,
        {
            **contests.DEFAULTS,
            "title": "Правила",
            "starts_at": now - 60,
            "ends_at": now + 3600,
            "draw_at": now + 7200,
            "invite_tickets": 0,
        },
        True,
        ticket_rules=[
            {"scope": "all", "tickets": 1},
            {"scope": "host", "host_name": "Alpha", "tickets": 2},
            {"scope": "plan", "plan_id": alpha_year, "host_name": "Alpha", "tickets": 4},
            {"scope": "host", "host_name": "Beta", "tickets": 0},
        ],
    )
    assert contest_id
    assert contests.award(
        "any-beta",
        1,
        "new",
        100,
        subscription_days=7,
        host_name="Beta",
        plan_id=beta_month,
        now=now,
    ) == 0
    assert contests.award(
        "alpha-month",
        2,
        "new",
        100,
        subscription_days=7,
        host_name="Alpha",
        plan_id=alpha_month,
        now=now,
    ) == 2
    assert contests.award(
        "alpha-year",
        3,
        "extend",
        100,
        subscription_days=365,
        host_name="Alpha",
        plan_id=alpha_year,
        now=now,
    ) == 4
    assert contests.award(
        "other-host",
        4,
        "new",
        100,
        subscription_days=14,
        host_name="Gamma",
        plan_id=None,
        now=now,
    ) == 1
    labels = [label for label, _count in contests.purchase_rule_lines(
        contests.admin_state(contest_id)[1]
    )]
    assert any("любого тарифа" in label for label in labels)
    assert any("Alpha" in label for label in labels)


def test_admin_contest_form_saves_host_rules(temp_db):
    from unittest.mock import Mock
    import re
    from shop_bot.webhook_server.app import create_webhook_app

    temp_db.create_host("Alpha", "https://panel.test", "user", "pass", 1)
    temp_db.create_plan("Alpha", "Alpha месяц", 1, 100.0)
    plan_id = temp_db.get_plans_for_host("Alpha")[0]["plan_id"]
    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get("/contests?new=1")
        assert page.status_code == 200
        assert "Все хосты и тарифы".encode() in page.data
        assert "Оплата на 30 дней".encode() not in page.data
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        response = client.post(
            "/contests",
            data={
                **{key: str(value) for key, value in contests.DEFAULTS.items()},
                "title": "Хосты",
                "starts_at": "2036-01-01T10:00",
                "ends_at": "2036-01-02T10:00",
                "csrf_token": token,
                "ticket_rules_present": "1",
                "rule_all_tickets": "1",
                "rule_host_name": "Alpha",
                "rule_host_tickets": "3",
                "rule_plan_id": str(plan_id),
                "rule_plan_tickets": "",
            },
        )
        assert response.status_code == 303
    _items, contest, _counts, _winners = contests.admin_state()
    assert contest["ticket_rules_set"] == 1
    form = contests.ticket_rule_form(contest)
    assert form["rule_all"] is False
    assert form["hosts"][0]["tickets"] == 3


def test_admin_can_toggle_phone_request(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get("/settings")
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert 'id="phone_request_enabled"' in html
        assert "Запрашивать номер телефона" in html
        assert 'id="phone_request_enabled"' in html and "checked" in html.split('id="phone_request_enabled"', 1)[1][:180]

        saved = client.post(
            "/settings",
            data={"phone_request_enabled": "off", "next_hash": "#webapp"},
            follow_redirects=False,
        )
        assert saved.status_code in {302, 303}
        assert temp_db.get_setting("phone_request_enabled") == "false"
        assert temp_db.phone_request_enabled() is False

        page = client.get("/settings")
        html = page.get_data(as_text=True)
        switch = html.split('id="phone_request_enabled"', 1)[1][:180]
        assert "checked" not in switch


if __name__ == "__main__":
    unittest.main()
