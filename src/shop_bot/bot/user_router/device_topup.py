"""Выбор пакета устройств и проверка условий перед оплатой."""

import uuid
from html import escape as html_escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from shop_bot.bot import keyboards
from shop_bot.data_manager import device_quota
from shop_bot.data_manager import remnawave_repository as rw_repo
from shop_bot.data_manager.remnawave_repository import get_balance, get_pending_metadata

__all__ = ["DeviceTopUp", "_requote_devices"]


class DeviceTopUp(StatesGroup):
    waiting_for_method = State()


def _requote_devices(user_id: int, shown: dict) -> dict:
    """В оплату попадает только свежий серверный расчёт, а не данные FSM."""
    if shown.get("user_id") != user_id:
        raise ValueError("Ключ не найден.")
    current = device_quota.quote(user_id, shown["key_id"], shown["package_id"])
    if any(current[field] != shown[field] for field in (
        "price", "expires_at", "devices", "plan_id", "host_name", "base", "extra",
    )):
        raise ValueError("Стоимость, срок или лимит изменились. Выберите пакет заново.")
    return current


def register_device_topup(user_router: Router) -> None:
    @user_router.pre_checkout_query.middleware()
    async def verify_device_invoice(handler, event: types.PreCheckoutQuery, data):
        """Между отправкой счёта Stars и оплатой могут измениться цена и срок."""
        if event.invoice_payload.startswith("device:"):
            metadata = get_pending_metadata(event.invoice_payload)
            if (
                not metadata or metadata.get("action") != "device_topup"
                or metadata.get("payment_method") != "Telegram Stars"
                or metadata.get("stars_amount") != event.total_amount or event.currency != "XTR"
            ):
                return await event.answer(ok=False, error_message="Счёт недействителен. Выберите пакет заново.")
            try:
                _requote_devices(event.from_user.id, metadata)
            except ValueError as exc:
                return await event.answer(ok=False, error_message=str(exc))
        return await handler(event, data)

    @user_router.callback_query(F.data.startswith("device_start_"))
    @registration_required
    async def device_start_handler(callback: types.CallbackQuery, state: FSMContext):
        try:
            key_id = int(callback.data.removeprefix("device_start_"))
        except ValueError:
            await callback.answer("Некорректный ключ.", show_alert=True)
            return
        key = rw_repo.get_key_by_id(key_id)
        if not key or key.get("user_id") != callback.from_user.id:
            await callback.answer("Ключ не найден.", show_alert=True)
            return

        packages = device_quota.card(key)["packages"]
        await callback.answer()
        await state.set_state(None)
        await state.update_data(device_quote=None, device_token=None)
        await callback.message.edit_text(
            "📱 Сколько устройств добавить до конца оплаченного срока ключа?"
            if packages else "Для этого ключа сейчас нет доступных пакетов устройств.",
            reply_markup=keyboards.create_device_packages_keyboard(key_id, packages),
        )

    @user_router.callback_query(F.data.startswith("device_pick_"))
    @registration_required
    async def device_pick_handler(callback: types.CallbackQuery, state: FSMContext):
        try:
            key_id, package_id = map(int, callback.data.removeprefix("device_pick_").split("_"))
        except ValueError:
            await callback.answer("Некорректный пакет.", show_alert=True)
            return
        user_id = callback.from_user.id
        try:
            quote = device_quota.quote(user_id, key_id, package_id)
        except ValueError as exc:
            await callback.answer(str(exc), show_alert=True)
            return

        await callback.answer()
        token = uuid.uuid4().hex[:16]
        await state.update_data(device_quote=quote, device_token=token)
        await state.set_state(DeviceTopUp.waiting_for_method)
        total = quote["base"] + quote["extra"]
        await callback.message.edit_text(
            f"📱 <b>Дополнительные устройства: +{quote['devices']}</b>\n"
            f"Лимит устройств: {total} → {total + quote['devices']}\n"
            f"Действуют до {html_escape(quote['until'])} (дней: {quote['days']}).\n"
            "Трафик не изменится. Дополнительные места не продлеваются автоматически.\n\n"
            f"<b>Итого к оплате: {quote['price']:.2f} ₽</b>\n"
            f"Ваш баланс: {get_balance(user_id):.2f} ₽\n\n"
            "Для подтверждения выберите способ оплаты:",
            reply_markup=keyboards.create_addon_payment_method_keyboard(
                device_token=token, back_callback=f"device_start_{key_id}",
            ),
        )
