"""Настоящий диспетчер aiogram, временная SQLite и полностью локальный Telegram."""
import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram import Bot, Dispatcher

from conftest import FAKE_BOT_TOKEN, insert_gift_key, insert_user

USER = 491001
FORUM = -100001
ADMIN = 491005
PNG = b"\x89PNG\r\n\x1a\n"
PDF = b"%PDF-1.4"


class LocalBot(Bot):
    def __init__(self, router):
        super().__init__(FAKE_BOT_TOKEN)
        self.dp = Dispatcher()
        self.dp.include_router(router)
        self.calls = []
        self.files = {"ping": PNG + b"1", "settings": PNG + b"2", "new": PNG + b"3", "pdf": PDF, "bad": b"GIF89a"}
        self.downloads = []

    async def __call__(self, method, **kwargs):
        self.calls.append(method)
        if method.__api_method__ == "getFile":
            return SimpleNamespace(file_path=method.file_id, file_size=None)
        return SimpleNamespace(message_id=777, message_thread_id=88, status="member")

    async def download_file(self, file_path, destination, **kwargs):
        self.downloads.append(file_path)
        destination.write(self.files[file_path])

    def send(self, text=None, *, callback=None, uid=USER, attachment=None,
             forum=False, chat_id=FORUM, thread=88):
        author = {"id": uid, "first_name": "A&B <test>", "is_bot": False}
        msg = {
            "message_id": 11, "date": 1700000000, "from": author, "text": text,
            "chat": {"id": uid, "type": "private"},
        }
        if forum:
            msg.update(chat={"id": chat_id, "type": "supergroup"}, message_thread_id=thread, is_topic_message=True)
        if attachment:
            msg["document"] = {"file_id": attachment, "file_unique_id": attachment, "mime_type": "image/png"}
        if callback:
            msg["from"] = {"id": self.id, "first_name": "Bot", "is_bot": True}
            event = {"callback_query": {"from": author, "id": "query", "chat_instance": "1",
                                        "message": msg, "data": callback}}
        else:
            event = {"message": msg}
        asyncio.run(self.dp.feed_raw_update(self, {"update_id": 1, **event}))

    @property
    def last(self):
        return next(m for m in reversed(self.calls) if getattr(m, "chat_id", None) == USER and getattr(m, "text", None))

    @property
    def buttons(self):
        return {b.text: b.callback_data for row in self.last.reply_markup.inline_keyboard for b in row}

    def click(self, label):
        self.send(callback=self.buttons[label])

    def draft(self):
        state = self.dp.fsm.get_context(bot=self, chat_id=USER, user_id=USER)
        data = asyncio.run(state.get_data())
        json.dumps(data)  # В FSM не должны оказаться байты или объекты Telegram.
        return data.get("draft")

    def method(self, name):
        return [m for m in self.calls if m.__api_method__ == name]


@pytest.fixture
def bot(temp_db, monkeypatch, tmp_path):
    from shop_bot.support_bot.handlers import get_support_router

    insert_user(temp_db.DB_FILE, USER)
    temp_db.update_setting("support_forum_chat_id", str(FORUM))
    temp_db.update_setting("admin_telegram_id", str(ADMIN))
    monkeypatch.setenv("TICKET_FILES_DIR", str(tmp_path / "media"))
    return LocalBot(get_support_router())


def test_no_free_ticket_and_no_stale_callbacks(bot, temp_db):
    bot.send("Привет")
    assert "Выберите категорию" in bot.last.text
    assert not any("возврат" in label.lower() for label in bot.buttons)
    stale = bot.buttons["Предложить идею"]
    bot.send(attachment="ping")
    assert not bot.downloads
    bot.click("Предложить идею")
    bot.send("  ")
    bot.click("Отмена")
    bot.send(callback=stale)
    assert not temp_db.get_user_tickets(USER) and not bot.method("createForumTopic")
    bot.send("💡 Предложить идею")
    bot.send("Добавить <i> & тест")
    ticket, = temp_db.get_user_tickets(USER)
    assert ticket["category"] == "idea" and ticket["message_thread_id"] == 88
    assert "&lt;i&gt; &amp; тест" in bot.last.text
    assert "Оформить возврат" not in bot.buttons
    bot.send("/start new")
    assert "уже есть" in bot.last.text
    bot.send("💡 Предложить идею")
    assert not bot.draft()
    assert len(bot.method("createForumTopic")) == 1
    assert all("<test>" not in m.text for m in bot.method("sendMessage"))


def test_legacy_ticket_forum_reply_notes_and_close(bot, temp_db):
    tid = temp_db.create_support_ticket(USER, "<b> & old")
    temp_db.add_support_message(tid, "note", "private")
    bot.send(attachment="ping")
    assert temp_db.get_ticket_messages(tid)[-1]["media"]
    bot.send(callback=f"admin_note_{tid}", uid=ADMIN, forum=True)
    bot.send("private <b>", uid=ADMIN, forum=True)
    assert temp_db.get_ticket_messages(tid)[-1]["sender"] == "note"
    assert all(m.chat_id != USER for m in bot.method("copyMessage"))
    bot.send("Ответ <A>", uid=ADMIN, forum=True)
    assert bot.method("copyMessage")[-1].chat_id == USER
    bot.send(callback=f"support_view_{tid}")
    assert "private" not in bot.last.text and "Ответ &lt;A&gt;" in bot.last.text
    assert "&lt;b&gt; &amp; old" in bot.last.text
    bot.click("💬 Ответить")
    bot.send(attachment="pdf")
    assert temp_db.get_ticket_messages(tid)[-1]["media"].endswith(".pdf")
    bot.click("✅ Закрыть")
    assert temp_db.get_ticket(tid)["status"] == "open"
    bot.click("Да, закрыть")
    assert temp_db.get_ticket(tid)["status"] == "closed" and bot.method("closeForumTopic")
    count = len(temp_db.get_ticket_messages(tid))
    bot.send("Поздно", uid=ADMIN, forum=True)
    bot.send(callback=f"support_reply_{tid}")
    bot.send("Поздно")
    assert len(temp_db.get_ticket_messages(tid)) == count
    assert bot.draft()["step"] == "category"


def test_forbidden_ownership_status_and_ban(bot, temp_db):
    tid = temp_db.create_support_ticket(USER + 1, "секрет")
    for prefix in ("view", "close", "confirm", "reply", "refund"):
        bot.send(callback=f"support_{prefix}_{tid}")
    assert "секрет" not in bot.last.text and not bot.draft()
    assert temp_db.get_ticket(tid)["status"] == "open"
    own = temp_db.create_support_ticket(USER, "мой")
    bot.send(callback=f"support_reply_{own}")
    temp_db.set_ticket_status(own, "closed")
    bot.send("не отправлять")
    assert not temp_db.get_ticket_messages(own)
    temp_db.ban_user(USER)
    for msg in ("/start new", "💡 Предложить идею", "/paysupport", "текст"):
        bot.send(msg)
        assert "заблокирован" in bot.last.text and not bot.draft()


def test_admin_callbacks_require_matching_forum_topic_and_role(bot, temp_db):
    tid = temp_db.create_support_ticket(USER, "Тема")
    temp_db.add_support_message(tid, "note", "private")
    bot.send(callback=f"admin_close_{tid}", uid=ADMIN, forum=True)
    assert temp_db.get_ticket(tid)["status"] == "open"
    temp_db.update_ticket_thread_info(tid, str(FORUM), 88)
    for action in ("close", "reopen", "delete", "star", "user", "note", "notes", "ban_user", "unban_user"):
        callback = f"admin_{action}_{tid}"
        bot.send(callback=callback, uid=ADMIN, forum=True, chat_id=FORUM - 1)
        bot.send(callback=callback, uid=ADMIN, forum=True, thread=89)
        bot.send(callback=callback, uid=ADMIN)
        bot.send(callback=callback, uid=USER + 1, forum=True)
    assert {m.__api_method__ for m in bot.calls} <= {"answerCallbackQuery", "getChatMember"}
    assert temp_db.get_ticket(tid)["status"] == "open"
    bot.send(callback=f"admin_close_{tid}", uid=ADMIN, forum=True)
    assert temp_db.get_ticket(tid)["status"] == "closed"
    other = temp_db.create_support_ticket(USER, "Другая тема")
    bot.send(callback=f"admin_reopen_{tid}", uid=ADMIN, forum=True)
    assert temp_db.get_ticket(tid)["status"] == "closed"
    temp_db.set_ticket_status(other, "closed")
    bot.send(callback=f"admin_reopen_{tid}", uid=ADMIN, forum=True)
    assert temp_db.get_ticket(tid)["status"] == "open"
    assert not bot.method("pinChatMessage")
    bot.send(callback=f"admin_star_{tid}", uid=ADMIN, forum=True)
    assert temp_db.get_ticket(tid)["subject"].startswith("⭐ ")
    assert bot.method("pinChatMessage")


def test_connection_catalog_paging(bot):
    bot.send(callback="support_new_ticket")
    bot.click("Проблема с подключением")
    assert "Алтайский край" in bot.buttons
    for _ in range(10):
        bot.click("Далее →")
    assert "Далее →" not in bot.buttons
    bot.click("Ярославская область")
    bot.click("Ростелеком")
    assert bot.draft()["data"]["region"] == "Ярославская область"
    assert bot.draft()["data"]["operator"] == "Ростелеком"


def test_connection_search_requires_explicit_choice(bot):
    bot.send(callback="support_new_ticket")
    bot.click("Проблема с подключением")
    bot.click("Найти регион")
    assert bot.draft()["step"] == "region_search"
    bot.click("⬅️ Назад")
    assert "Алтайский край" in bot.buttons
    bot.click("Найти регион")
    bot.send("абвгд")
    assert "Свой вариант" in bot.buttons and "region" not in bot.draft()["data"]
    bot.click("Найти регион")
    bot.send("татар")
    assert "Республика Татарстан" in bot.buttons and "Москва" not in bot.buttons
    assert "region" not in bot.draft()["data"]
    bot.click("Сбросить поиск")
    assert "Алтайский край" in bot.buttons
    bot.send("мОск")
    bot.click("Московская область")
    assert "МТС" in bot.buttons
    bot.send("tele2")
    bot.click("T2 (Tele2)")
    assert bot.draft()["data"]["region"] == "Московская область"
    assert bot.draft()["data"]["operator"] == "T2 (Tele2)"


@pytest.mark.parametrize("program, hint", [
    ("UXWay", "Проверить пинг серверов"),
    ("DoDo APP", "обновления ключа"),
    ("INCY", "молнию"),
    ("Happ", "спидометра"),
])
def test_connection_ping_guide_and_skip(bot, temp_db, program, hint):
    bot.send(callback="support_new_ticket")
    bot.click("Проблема с подключением")
    bot.send("Москва")
    bot.click("Москва")
    bot.click("МТС")
    bot.click(program)
    bot.click("Всё верно")
    assert program in bot.last.text and hint in bot.last.text
    bot.click("Пропустить, я не знаю")
    assert bot.draft()["step"] == "settings" and "Пропустить, я не знаю" not in bot.buttons
    bot.send(attachment="settings")
    bot.click("Добавить скриншот пинга")
    bot.send(attachment="ping")
    assert not bot.draft()["data"].get("skip_ping")
    bot.click("Заменить: Скриншот пинга")
    bot.click("Пропустить, я не знаю")
    assert bot.draft()["step"] == "review" and "Проверка пинга пропущена" in bot.last.text
    bot.click("Отправить")
    ticket, = temp_db.get_user_tickets(USER)
    message, settings = temp_db.get_ticket_messages(ticket["ticket_id"])
    assert "пропустил проверку пинга" in message["content"]
    assert settings["attachment_kind"] == "settings"
    assert [m.caption for m in bot.method("sendDocument")] == ["Настройки программы"]
    assert any(m.chat_id == FORUM and "пропустил проверку пинга" in m.text for m in bot.method("sendMessage"))


def test_connection_attachments_retry_replace_and_profile(bot, temp_db):
    bot.send(callback="support_new_ticket")
    bot.click("Проблема с подключением")
    bot.click("Свой вариант")
    bot.send("<Москва>")
    bot.click("МТС")
    bot.click("Свой вариант")
    bot.send("Программа")
    assert "&lt;Москва&gt;" in bot.last.text
    bot.click("Всё верно")
    assert "JPG или PNG" in bot.last.text and "Скрывайте пароли" not in bot.last.text
    bot.files["webp"] = b"RIFF\x10\x00\x00\x00WEBPxxxx"
    bot.send(attachment="webp")
    assert not bot.draft()["files"] and bot.draft()["step"] == "ping"
    bot.send(attachment="ping")
    bot.click("⬅️ Назад")
    bot.click("Оставить прежний файл")
    assert bot.draft()["step"] == "settings"
    bot.send(attachment="pdf")
    bot.send(attachment="bad")
    assert bot.draft()["files"] == {"ping": "ping"}
    bot.send(attachment="settings")
    bot.click("Заменить: Скриншот пинга")
    bot.send(attachment="new")
    assert bot.draft()["files"] == {"ping": "new", "settings": "settings"}
    assert not temp_db.get_user_tickets(USER) and not bot.method("createForumTopic")
    assert not Path(temp_db.get_ticket_media_root()).exists()
    bot.click("Отправить")
    ticket, = temp_db.get_user_tickets(USER)
    assert ticket["region"] == "<Москва>" and ticket["program"] == "Программа"
    assert bot.downloads[-2:] == ["new", "settings"]
    assert [m.caption for m in bot.method("sendDocument")] == ["Скриншот пинга", "Настройки программы"]
    temp_db.set_ticket_status(ticket["ticket_id"], "closed")
    bot.send("/start new")
    bot.click("Проблема с подключением")
    assert "МТС" in bot.last.text and "Всё верно" in bot.buttons
    bot.click("Изменить: Программа")
    bot.click("Свой вариант")
    bot.send("Другая")
    bot.click("Всё верно")
    assert bot.draft()["step"] == "ping" and not bot.draft()["files"]
    assert bot.draft()["data"]["operator"] == "МТС"


@pytest.mark.parametrize("label,category", [
    ("Не выдан ключ", "missing"), ("Баланс не пополнен", "balance"),
    ("Ключ не продлён", "renewal"),
])
def test_payment_without_reference(bot, temp_db, label, category):
    bot.send("/start paysupport")
    assert "Предложить идею" not in bot.buttons
    assert not any("возврат" in label.lower() for label in bot.buttons)
    bot.click(label)
    bot.click("Другой платёж")
    bot.click("Внешняя оплата, в том числе Stars")
    if category == "renewal":
        bot.click("Нет в списке")
    assert bot.draft()["step"] == "receipt"
    bot.send(attachment="pdf")
    bot.send("Комментарий <a>")
    submit = bot.buttons["Отправить"]
    bot.send(callback=submit)
    bot.send(callback=submit)
    ticket, = temp_db.get_user_tickets(USER)
    assert ticket["category"] == category and not ticket.get("payment_id")
    assert "Комментарий &lt;a&gt;" in bot.last.text
    assert len(bot.method("createForumTopic")) == 1
    assert len(temp_db.get_ticket_messages(ticket["ticket_id"])) == 2


def test_refund_invite_requires_admin_in_matching_topic_and_expires(bot, temp_db):
    tid = temp_db.create_support_ticket(USER, "Вопрос")
    temp_db.update_ticket_thread_info(tid, str(FORUM), 88)
    action = f"admin_refund_{tid}"
    for uid, chat, thread in [(USER, FORUM, 88), (ADMIN, FORUM, 99), (ADMIN, FORUM-1, 88)]:
        bot.send(callback=action, uid=uid, forum=True, chat_id=chat, thread=thread)
    bot.send(callback=f"support_refund_{tid}")
    assert not bot.draft() and not temp_db.get_ticket(tid)["refund_invited_at"]
    bot.send(callback=action, uid=ADMIN, forum=True)
    bot.send(callback=action, uid=ADMIN, forum=True)
    assert len(temp_db.get_ticket_messages(tid)) == 1
    assert temp_db.get_ticket(tid)["refund_invited_by"] == f"telegram:{ADMIN}"
    bot.click("Оформить возврат")
    bot.click("Другой платёж")
    bot.click("Внешняя оплата, в том числе Stars")
    bot.click("Нет в списке")
    bot.click("Спорное автопродление")
    assert "не отменяет автопродление" in bot.last.text
    temp_db.set_ticket_status(tid, "closed")
    bot.send(attachment="pdf")
    assert not bot.downloads
    assert not temp_db.get_ticket(tid)["refund_requested_at"]


def test_forum_card_includes_staff_only_activity_and_user_button_refreshes_it(bot, temp_db):
    tid = temp_db.create_support_ticket(USER, "Вопрос")
    with sqlite3.connect(temp_db.DB_FILE) as db:
        db.execute("""INSERT INTO vpn_keys(user_id,host_name,subscription_url,expire_at)
                      VALUES (?, 'EU <1>', 'vless://hidden', '2035-12-31 22:05')""", (USER,))
        db.execute("""INSERT INTO transactions(user_id,payment_id,amount_rub,status,payment_method)
                      VALUES (?, 'private-id', 581, 'partially_refunded', 'Wallet & Co')""", (USER,))
    bot.send("Подскажите")
    card = next(m for m in bot.method("sendMessage") if m.chat_id == FORUM and m.reply_markup)
    assert "EU &lt;1&gt;" in card.text and "01.01.2036 01:05 МСК" in card.text
    assert "581.00 ₽" in card.text and "Частично возвращен" in card.text and "Wallet &amp; Co" in card.text
    assert "private-id" not in card.text and "vless://" not in card.text
    assert "581.00" not in bot.last.text and "Последний ключ" not in bot.last.text
    assert [m["content"] for m in temp_db.get_ticket_messages(tid)] == ["Подскажите"]
    with sqlite3.connect(temp_db.DB_FILE) as db:
        db.execute("UPDATE transactions SET status='refunded' WHERE user_id=?", (USER,))
    bot.send(callback=f"admin_user_{tid}", uid=ADMIN, forum=True)
    refreshed = bot.method("sendMessage")[-1]
    assert refreshed.chat_id == FORUM and "Возвращен" in refreshed.text


def test_recent_internal_payment_and_refund_in_same_ticket(bot, temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as db:
        for i in range(3):
            db.execute("""INSERT INTO transactions(payment_id, user_id, status, amount_rub, payment_method)
                          VALUES(?, ?, 'paid', ?, 'Balance')""", ("pay" + str(i), USER, i + 100))
    bot.send("/paysupport")
    bot.click("Не выдан ключ")
    assert "102.00" in bot.last.text and "100.00" not in bot.last.text
    bot.click("Более ранние")
    assert "100.00" in bot.last.text
    bot.click(next(k for k in bot.buttons if k.startswith("1.")))
    assert "до 5 минут" in bot.last.text
    bot.click("Подожду")
    assert not bot.draft() and not temp_db.get_user_tickets(USER)
    bot.send("/start new")
    bot.click("Не выдан ключ")
    bot.click(next(k for k in bot.buttons if k.startswith("1.")))
    bot.click("Всё равно создать обращение")
    bot.click("Отправить")
    ticket, = temp_db.get_user_tickets(USER)
    assert ticket["payment_id"] == "pay2"
    assert "Оформить возврат" not in bot.buttons
    card = next(m for m in bot.method("sendMessage") if m.chat_id == FORUM and m.reply_markup)
    assert card.text.index("102.00") < card.text.index("101.00") < card.text.index("100.00")
    invite = next(b for row in card.reply_markup.inline_keyboard for b in row if b.text == "Пользователь хочет возврат")
    bot.send(callback=invite.callback_data, uid=ADMIN, forum=True)
    bot.click("Оформить возврат")
    bot.click("Нет в списке")
    bot.click("Доступ не предоставлен")
    bot.click("Отправить")
    updated, = temp_db.get_user_tickets(USER)
    assert updated["ticket_id"] == ticket["ticket_id"] and updated["refund_reason"] == "no_access"
    assert "Оформить возврат" not in bot.buttons
    assert len(bot.method("createForumTopic")) == 1


def test_late_validation_and_concurrent_web_ticket(bot, temp_db):
    bot.send("/start new")
    bot.click("Ключ не продлён")
    bot.click("Другой платёж")
    bot.click("Списание с баланса")
    bot.click("Нет в списке")
    bot.send(attachment="pdf")
    assert not bot.draft()["files"]
    bot.files["big"] = PNG + b"x" * (10 * 1024 * 1024)
    bot.send(attachment="big")
    assert not bot.draft()["files"]
    bot.send(attachment="ping")
    bot.files["ping"] = b"changed"
    bot.click("Отправить")
    assert "формате" in bot.last.text
    assert not temp_db.get_user_tickets(USER)
    bot.click("Заменить: Подтверждение оплаты")
    bot.send(attachment="new")
    web_ticket = temp_db.create_support_ticket(USER, "Из кабинета")
    bot.click("Отправить")
    assert not bot.draft() and not bot.method("createForumTopic")
    assert not temp_db.get_ticket_messages(web_ticket)


def test_linked_key_and_actual_period_not_invoice_date(bot, temp_db):
    _, key_id = insert_gift_key(temp_db.DB_FILE, from_user_id=USER, gift_code="mine")
    with sqlite3.connect(temp_db.DB_FILE) as db:
        db.execute("""INSERT INTO transactions(payment_id,user_id,status,amount_rub,payment_method,metadata)
                      VALUES('renewal',?,'paid',200,'Balance','{"action":"extend"}')""", (USER,))
        db.execute("""INSERT INTO support_periods(payment_id,user_id,key_id,starts_at,auto,paid_at)
                      VALUES('renewal',?,?,'2026-01-15 11:30:00',0,'2026-01-10 08:00:00')""", (USER, key_id))
    bot.send("/paysupport")
    bot.click("Ключ не продлён")
    bot.click(next(k for k in bot.buttons if k.startswith("1.")))
    assert bot.draft()["step"] == "review"
    assert f"#{key_id}" in bot.last.text
    bot.click("Отправить")
    ticket, = temp_db.get_user_tickets(USER)
    bot.send(callback=f"admin_refund_{ticket['ticket_id']}", uid=ADMIN, forum=True)
    bot.click("Оформить возврат")
    bot.click("Услуга больше не нужна")
    assert "16.01.2026 14:30:00 МСК" in bot.last.text
    assert "10.01.2026" in bot.last.text
    assert not bot.downloads
    bot.click("Отправить")
    ticket, = temp_db.get_user_tickets(USER)
    assert ticket["category"] == "refund" and ticket["key_id"] == key_id


def test_refund_uses_receipt_of_bound_payment_without_upload(bot, temp_db):
    from shop_bot import smart_support

    temp_db.create_payload_pending("one", USER, 120, {"payment_method": "Platega", "action": "new"})
    temp_db.find_and_complete_pending_transaction("one")
    tid = smart_support.submit(
        USER, {"category": "missing", "payment_id": "one", "acknowledge_recent": True}, {"receipt": PDF}
    )
    assert smart_support.invite_refund(temp_db.get_ticket(tid), "panel:test")
    bot.send("/paysupport")
    bot.click("Оформить возврат")
    bot.click("Нет в списке")
    bot.click("Доступ не предоставлен")
    assert f"чек из обращения #{tid}" in bot.last.text
    assert bot.draft()["step"] == "review"
    bot.click("Отправить")
    assert temp_db.get_ticket(tid)["refund_requested_at"]
    assert not bot.downloads
    assert sum(bool(m.get("media")) for m in temp_db.get_ticket_messages(tid)) == 1


def test_shop_paysupport(temp_db):
    from shop_bot.bot.user_router.router import get_user_router
    from shop_bot.bot.user_router.states import TopUpProcess

    temp_db.update_setting("support_bot_username", "@TestSupportBot")
    shop = LocalBot(get_user_router())
    shop.send("/paysupport")
    assert "Telegram Stars" in shop.last.text
    assert shop.last.reply_markup.inline_keyboard[0][0].url == "https://t.me/TestSupportBot?start=paysupport"
    state = shop.dp.fsm.get_context(bot=shop, chat_id=USER, user_id=USER)
    asyncio.run(state.set_state(TopUpProcess.waiting_for_amount))
    temp_db.update_setting("support_bot_username", "")
    temp_db.update_setting("support_user", "https://t.me/TestAgent")
    shop.send("/paysupport")
    assert shop.last.reply_markup.inline_keyboard[0][0].url == "https://t.me/TestAgent"
    assert asyncio.run(state.get_state()) == TopUpProcess.waiting_for_amount.state
