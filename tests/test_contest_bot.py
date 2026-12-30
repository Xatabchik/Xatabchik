"""Exercise Telegram dispatch and the real participant queries against a temporary DB."""

import asyncio
import time
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Contact, Message, Update, User

from conftest import FAKE_BOT_TOKEN, insert_user
from shop_bot import contests
from shop_bot.bot import contest_ui, phone_ui

OWNER, OTHER = 72101, 72102


@pytest.fixture
def send(temp_db, monkeypatch):
    for uid in (OWNER, OTHER):
        insert_user(temp_db.DB_FILE, uid)
    monkeypatch.setattr(phone_ui, "_phone_keyboard_users", set())
    monkeypatch.setattr(phone_ui, "_main_keyboard_users", set())
    session = AsyncMock(return_value=True)
    bot = Bot(token=FAKE_BOT_TOKEN, session=session)
    dispatcher = Dispatcher()
    phone_ui.register_phone(dispatcher)
    contest_ui.register_contest(dispatcher)

    def dispatch(data=None, *, uid=OWNER, text=None, contact=None, private=True):
        session.reset_mock()
        user = User(id=uid, is_bot=False, first_name="Участник")
        message = Message(
            message_id=1,
            date=int(time.time()),
            chat=Chat(id=uid, type="private" if private else "group"),
            from_user=user,
            text=text,
            contact=contact,
        )
        if data:
            callback = CallbackQuery(
                id="cb", from_user=user, chat_instance="test", message=message, data=data
            )
            update = Update(update_id=1, callback_query=callback)
        else:
            update = Update(update_id=1, message=message)
        asyncio.run(dispatcher.feed_update(bot, update))
        calls = [call.args[1] for call in session.await_args_list]
        if data and private:
            assert sum(isinstance(call, AnswerCallbackQuery) for call in calls) == 1
        return [call for call in calls if isinstance(call, (EditMessageText, SendMessage))]

    return dispatch


def _buttons(screen):
    buttons = [button for row in screen.reply_markup.inline_keyboard for button in row]
    assert all(len(button.callback_data.encode()) <= 64 for button in buttons)
    return {button.text: button.callback_data for button in buttons}


def _contest(title, *, ended=False):
    now = int(time.time())
    return contests.save(
        None,
        {
            **contests.DEFAULTS,
            "title": title,
            "description": "Тариф <A> & B",
            "prize_places": ["Часы & очки", "Колонка", "Книга"],
            "starts_at": now - 300,
            "ends_at": now - 60 if ended else now + 600,
            "draw_at": now - 30 if ended else now + 720,
        },
        True,
        now=now - 300,
    )


def _pay(uid, index):
    contests.award(
        f"paid-{index}", uid, "new", 100, subscription_days=30, now=int(time.time()) - 120
    )


def _results():
    cid = _contest("Финал", ended=True)
    for place, uid in enumerate((OWNER, OWNER, OTHER), 1):
        _pay(uid, place)
    for place in range(1, 4):
        contests.record_winner(cid, place, place)
    contests.publish_results(cid)
    contests.issue_prize(cid, 2, 2)
    return cid


def test_empty_contest_and_invalid_callbacks(send):
    (screen,) = send(text="/contest")
    assert "Сейчас конкурсов нет" in screen.text
    assert list(_buttons(screen).values()) == ["back_to_main_menu"]
    for route in (
        "contest:ticket:9999999999999999999:0",
        "contest:tickets:-1",
        "contest:phone:abc",
    ):
        assert not send(route)


def test_long_prize_list_and_empty_waiting_contest(send):
    cid = _contest("Ожидание", ended=True)
    places = [f"Приз {i} " + "Я" * 110 for i in range(1, 51)]
    contests.save(cid, {"prize_places": places}, True)
    (detail,) = send("contest")
    assert "Ждём итогов эфира" in detail.text
    assert "Итоги розыгрыша" not in _buttons(detail)
    assert "Приз 1 " in detail.text and len(detail.text) < 4096
    (last,) = send(f"contest:detail:{cid}:999")
    assert "Приз 50 " in last.text and len(last.text) < 4096
    (empty,) = send(_buttons(detail)["Мои билеты"])
    assert "Билетов пока нет" in empty.text and "Тариф &lt;A&gt;" in empty.text


def test_private_navigation_multiple_contests_and_legacy_callbacks(send):
    _contest("Первый & призы")
    _contest("Второй")
    for index in range(11):
        _pay(OWNER, index)
    _pay(OTHER, 12)
    (first,) = send(text="/contest")
    assert "Ваши билеты: <b>11</b>" in first.text and "МСК" in first.text
    assert "телефон" not in first.text.lower()
    assert "Тариф &lt;A&gt; &amp; B" in first.text
    (catalog,) = send(_buttons(first)["Все конкурсы"])
    assert isinstance(catalog, EditMessageText)
    assert "Первый &amp; призы" in catalog.text and "Второй" in catalog.text
    (selected,) = send(_buttons(catalog)["Первый & призы"])
    (help_screen,) = send(_buttons(selected)["Как получать билеты?"])
    assert contest_ui.WIN_RULE in help_screen.text
    (tickets,) = send(_buttons(help_screen)["Мои билеты"])
    assert "Первый &amp; призы" in tickets.text
    assert tickets.reply_markup.inline_keyboard[0][1].text.startswith("#")
    (page,) = send(_buttons(tickets)["›"])
    assert "2 / 2" in _buttons(page)
    key = next(label for label in _buttons(page) if label.startswith("#"))
    (ticket,) = send(_buttons(page)[key])
    assert "Первый &amp; призы" in ticket.text and "Второй" in ticket.text
    assert "Получить приз" not in _buttons(ticket)
    (same_page,) = send(_buttons(ticket)["Назад"])
    assert same_page.text == page.text
    (all_tickets,) = send(_buttons(page)["Все мои билеты"])
    assert "Всего билетов: <b>11</b>" in all_tickets.text
    assert "#12" not in tickets.text + page.text + all_tickets.text
    assert "2 / 2" in _buttons(send("contest:tickets:999")[0])
    assert contest_ui.WIN_RULE in send("contest:help")[0].text
    assert "после эфира" in send("contest:results:0")[0].text
    assert not send("contest:noop")
    assert not send("contest", private=False)
    assert not send(text="/contest", private=False)


def test_published_results_and_ticket_buttons_are_owner_only(send, temp_db):
    _results()
    _contest("Текущий")
    (catalog,) = send(_buttons(send("contest")[0])["Все конкурсы"])
    (archive,) = send(_buttons(catalog)["Завершённые"])
    (final,) = send(_buttons(archive)["Финал"])
    (results,) = send(_buttons(final)["Итоги розыгрыша"])
    (wins,) = send(_buttons(final)["Мои выигрыши"])
    for screen in (wins, results):
        assert "Часы &amp; очки" in screen.text and "Колонка" in screen.text
        assert "Ожидает выдачи" in screen.text and "Приз выдан" in screen.text
        assert "#3" not in screen.text and "Книга" not in screen.text
        assert "#3" not in _buttons(screen)
    assert "Получить приз" not in _buttons(send(_buttons(wins)["#2"])[0])
    assert "Получить приз" in _buttons(send(_buttons(wins)["#1"])[0])
    (foreign,) = send(_buttons(wins)["#1"], uid=OTHER)
    assert "Часы" not in foreign.text and "Получить приз" not in _buttons(foreign)
    assert contests.can_claim(OWNER, 1)
    assert not contests.can_claim(OWNER, 2)
    assert not contests.can_claim(OWNER, 3)
    temp_db.update_setting("phone_request_enabled", "false")
    assert "Получить приз" not in _buttons(send(_buttons(wins)["#1"])[0])
    assert "телефон" not in send("contest:phone:1")[0].text.lower()


def test_recorded_but_unpublished_win_does_not_request_contact(send):
    cid = _contest("Эфир", ended=True)
    _pay(OWNER, 1)
    contests.record_winner(cid, 1, 1)
    (ticket,) = send("contest:ticket:1:0")
    assert "Получить приз" not in _buttons(ticket)
    assert "Выиграл" not in ticket.text and "Часы" not in ticket.text
    assert "Часы" not in send("contest:results:0")[0].text
    assert "телефон" not in send("contest:phone:1")[0].text.lower()
    assert not phone_ui.phone_keyboard_was_shown(OWNER)


def test_claim_rechecks_pending_ticket_and_does_not_echo_contact(send, temp_db):
    cid = _results()
    for stale in ("contest:phone", "contest:phone:2", "contest:phone:3"):
        (response,) = send(stale)
        assert "телефон" not in response.text.lower()
        assert not phone_ui.phone_keyboard_was_shown(OWNER)
    (wins,) = send(_buttons(send("contest")[0])["Мои выигрыши"])
    (ticket,) = send(_buttons(wins)["#1"])
    claim = _buttons(ticket)["Получить приз"]
    (prompt,) = send(claim)
    assert "по выдаче приза" in prompt.text
    assert prompt.reply_markup.keyboard[0][0].request_contact
    assert prompt.reply_markup.keyboard[1][0].text == "Позже"
    _, returned = send(text="Позже")
    assert "Билет #1" in returned.text and not phone_ui.phone_keyboard_was_shown(OWNER)
    send(claim)
    _, returned = send("phone_cancel_contest")
    assert "Билет #1" in returned.text and not phone_ui.phone_keyboard_was_shown(OWNER)
    send(claim)
    _, returned = send(text="/contest")
    assert "Финал" in returned.text and not phone_ui.phone_keyboard_was_shown(OWNER)
    send(claim)
    send(contact=Contact(user_id=OTHER, phone_number="89001112233", first_name="Друг"))
    assert not temp_db.get_user_phone(OWNER)
    saved, updated = send(
        contact=Contact(user_id=OWNER, phone_number="89001112233", first_name="Я")
    )
    assert temp_db.get_user_phone(OWNER) == "+79001112233"
    assert "9001112233" not in saved.text + updated.text
    assert "Контакт указан" in updated.text and "Получить приз" not in _buttons(updated)
    assert contests.can_claim(OWNER, 1)  # Providing contact is not issuance.
    temp_db.clear_user_phone(OWNER)
    send(claim)
    contests.issue_prize(cid, 1, 1)
    send(text="89001112233")
    assert not temp_db.get_user_phone(OWNER)
    assert not phone_ui.phone_keyboard_was_shown(OWNER)


@pytest.mark.parametrize("hidden", [True, False])
def test_switches_disable_pending_form_and_old_buttons(send, temp_db, hidden):
    _results()
    send("contest:phone:1")
    assert phone_ui.phone_keyboard_was_shown(OWNER)
    if hidden:
        contests.set_ui_hidden(True)
    else:
        contests.set_module_enabled(False)
    send(contact=Contact(user_id=OWNER, phone_number="89001112233", first_name="Я"))
    assert not temp_db.get_user_phone(OWNER)
    assert not phone_ui.phone_keyboard_was_shown(OWNER)
    for route in ("contest", "contest:help", "contest:results:0", "contest:ticket:1:0"):
        (screen,) = send(route)
        assert "Сейчас конкурсов нет" in screen.text
        assert list(_buttons(screen).values()) == ["back_to_main_menu"]
    assert not send("contest:phone")
    assert not send("contest:phone:1")
