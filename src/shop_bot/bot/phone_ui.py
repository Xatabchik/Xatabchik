"""Запрос и смена телефона в боте."""

import asyncio

from aiogram import F
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from shop_bot import contests
from shop_bot.bot import keyboards
from shop_bot.data_manager import database


class PhoneForm(StatesGroup):
    waiting = State()


def current_phone(user_id) -> str:
    return database.get_user_phone(int(user_id))


def phone_request_enabled() -> bool:
    return database.phone_request_enabled()


def phone_is_required(user_id) -> bool:
    return phone_request_enabled() and not current_phone(user_id)


# Пользователи, которым уже показали reply-кнопку «Отправить мой телефон».
# Telegram держит такую клавиатуру, пока бот не пришлёт другую.
_phone_keyboard_users: set[int] = set()


# После перезапуска бота метка пропадает, а кнопка телефона в Telegram остаётся.
_main_keyboard_users: set[int] = set()


def mark_phone_keyboard(user_id) -> None:
    user_id = int(user_id)
    _phone_keyboard_users.add(user_id)
    _main_keyboard_users.discard(user_id)


def phone_keyboard_was_shown(user_id) -> bool:
    return int(user_id) in _phone_keyboard_users


def clear_phone_keyboard_mark(user_id) -> None:
    _phone_keyboard_users.discard(int(user_id))


def note_main_keyboard(user_id) -> None:
    user_id = int(user_id)
    _phone_keyboard_users.discard(user_id)
    _main_keyboard_users.add(user_id)


async def restore_main_keyboard(message, user_id=None) -> None:
    """Возвращает обычную нижнюю клавиатуру.

    Сообщение нельзя удалять: вместе с ним Telegram возвращает прежнюю кнопку телефона.
    """
    await message.answer(
        "Кнопка «🏠 Главное меню» снова внизу чата.",
        reply_markup=keyboards.main_reply_keyboard,
    )
    if user_id is not None:
        note_main_keyboard(user_id)


async def dismiss_phone_keyboard(message, user_id) -> bool:
    """Убирает кнопку телефона, если запрос больше не нужен.

    Возвращает True, если клавиатура заменена. Перезапуск бота для этого не нужен:
    достаточно следующего открытия меню, профиля или нажатия старой кнопки.
    """
    if message is None or await asyncio.to_thread(phone_is_required, user_id):
        return False
    shown = phone_keyboard_was_shown(user_id)
    disabled = not phone_request_enabled()
    if not shown and not disabled:
        return False
    if disabled and not shown and int(user_id) in _main_keyboard_users:
        return False
    await restore_main_keyboard(message, user_id)
    return True


def phone_prompt_text(phone: str = "") -> str:
    if phone:
        return (
            "<b>📱 Телефон</b>\n\n"
            f"Сейчас указан: <code>{phone}</code>\n"
            "Отправьте новый номер или нажмите кнопку, чтобы поделиться контактом."
        )
    return (
        "<b>📱 Запрос номера</b>\n\n"
        "Номер не указан. Нажмите кнопку, чтобы отправить свой телефон, "
        "или пришлите номер сообщением."
    )


def phone_request_keyboard(*, contest=False) -> ReplyKeyboardMarkup:
    """Кнопка контакта стоит рядом с «Главное меню», чтобы меню не пропадало."""
    rows = [[KeyboardButton(text="Отправить мой телефон", request_contact=True)]]
    if contest:
        rows.append([KeyboardButton(text="Позже")])
    rows.append([KeyboardButton(text="🏠 Главное меню")])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        one_time_keyboard=False,
        is_persistent=True,
    )


def phone_cancel_keyboard(back: str) -> InlineKeyboardMarkup:
    callback = "phone_cancel_contest" if back == "contest" else "phone_cancel_profile"
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Отмена", callback_data=callback)]]
    )


async def prompt_phone_request(message, user_id: int, *, back: str = "show_profile"):
    """Показывает кнопку запроса номера, только если телефона нет."""
    if (
        back == "contest"
        or message is None
        or not await asyncio.to_thread(phone_is_required, user_id)
    ):
        return False
    await message.answer(
        phone_prompt_text(),
        reply_markup=phone_request_keyboard(),
        parse_mode="HTML",
    )
    mark_phone_keyboard(user_id)
    return True


def _claim_needs_phone(user_id, ticket_id):
    return (
        ticket_id is not None
        and 0 < ticket_id < 2**63
        and contests.can_claim(user_id, ticket_id)
        and phone_is_required(user_id)
    )


async def ask_phone(message, state: FSMContext, *, back: str, user_id: int, ticket_id=None):
    if back == "contest":
        if not await asyncio.to_thread(_claim_needs_phone, user_id, ticket_id):
            return False
        text = (
            "<b>🏆 Получение приза</b>\n\n"
            "Укажите телефон для связи по выдаче приза. Для участия в конкурсах номер не требуется.\n"
            "Отправьте свой контакт кнопкой внизу или пришлите номер сообщением."
        )
    else:
        if not phone_request_enabled():
            await restore_main_keyboard(message, user_id)
            return False
        text = phone_prompt_text(await asyncio.to_thread(current_phone, user_id))
    await state.set_state(PhoneForm.waiting)
    await state.update_data(phone_back=back, phone_ticket_id=ticket_id)
    await message.answer(
        text,
        reply_markup=phone_request_keyboard(contest=back == "contest"),
        parse_mode="HTML",
    )
    mark_phone_keyboard(user_id)
    if back != "contest":
        await message.answer("Можно отменить ввод.", reply_markup=phone_cancel_keyboard(back))
    return True


async def _return_to_contest(message, user_id, ticket_id):
    from shop_bot.bot.contest_ui import contest_screen_for

    text, keyboard = await contest_screen_for(
        user_id, "ticket" if ticket_id else "wins", ticket_id=ticket_id
    )
    await message.answer(text, reply_markup=keyboard, parse_mode="HTML")


async def _finish_phone(message, state: FSMContext | None, phone: str):
    data = {}
    if state is not None:
        data = await state.get_data()
        await state.clear()
    note_main_keyboard(message.from_user.id)
    if data.get("phone_back") == "contest":
        await message.answer(
            "Контакт указан. Приз ожидает выдачи.",
            reply_markup=keyboards.main_reply_keyboard,
        )
        await _return_to_contest(message, message.from_user.id, data["phone_ticket_id"])
        return
    await message.answer(
        f"Телефон сохранён: <code>{phone}</code>",
        reply_markup=keyboards.main_reply_keyboard,
        parse_mode="HTML",
    )
    await message.answer(
        "Номер можно изменить или удалить в профиле.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Профиль", callback_data="show_profile")]]
        ),
    )


def register_phone(router) -> None:
    @router.callback_query(F.data == "profile_phone")
    async def profile_phone(callback, state: FSMContext):
        await callback.answer()
        if callback.message is None:
            return
        await ask_phone(
            callback.message,
            state,
            back="show_profile",
            user_id=callback.from_user.id,
        )

    @router.callback_query(
        F.message.chat.type == "private",
        F.data.regexp(r"^contest:phone(?::[0-9]{1,19})?$"),
    )
    async def contest_phone(callback, state: FSMContext):
        if await asyncio.to_thread(contests.ui_hidden):
            await callback.answer("Конкурсы сейчас недоступны.")
            return
        await callback.answer()
        if callback.message is None:
            return
        user_id = callback.from_user.id
        # Old gate buttons did not identify a prize. Never start a form from them.
        if callback.data == "contest:phone":
            await _return_to_contest(callback.message, user_id, None)
            return
        ticket_id = int(callback.data.rsplit(":", 1)[1])
        if not await ask_phone(
            callback.message,
            state,
            back="contest",
            user_id=user_id,
            ticket_id=ticket_id,
        ):
            await _return_to_contest(callback.message, user_id, None)

    @router.callback_query(F.data == "profile_phone_delete")
    async def delete_phone(callback, state: FSMContext):
        await callback.answer()
        if callback.message is None:
            return
        await state.clear()
        try:
            await asyncio.to_thread(database.clear_user_phone, callback.from_user.id)
        except ValueError as exc:
            await callback.message.answer(str(exc))
            return
        if phone_request_enabled():
            await callback.message.answer(
                "Телефон удалён.",
                reply_markup=phone_request_keyboard(),
            )
            mark_phone_keyboard(callback.from_user.id)
            await prompt_phone_request(callback.message, callback.from_user.id)
            return
        note_main_keyboard(callback.from_user.id)
        await callback.message.answer(
            "Телефон удалён.",
            reply_markup=keyboards.main_reply_keyboard,
        )

    @router.callback_query(
        F.message.chat.type == "private",
        F.data.in_({"phone_cancel_profile", "phone_cancel_contest"}),
    )
    async def cancel_phone(callback, state: FSMContext):
        await callback.answer()
        if callback.message is None:
            return
        data = await state.get_data()
        contest = callback.data == "phone_cancel_contest"
        if contest != (data.get("phone_back") == "contest"):
            return
        await state.clear()
        note_main_keyboard(callback.from_user.id)
        await callback.message.answer(
            "Ввод телефона отменён.",
            reply_markup=keyboards.main_reply_keyboard,
        )
        if contest:
            await _return_to_contest(
                callback.message, callback.from_user.id, data.get("phone_ticket_id")
            )
            return
        if await asyncio.to_thread(phone_is_required, callback.from_user.id):
            await prompt_phone_request(callback.message, callback.from_user.id)

    @router.message(PhoneForm.waiting, F.chat.type == "private", F.contact)
    async def phone_contact(message, state: FSMContext):
        await _save_contact(message, state)

    @router.message(F.chat.type == "private", F.contact)
    async def phone_contact_anytime(message, state: FSMContext):
        await _save_contact(message, state)

    @router.message(PhoneForm.waiting, F.chat.type == "private", F.text)
    async def phone_text(message, state: FSMContext):
        if message.text == "Позже":
            data = await state.get_data()
            if data.get("phone_back") == "contest":
                await leave_contest_phone(message, state, message.from_user.id)
                await _return_to_contest(message, message.from_user.id, data.get("phone_ticket_id"))
                return
        if message.text.startswith("/") or message.text == "🏠 Главное меню":
            await leave_contest_phone(message, state, message.from_user.id)
            raise SkipHandler()
        await _save_phone_message(message, state, message.text)

    @router.callback_query(
        PhoneForm.waiting,
        F.message.chat.type == "private",
        F.data.in_({"back_to_main_menu", "open_main_menu"}),
    )
    async def leave_phone_for_menu(callback, state: FSMContext):
        await leave_contest_phone(callback.message, state, callback.from_user.id)
        raise SkipHandler()

    @router.message(StateFilter(None), F.chat.type == "private", F.text, ~F.text.startswith("/"))
    async def phone_text_if_missing(message, state: FSMContext):
        text = (message.text or "").strip()
        if text == "🏠 Главное меню":
            raise SkipHandler()
        if not message.from_user or not await asyncio.to_thread(
            phone_is_required, message.from_user.id
        ):
            raise SkipHandler()
        if not await asyncio.to_thread(database.get_user, message.from_user.id):
            raise SkipHandler()
        try:
            database.normalize_phone(text)
        except ValueError:
            raise SkipHandler()
        await _save_phone_message(message, state, text)


async def leave_contest_phone(message, state: FSMContext, user_id) -> None:
    # A persistent contact keyboard may also have come from the main menu.
    # Browsing contests should never leave a phone prompt active.
    waiting = await state.get_state() == PhoneForm.waiting.state
    if waiting:
        await state.clear()
    if waiting or phone_keyboard_was_shown(user_id):
        await restore_main_keyboard(message, user_id)


async def _cancel_stale_contest_phone(message, state: FSMContext) -> bool:
    """The prize may have been issued or hidden while waiting for a reply."""
    data = await state.get_data() if state is not None else {}
    if data.get("phone_back") != "contest":
        return False
    if await asyncio.to_thread(
        _claim_needs_phone, message.from_user.id, data.get("phone_ticket_id")
    ):
        return False
    await state.clear()
    await restore_main_keyboard(message, message.from_user.id)
    return True


async def _retry_phone(message, state, text):
    data = await state.get_data() if state is not None else {}
    keyboard = phone_request_keyboard(contest=data.get("phone_back") == "contest")
    await message.answer(text, reply_markup=keyboard)


async def _save_contact(message, state: FSMContext):
    if await _cancel_stale_contest_phone(message, state):
        return
    if not phone_request_enabled():
        await restore_main_keyboard(message, message.from_user.id)
        return
    contact = message.contact
    if not contact or contact.user_id != message.from_user.id:
        await _retry_phone(
            message, state, "Нужен ваш собственный контакт. Отправьте номер ещё раз."
        )
        return
    if not await asyncio.to_thread(database.get_user, message.from_user.id):
        await message.answer(
            "Пожалуйста, для начала работы со мной, отправьте команду /start",
            reply_markup=keyboards.main_reply_keyboard,
        )
        return
    await _save_phone_message(message, state, contact.phone_number)


async def _save_phone_message(message, state: FSMContext, raw):
    if await _cancel_stale_contest_phone(message, state):
        return
    if not phone_request_enabled():
        if state is not None:
            await state.clear()
        await restore_main_keyboard(message, message.from_user.id)
        return
    try:
        phone = await asyncio.to_thread(database.set_user_phone, message.from_user.id, raw)
    except ValueError as exc:
        await _retry_phone(message, state, str(exc))
        return
    await _finish_phone(message, state, phone)
