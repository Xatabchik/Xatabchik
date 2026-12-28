"""Запрос и смена телефона в боте."""

import asyncio

from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from shop_bot.data_manager import database


class PhoneForm(StatesGroup):
    waiting = State()


def current_phone(user_id) -> str:
    return database.get_user_phone(int(user_id))


def phone_prompt_text(phone: str = "") -> str:
    if phone:
        return (
            "<b>📱 Телефон</b>\n\n"
            f"Сейчас указан: <code>{phone}</code>\n"
            "Отправьте новый номер или нажмите кнопку, чтобы поделиться контактом."
        )
    return (
        "<b>📱 Телефон</b>\n\n"
        "Укажите телефон, чтобы с вами можно было связаться.\n"
        "Отправьте номер сообщением или нажмите кнопку."
    )


def phone_request_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="Отправить мой телефон", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def phone_cancel_keyboard(back: str) -> InlineKeyboardMarkup:
    callback = "phone_cancel_contest" if back == "contest" else "phone_cancel_profile"
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Отмена", callback_data=callback)]]
    )


async def ask_phone(message, state: FSMContext, *, back: str, user_id: int):
    await state.set_state(PhoneForm.waiting)
    await state.update_data(phone_back=back)
    phone = await asyncio.to_thread(current_phone, user_id)
    await message.answer(
        phone_prompt_text(phone),
        reply_markup=phone_request_keyboard(),
        parse_mode="HTML",
    )
    await message.answer("Можно отменить ввод.", reply_markup=phone_cancel_keyboard(back))


async def _finish_phone(message, state: FSMContext, phone: str):
    data = await state.get_data()
    back = data.get("phone_back") or "show_profile"
    await state.clear()
    await message.answer(
        f"Телефон сохранён: <code>{phone}</code>",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode="HTML",
    )
    if back == "contest":
        from shop_bot.bot.contest_ui import contest_screen_for

        text, keyboard = await contest_screen_for(message.from_user.id)
        await message.answer(text, reply_markup=keyboard, parse_mode="HTML")
        return
    await message.answer(
        "Номер можно изменить в профиле.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Профиль", callback_data="show_profile")]
            ]
        ),
    )


def register_phone(router) -> None:
    @router.callback_query(F.data == "profile_phone")
    async def profile_phone(callback, state: FSMContext):
        await callback.answer()
        if not isinstance(callback.message, object) or callback.message is None:
            return
        await ask_phone(
            callback.message,
            state,
            back="show_profile",
            user_id=callback.from_user.id,
        )

    @router.callback_query(F.data == "contest:phone")
    async def contest_phone(callback, state: FSMContext):
        await callback.answer()
        if callback.message is None:
            return
        await ask_phone(
            callback.message,
            state,
            back="contest",
            user_id=callback.from_user.id,
        )

    @router.callback_query(F.data.in_({"phone_cancel_profile", "phone_cancel_contest"}))
    async def cancel_phone(callback, state: FSMContext):
        await state.clear()
        await callback.answer()
        if callback.message is None:
            return
        await callback.message.answer("Ввод телефона отменён.", reply_markup=ReplyKeyboardRemove())

    @router.message(PhoneForm.waiting, F.chat.type == "private", F.contact)
    async def phone_contact(message, state: FSMContext):
        contact = message.contact
        if not contact or contact.user_id != message.from_user.id:
            await message.answer("Нужен ваш собственный контакт. Отправьте номер ещё раз.")
            return
        await _save_phone_message(message, state, contact.phone_number)

    @router.message(PhoneForm.waiting, F.chat.type == "private", F.text)
    async def phone_text(message, state: FSMContext):
        await _save_phone_message(message, state, message.text)


async def _save_phone_message(message, state: FSMContext, raw):
    try:
        phone = await asyncio.to_thread(database.set_user_phone, message.from_user.id, raw)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await _finish_phone(message, state, phone)
