import asyncio
import time
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from shop_bot import contests
from shop_bot.bot.phone_ui import phone_is_required

MSK = timezone(timedelta(hours=3))


def _when(timestamp):
    return datetime.fromtimestamp(timestamp, MSK).strftime("%d.%m.%Y в %H:%M МСК")


def _button(text, target):
    return InlineKeyboardButton(text=text, callback_data=target)


def _plural(count, one, few, many):
    if 11 <= count % 100 <= 14:
        return many
    return one if count % 10 == 1 else few if 2 <= count % 10 <= 4 else many


def _phone_gate():
    return (
        "<b>🎟 Конкурс</b>\n\nУкажите телефон, чтобы открыть конкурс и билеты. Номер можно изменить позже в профиле.",
        InlineKeyboardMarkup(
            inline_keyboard=[
                [_button("Указать телефон", "contest:phone")],
                [_button("☰ В меню", "back_to_main_menu")],
            ]
        ),
    )


async def contest_screen_for(user_id, view="", requested_page=0):
    if await asyncio.to_thread(contests.ui_hidden):
        return _hidden_screen()
    if await asyncio.to_thread(phone_is_required, user_id):
        return _phone_gate()
    state = await asyncio.to_thread(
        contests.public_state,
        user_id,
        requested_page if view == "tickets" else 0,
    )
    statuses = {}
    if state[0]:
        statuses = await asyncio.to_thread(
            contests.user_ticket_statuses, user_id, state[0]["id"]
        )
    return _screen(state, view, requested_page, statuses=statuses)


def _screen(state, view, requested_page=0, *, now=None, statuses=None):
    contest, count, page, pages, tickets, winners = state
    statuses = statuses or {}
    menu = [_button("☰ В меню", "back_to_main_menu")]
    back = [_button("О конкурсе", "contest")]
    my_tickets = [_button("Мои билеты", "contest:tickets:0")]
    if not contest:
        return (
            "<b>🎟 Конкурсы</b>\n\nСейчас нет открытых конкурсов.",
            InlineKeyboardMarkup(inline_keyboard=[menu]),
        )
    now = int(time.time()) if now is None else now
    status = contest["drawn_at"] is not None
    if view == "tickets":
        lines = ["<b>🎟 Мои билеты</b>", "", escape(contest["title"])]
        if count:
            lines += [
                f"Всего билетов: <b>{count}</b>",
                "",
                " · ".join(
                    f"<code>#{n}</code> {escape(statuses.get(str(n), 'Участвует'))}"
                    for n in tickets
                ),
            ]
        else:
            lines += ["", "Билетов пока нет."]
        rows = []
        if pages > 1:
            rows.append(
                [
                    _button("‹", f"contest:tickets:{max(0, page - 1)}"),
                    _button(f"{page + 1} / {pages}", "contest:noop"),
                    _button("›", f"contest:tickets:{min(pages - 1, page + 1)}"),
                ]
            )
        rows += [back, menu]
    elif view == "results":
        lines = ["<b>🏆 Итоги конкурса</b>", "", escape(contest["title"]), ""]
        if not status:
            lines += ["Розыгрыш ещё не состоялся."]
        elif not winners:
            lines += ["Розыгрыш завершён. Билетов для выбора победителя не было."]
        else:
            last_page = (len(winners) - 1) // 10
            page = min(last_page, requested_page)
            for idx, number in enumerate(
                winners[page * 10 : (page + 1) * 10], page * 10 + 1
            ):
                lines.append(f"{idx}-е место — <code>#{number}</code>")
        rows = []
        if winners and last_page:
            rows.append(
                [
                    _button("‹", f"contest:results:{max(0, page - 1)}"),
                    _button(f"{page + 1} / {last_page + 1}", "contest:noop"),
                    _button("›", f"contest:results:{min(last_page, page + 1)}"),
                ]
            )
        rows += [back, menu]
    elif view == "help":
        lines = ["<b>🎟 Как получать билеты?</b>", ""]
        for label, count in contests.purchase_rule_lines(contest):
            lines.append(
                f"• {label} — <b>+{count} {_plural(count, 'билет', 'билета', 'билетов')}</b>"
            )
        for label, field in (
            ("Покупка подписки в подарок", "gift_tickets"),
            (
                "Друг оплатил или продлил подписку по вашему приглашению",
                "invite_tickets",
            ),
        ):
            n = contest[field]
            if n:
                lines.append(
                    f"• {label} — <b>+{n} {_plural(n, 'билет', 'билета', 'билетов')}</b>"
                )
        if contests.purchase_rule_lines(contest):
            lines += [
                "",
                "Каждая отдельная оплата подходящего тарифа даёт билеты, даже если вы продлеваете один и тот же ключ.",
            ]
        if contest["invite_tickets"]:
            lines += [
                "",
                "Билеты начисляются за оплаты пользователей, привязанных к вашей реферальной ссылке.",
            ]
        if contest["help_text"]:
            lines += ["", escape(contest["help_text"])]
        rows = [my_tickets, back, menu]
    else:
        lines = [f"<b>🎟 {escape(contest['title'])}</b>", ""]
        if status:
            lines += ["🏁 Конкурс завершён."]
        elif not contest["enabled"]:
            lines += ["⏸ Конкурс приостановлен. Новые билеты пока не начисляются."]
        elif now < contest["starts_at"]:
            lines.append(f"🗓 <b>Старт:</b> {_when(contest['starts_at'])}")
        if not status:
            lines += [
                f"⏳ <b>Билеты до:</b> {_when(contest['ends_at'])}",
                f"🏆 <b>Розыгрыш:</b> {_when(contest['draw_at'])}",
            ]
        if contest["description"]:
            lines += ["", "<b>Условия конкурса</b>", escape(contest["description"])]
        if contest["prizes"]:
            lines += ["", "<b>Призы</b>", escape(contest["prizes"])]
        lines += ["", f"Ваши билеты: <b>{count}</b>"]
        rows = [
            [_button("Как получать билеты?", "contest:help")],
            my_tickets,
        ]
        if status:
            rows.insert(0, [_button("Итоги розыгрыша", "contest:results:0")])
        rows += [menu]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def _hidden_screen():
    return (
        "<b>🎟 Конкурсы</b>\n\nСейчас конкурсов нет.",
        InlineKeyboardMarkup(inline_keyboard=[[_button("☰ В меню", "back_to_main_menu")]]),
    )


def register_contest(router):
    @router.callback_query(
        F.message.chat.type == "private",
        F.data.regexp(r"^contest(?::(?:help|noop|(?:tickets|results):[0-9]{1,9}))?$"),
    )
    async def open_contest(callback):
        _, _, suffix = callback.data.partition(":")
        view, _, raw_page = suffix.partition(":")
        await callback.answer()
        if view == "noop" or not isinstance(callback.message, Message):
            return
        requested = int(raw_page or 0)
        text, keyboard = await contest_screen_for(
            callback.from_user.id, view, requested
        )
        try:
            await callback.message.edit_text(
                text, reply_markup=keyboard, parse_mode="HTML"
            )
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
        if (
            not await asyncio.to_thread(contests.ui_hidden)
            and await asyncio.to_thread(phone_is_required, callback.from_user.id)
        ):
            from shop_bot.bot.phone_ui import prompt_phone_request

            await prompt_phone_request(callback.message, callback.from_user.id)
        elif isinstance(callback.message, Message):
            from shop_bot.bot.phone_ui import dismiss_phone_keyboard

            await dismiss_phone_keyboard(callback.message, callback.from_user.id)

    @router.message(Command("contest"), F.chat.type == "private")
    async def contest_command(message):
        text, keyboard = await contest_screen_for(message.from_user.id)
        await message.answer(text, reply_markup=keyboard, parse_mode="HTML")
        if (
            not await asyncio.to_thread(contests.ui_hidden)
            and await asyncio.to_thread(phone_is_required, message.from_user.id)
        ):
            from shop_bot.bot.phone_ui import prompt_phone_request

            await prompt_phone_request(message, message.from_user.id)
        else:
            from shop_bot.bot.phone_ui import dismiss_phone_keyboard

            await dismiss_phone_keyboard(message, message.from_user.id)
