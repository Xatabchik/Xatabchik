"""Докупка LTE-трафика и общая оплата пакетов LTE и устройств."""

import uuid
from html import escape as html_escape
from yookassa import (
    Payment,
    Configuration,
)
from decimal import (
    Decimal,
    ROUND_HALF_UP,
)
from aiogram import (
    Router,
    F,
    Bot,
    types,
)
from aiogram.types import LabeledPrice
from aiogram.filters import and_f, or_f
from aiogram.fsm.context import FSMContext
from shop_bot.bot import keyboards
from shop_bot.bot.user_router.formatting import build_yookassa_receipt
from shop_bot.data_manager.remnawave_repository import (
    deduct_from_balance,
    get_setting,
    create_payload_pending,
    get_balance,
    get_plan_by_id,
    deduct_from_referral_balance,
)
from shop_bot.data_manager import remnawave_repository as rw_repo
from shop_bot.data_manager import database

__all__: list[str] = []


def _pay(*methods: str):
    """Кнопка из другого сценария оплаты не должна использовать текущий расчёт."""
    return or_f(
        and_f(LteGbTopUp.waiting_for_method, F.data.in_({f"ltegb_pay_{m}" for m in methods})),
        and_f(DeviceTopUp.waiting_for_method, F.data.startswith(tuple(f"device_pay_{m}:" for m in methods))),
    )


async def _checkout(callback: types.CallbackQuery, state: FSMContext, method: str) -> dict | None:
    data = await state.get_data()
    user_id = callback.from_user.id
    if (getattr(callback, "data", "") or "").startswith("device_pay_"):
        button, _, token = callback.data.partition(":")
        shown = data.get("device_quote")
        if not token or token != data.get("device_token") or not shown or shown["user_id"] != user_id:
            await callback.answer("Этот расчёт устарел. Выберите пакет заново.", show_alert=True)
            return None
        provider = button.removeprefix("device_pay_")
        if provider not in ("balance", "referral_balance") and not _get_payment_methods().get(provider):
            await callback.answer("Способ оплаты недоступен.", show_alert=True)
            return None
        try:
            metadata = _requote_devices(user_id, shown)
        except ValueError as exc:
            await state.clear()
            await callback.answer()
            await callback.message.edit_text(
                f"❌ {html_escape(str(exc))}",
                reply_markup=keyboards.create_device_packages_keyboard(shown["key_id"], []),
            )
            return None
    else:
        metadata = {
            "user_id": user_id,
            "price": float(data.get("lte_package_price", 0)),
            "action": "lte_gb_topup",
            "key_id": data.get("lte_key_id"),
            "package_id": data.get("lte_package_id"),
            "size_gb": data.get("lte_package_size_gb"),
        }
    if metadata["price"] <= 0:
        await callback.answer("Некорректная цена пакета.", show_alert=True)
        await state.clear()
        return None
    payment_id = str(uuid.uuid4())
    if method in ("Balance", "ReferralBalance"):
        prefix = "balance" if method == "Balance" else "referral_balance"
        payment_id = f"{prefix}:{user_id}:{payment_id}"
    else:
        await callback.answer("Готовлю счёт...")
    return {**metadata, "payment_method": method, "payment_id": payment_id}


def _description(metadata: dict) -> str:
    if metadata["action"] == "device_topup":
        return f"Дополнительные устройства: +{metadata['devices']} до {metadata['until']}"
    return f"Докупка {metadata['size_gb']} ГБ LTE-трафика"


async def _save_pending(callback: types.CallbackQuery, state: FSMContext, metadata: dict) -> bool:
    try:
        if create_payload_pending(metadata["payment_id"], metadata["user_id"], metadata["price"], metadata):
            return True
    except Exception:
        logger.exception("Не удалось сохранить счёт %s", metadata["payment_id"])
    await state.clear()
    await callback.message.edit_text("❌ Не удалось сохранить счёт. Попробуйте позже.")
    return False


def register_lte_topup(user_router: Router) -> None:
    """Регистрирует хендлеры блока в порядке исходного файла."""

    def _resolve_plan_for_lte_topup(key_id: int, user_id: int) -> tuple[dict, dict] | tuple[None, None]:
        key_data = rw_repo.get_key_by_id(key_id)
        if not key_data or key_data.get('user_id') != user_id:
            return None, None
        plan_id = _resolve_plan_id_for_key(key_data)
        if not plan_id:
            return None, None
        plan = get_plan_by_id(plan_id)
        if not database.should_account_lte_traffic(plan, key_data.get('host_name')):
            return None, None
        return key_data, plan

    @user_router.callback_query(F.data.startswith("lte_gb_start_"))
    @registration_required
    async def lte_gb_start_handler(callback: types.CallbackQuery, state: FSMContext):
        await callback.answer()
        user_id = callback.from_user.id
        try:
            key_id = int(callback.data.split("_")[-1])
        except Exception:
            await callback.answer("Ошибка данных", show_alert=True)
            return

        key_data, plan = _resolve_plan_for_lte_topup(key_id, user_id)
        if not plan:
            await callback.message.edit_text(
                "❌ Для тарифа этого ключа не настроена докупка LTE.",
                reply_markup=keyboards.create_back_to_menu_keyboard()
            )
            return

        packages = database.get_lte_packages_for_plan(plan, only_active=True)
        lte_label = database.get_lte_squad_display_label(key_data.get("host_name"))
        lte_label_html = html_escape(lte_label)
        if not packages:
            await callback.message.edit_text(
                f"❌ Пакеты докупки {lte_label_html} для этого тарифа пока не настроены. Обратитесь к администратору.",
                reply_markup=keyboards.create_back_to_menu_keyboard()
            )
            return

        await state.update_data(lte_key_id=key_id)
        await callback.message.edit_text(
            f"Выберите объём докупаемого {lte_label_html}-трафика (💰 premium-ноды):",
            reply_markup=keyboards.create_lte_packages_keyboard(key_id, packages, lte_label=lte_label)
        )

    @user_router.callback_query(F.data.startswith("lte_gb_pick_"))
    @registration_required
    async def lte_gb_pick_handler(callback: types.CallbackQuery, state: FSMContext):
        await callback.answer()
        user_id = callback.from_user.id
        try:
            parts = callback.data.split("_")
            package_id = int(parts[-1])
            key_id = int(parts[-2])
        except Exception:
            await callback.answer("Ошибка данных", show_alert=True)
            return

        key_data, plan = _resolve_plan_for_lte_topup(key_id, user_id)
        if not plan:
            await callback.message.edit_text("❌ Ошибка: тариф ключа не найден.")
            return

        package = database.get_traffic_package_by_id(package_id)
        # Принадлежность (свой пакет или пакет хоста ключа) плюс текущая видимость: у тарифа
        # с собственным списком пакеты хоста купить нельзя, даже зная их package_id.
        visible_ids = {
            int(p['package_id'])
            for p in database.get_lte_packages_for_plan(plan, only_active=True)
        }
        if (
            not package
            or not database.lte_package_applies_to_plan(package, plan)
            or int(package['package_id']) not in visible_ids
        ):
            await callback.answer("Пакет не найден", show_alert=True)
            return

        await state.update_data(
            lte_key_id=key_id,
            lte_package_id=package_id,
            lte_package_price=float(package.get('price') or 0),
            lte_package_size_gb=float(package.get('size_gb') or 0),
        )

        try:
            main_balance = get_balance(user_id)
        except Exception:
            main_balance = 0.0

        size_gb = float(package.get('size_gb') or 0)
        price = float(package.get('price') or 0)
        size_txt = f"{size_gb:.0f}" if size_gb == int(size_gb) else f"{size_gb:g}"
        lte_label_html = html_escape(database.get_lte_squad_display_label(key_data.get("host_name")))

        await callback.message.edit_text(
            f"💰 Докупка {size_txt} ГБ {lte_label_html} — {price:.0f} RUB\n"
            f"Ваш баланс: {main_balance:.0f} RUB\n\n"
            "Выберите способ оплаты:",
            reply_markup=keyboards.create_lte_gb_payment_method_keyboard(PAYMENT_METHODS)
        )
        await state.set_state(LteGbTopUp.waiting_for_method)

    @user_router.callback_query(_pay("balance", "referral_balance"))
    async def ltegb_pay_balance_handler(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
        referral = callback.data.partition(":")[0].endswith("_referral_balance")
        metadata = await _checkout(callback, state, "ReferralBalance" if referral else "Balance")
        if not metadata:
            return
        deduct = deduct_from_referral_balance if referral else deduct_from_balance
        if not deduct(metadata["user_id"], metadata["price"]):
            balance = "реферальном балансе" if referral else "балансе"
            await callback.answer(f"Недостаточно средств на {balance}.", show_alert=True)
            return
        metadata["chat_id"] = callback.message.chat.id
        metadata["message_id"] = callback.message.message_id
        try:
            await state.clear()
            await callback.answer()
        except Exception:
            logger.warning("Не удалось закрыть экран оплаты %s", metadata["payment_id"], exc_info=True)
        result = await process_successful_payment(bot, metadata)
        # При False обработчик выдачи сам уведомляет пользователя о возврате или сверке.
        # Успешная докупка LTE может вернуть None.
        if result is False and metadata["action"] == "device_topup":
            logger.warning("Докупка устройств не подтверждена: %s", metadata["payment_id"])
            await callback.message.answer(
                "Увеличение лимита пока не подтверждено. Проверьте статус ключа.",
                reply_markup=keyboards.create_device_packages_keyboard(metadata["key_id"], []),
            )

    @user_router.callback_query(_pay("yookassa"))
    async def ltegb_pay_yookassa_handler(callback: types.CallbackQuery, state: FSMContext):
        metadata = await _checkout(callback, state, "YooKassa")
        if not metadata:
            return
        yookassa_shop_id = get_setting("yookassa_shop_id")
        yookassa_secret_key = get_setting("yookassa_secret_key")
        if not yookassa_shop_id or not yookassa_secret_key:
            await callback.message.answer("❌ YooKassa не настроен. Обратитесь к администратору.")
            await state.clear()
            return
        Configuration.account_id = yookassa_shop_id
        Configuration.secret_key = yookassa_secret_key

        description = _description(metadata)
        payment_id = metadata["payment_id"]
        price_str = f"{metadata['price']:.2f}"
        receipt = build_yookassa_receipt(get_setting("receipt_email"), description, price_str)
        if not receipt:
            await callback.message.answer(
                "❌ Не указан корректный email для чека. Обратитесь в техподдержку"
            )
            await state.clear()
            return
        if not await _save_pending(callback, state, metadata):
            return
        try:
            payment_payload = {
                "amount": {"value": price_str, "currency": "RUB"},
                "confirmation": {"type": "redirect", "return_url": f"https://t.me/{TELEGRAM_BOT_USERNAME}"},
                "capture": True,
                "description": description,
                "metadata": {"payment_id": payment_id}
            }
            payment_payload["receipt"] = receipt
            payment = Payment.create(payment_payload, uuid.uuid4())
            try:
                provider_payment_id = getattr(payment, "id", None)
                if provider_payment_id:
                    database.patch_pending_metadata(payment_id, {"yookassa_payment_id": str(provider_payment_id)})
            except Exception as e:
                logger.warning(f"YooKassa: не удалось сохранить provider id: {e}")
            await state.clear()
            await callback.message.edit_text(
                "Нажмите на кнопку ниже для оплаты:",
                reply_markup=keyboards.create_yookassa_payment_keyboard(payment.confirmation.confirmation_url, payment_id)
            )
        except Exception as e:
            logger.error(f"Failed to create YooKassa payment: {e}", exc_info=True)
            await callback.message.answer("Не удалось создать ссылку на оплату.")
            await state.clear()

    @user_router.callback_query(_pay("platega"))
    async def ltegb_pay_platega_handler(callback: types.CallbackQuery, state: FSMContext):
        metadata = await _checkout(callback, state, "Platega")
        if not metadata:
            return
        if not _platega_is_enabled():
            await callback.message.edit_text("❌ Platega временно недоступен.")
            await state.clear()
            return
        if not await _save_pending(callback, state, metadata):
            return
        payment_id = metadata["payment_id"]
        pay_url, txid = await _create_platega_payment_link(
            amount_rub=Decimal(str(metadata["price"])), payment_id=payment_id, description=_description(metadata),
        )
        if not pay_url:
            await callback.message.edit_text("❌ Не удалось создать ссылку Platega. Попробуйте позже.")
            await state.clear()
            return
        database.patch_pending_metadata(payment_id, {"platega_transaction_id": txid})
        await callback.message.edit_text(
            "Нажмите на кнопку ниже для оплаты:",
            reply_markup=keyboards.create_platega_payment_keyboard(pay_url, payment_id)
        )
        await state.clear()

    @user_router.callback_query(_pay("rollypay"))
    async def ltegb_pay_rollypay_handler(callback: types.CallbackQuery, state: FSMContext):
        metadata = await _checkout(callback, state, "RollyPay")
        if not metadata:
            return
        if not _rollypay_is_enabled():
            await callback.message.edit_text("❌ Оплата по СБП временно недоступна.")
            await state.clear()
            return
        if not await _save_pending(callback, state, metadata):
            return
        payment_id = metadata["payment_id"]
        pay_url, provider_id = await _create_rollypay_payment_link(
            amount_rub=Decimal(str(metadata["price"])), payment_id=payment_id, description=_description(metadata),
            customer_id=str(metadata["user_id"]),
        )
        if not pay_url:
            await callback.message.edit_text("❌ Не удалось создать ссылку. Попробуйте позже.")
            await state.clear()
            return
        database.patch_pending_metadata(payment_id, {"rollypay_payment_id": provider_id})
        await callback.message.edit_text(
            "Нажмите на кнопку ниже для оплаты:",
            reply_markup=keyboards.create_rollypay_payment_keyboard(pay_url, payment_id)
        )
        await state.clear()

    @user_router.callback_query(_pay("heleket", "cryptobot"))
    async def addon_pay_crypto_handler(callback: types.CallbackQuery, state: FSMContext):
        cryptobot = callback.data.partition(":")[0].endswith("_cryptobot")
        metadata = await _checkout(callback, state, "CryptoBot" if cryptobot else "Heleket")
        if not metadata:
            return
        invoice = {
            "user_id": metadata["user_id"],
            "months": 0,
            "host_name": metadata.get("host_name") or "",
            "state_data": metadata,
        }
        try:
            if cryptobot:
                result = await _create_cryptobot_invoice(price_rub=metadata["price"], **invoice)
                markup = keyboards.create_cryptobot_payment_keyboard(*result) if result else None
            else:
                url = await _create_heleket_payment_request(price=metadata["price"], **invoice)
                markup = keyboards.create_payment_keyboard(url) if url else None
        except Exception:
            logger.exception("Не удалось создать счёт %s", metadata["payment_method"])
            markup = None
        if not markup:
            await callback.message.answer("❌ Не удалось создать счёт. Попробуйте другой способ оплаты.")
            return
        await callback.message.edit_text("Нажмите на кнопку ниже для оплаты:", reply_markup=markup)
        await state.clear()

    @user_router.callback_query(_pay("yoomoney"))
    async def ltegb_pay_yoomoney_handler(callback: types.CallbackQuery, state: FSMContext):
        metadata = await _checkout(callback, state, "YooMoney")
        if not metadata:
            return
        price = Decimal(str(metadata["price"]))
        wallet = get_setting("yoomoney_wallet")
        secret = get_setting("yoomoney_secret")
        if not wallet or not secret or price <= 0:
            await callback.message.edit_text("❌ YooMoney временно недоступен.")
            await state.clear()
            return
        w = (wallet or "").strip()
        if not (w.isdigit() and len(w) >= 11):
            await callback.message.edit_text("❌ Некорректный номер кошелька YooMoney.")
            await state.clear()
            return
        if price < Decimal("1.00"):
            await callback.message.edit_text("❌ Минимальная сумма перевода YooMoney — 1 RUB.")
            await state.clear()
            return
        payment_id = metadata["payment_id"]
        if not await _save_pending(callback, state, metadata):
            return
        pay_url = _build_yoomoney_link(wallet, price, payment_id)
        await callback.message.edit_text(
            "Нажмите на кнопку ниже для оплаты:",
            reply_markup=keyboards.create_yoomoney_payment_keyboard(pay_url, payment_id)
        )
        await state.clear()

    @user_router.callback_query(_pay("stars"))
    async def ltegb_pay_stars_handler(callback: types.CallbackQuery, state: FSMContext):
        metadata = await _checkout(callback, state, "Telegram Stars")
        if not metadata:
            return
        price = Decimal(str(metadata["price"]))
        try:
            stars_ratio = Decimal(get_setting("stars_per_rub") or '0')
        except Exception:
            stars_ratio = Decimal('0')
        if stars_ratio <= 0:
            await callback.message.edit_text("❌ Оплата в Stars временно недоступна.")
            await state.clear()
            return
        stars_amount = int((price * stars_ratio).quantize(Decimal('1'), rounding=ROUND_HALF_UP)) or 1
        title = "Докупка устройств" if metadata["action"] == "device_topup" else "Докупка LTE"
        if metadata["action"] == "device_topup":
            metadata["payment_id"] = f"device:{metadata['payment_id']}"
            metadata["stars_amount"] = stars_amount
        if not await _save_pending(callback, state, metadata):
            return
        try:
            await callback.message.answer_invoice(
                title=title,
                description=_description(metadata),
                prices=[LabeledPrice(label=title, amount=stars_amount)],
                payload=metadata["payment_id"],
                currency="XTR",
            )
            await state.clear()
        except Exception as e:
            logger.error(f"Failed to create Stars invoice: {e}")
            await callback.message.edit_text("❌ Не удалось создать счёт в Stars.")
            await state.clear()
