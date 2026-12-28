"""Активация подарочного кода без участия дарителя.
"""

from aiogram import (
    Bot,
    types,
)
from shop_bot.bot import keyboards
from shop_bot.data_manager import remnawave_repository as rw_repo

__all__ = [
    "_activate_gift_directly",
]

async def _activate_gift_directly(
    message: types.Message, bot: Bot, user_id: int, gift_code: str,
    *, activation: dict | None = None
) -> None:
    """Активировать подарок для пользователя."""
    try:
        if activation is None:
            success, gift = rw_repo.activate_user_gift(gift_code, user_id)
            status = "activated" if success else "error"
        else:
            status, gift = activation["status"], activation["gift"]
        if status != "activated":
            messages = {
                "not_found": "❌ Подарок не найден.",
                "expired": "⚠️ Срок действия подарка истёк.",
                "taken": "⚠️ Этот подарок уже был активирован.",
                "already_activated": "⚠️ Этот подарок уже был активирован.",
            }
            await message.answer(messages.get(status, "❌ Не удалось активировать подарок. Попробуйте позже."),
                                 reply_markup=keyboards.main_reply_keyboard)
            return

        # Получаем информацию о ключе
        key_id = gift.get('key_id')
        if key_id:
            key_data = rw_repo.get_key_by_id(key_id)
            if key_data:
                success_msg = (
                    "🎁 <b>Подарок успешно активирован!</b>\n\n"
                    f"✅ Ключ добавлен в ваш профиль\n"
                    f"🖥️ Сервер: {key_data.get('host_name', 'Unknown')}\n"
                    f"📅 Истекает: {key_data.get('expiry_date', 'Unknown')}"
                )
                await message.answer(success_msg, reply_markup=keyboards.main_reply_keyboard)
                await show_main_menu(message)
            else:
                await message.answer(
                    "⚠️ Подарок активирован, но ключ не найден. Свяжитесь с поддержкой.",
                    reply_markup=keyboards.main_reply_keyboard
                )
        else:
            await message.answer(
                "⚠️ Подарок активирован, но информация о ключе недоступна.",
                reply_markup=keyboards.main_reply_keyboard
            )
    
    except Exception as e:
        logger.error(f"Error activating gift {gift_code} for user {user_id}: {e}", exc_info=True)
        await message.answer(
            "❌ Ошибка при активации подарка. Попробуйте позже.",
            reply_markup=keyboards.main_reply_keyboard
        )
