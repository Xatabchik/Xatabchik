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

from shop_bot import contests


def test_admin_creates_a_draft_with_csrf(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert client.get("/contests").status_code == 302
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


def test_mini_app_purchase_awards_ticket_after_key_is_saved(temp_db, monkeypatch):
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
    _fake_bot_class(monkeypatch, send_raises=False)
    _stub_panel(monkeypatch, email_marker="raffle")
    response = _buy_with_balance(
        monkeypatch, user_id=4343, host_name="RaffleHost", username="raffler"
    )
    assert response.json().get("paid") is True
    assert len(temp_db.get_user_keys(4343)) == 1
    assert contests.public_state(4343)[4] == [1]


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


if __name__ == "__main__":
    unittest.main()
