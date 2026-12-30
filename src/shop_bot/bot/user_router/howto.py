"""Старые кнопки инструкций закрывают экран и возвращают в меню."""

from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest

from shop_bot.bot import keyboards

__all__: list[str] = []


async def _close_instruction(callback: types.CallbackQuery) -> None:
    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=keyboards.create_back_to_menu_keyboard())
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


def register_howto(user_router: Router) -> None:
    """Регистрирует хендлеры блока в порядке исходного файла."""

    @user_router.callback_query(F.data.startswith("howto_vless_"))
    @registration_required
    async def show_instruction_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)

    @user_router.callback_query(F.data.startswith("howto_vless"))
    @registration_required
    async def show_instruction_menu_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)

    @user_router.callback_query(F.data == "howto_android")
    @registration_required
    async def howto_android_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)

    @user_router.callback_query(F.data.startswith("howto_android_"))
    @registration_required
    async def howto_android_key_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)

    @user_router.callback_query(F.data == "howto_ios")
    @registration_required
    async def howto_ios_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)

    @user_router.callback_query(F.data.startswith("howto_ios_"))
    @registration_required
    async def howto_ios_key_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)

    @user_router.callback_query(F.data == "howto_windows")
    @registration_required
    async def howto_windows_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)

    @user_router.callback_query(F.data.startswith("howto_windows_"))
    @registration_required
    async def howto_windows_key_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)

    @user_router.callback_query(F.data == "howto_linux")
    @registration_required
    async def howto_linux_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)

    @user_router.callback_query(F.data.startswith("howto_linux_"))
    @registration_required
    async def howto_linux_key_handler(callback: types.CallbackQuery):
        await _close_instruction(callback)
