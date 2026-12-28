"""Докупка LTE-трафика и устройств: отдельные расчёты, общие способы оплаты."""


# Импорт значением, а не через _link_namespace(): эти имена нужны уже в
# момент импорта — в декораторах маршрутов, аннотациях и значениях по
# умолчанию, то есть раньше, чем пакет успевает связать пространства имён.
# Модули-владельцы маршрутов не регистрируют, поэтому их ранний импорт
# порядок маршрутов не сдвигает.
from shop_bot.webapp.web_router._app import app
from shop_bot.webapp.web_router.models import (
    CreateDeviceTopUpPaymentRequest,
    CreateLteTopUpPaymentRequest,
)


from fastapi import Request
from shop_bot.data_manager import device_quota
from shop_bot.data_manager.remnawave_repository import get_setting
from shop_bot.webapp.site_settings import payment_return_url
import uuid
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from shop_bot.data_manager.remnawave_repository import (
    create_payload_pending,
    deduct_from_balance,
    deduct_from_referral_balance,
    get_key_by_id,
)
from shop_bot.data_manager.database import (
    get_lte_packages_for_plan,
    get_traffic_package_by_id,
    lte_package_applies_to_plan,
)
from decimal import Decimal, ROUND_HALF_UP

from shop_bot.modules.platega_api import PlategaAPI
from shop_bot.modules.heleket_api import create_heleket_payment_request
from shop_bot.bot.keyboards import (
    create_payment_keyboard,
    create_cryptobot_payment_keyboard,
    create_yoomoney_payment_keyboard,
)
from shop_bot.bot.handlers import create_cryptobot_api_invoice, process_successful_payment
from yookassa import Configuration as YookassaConfiguration, Payment as YookassaPayment


def _lte_topup_quote(user_id: int, req: CreateLteTopUpPaymentRequest) -> tuple[dict, str]:
    key, plan = _owned_lte_key_and_plan(user_id, req.key_id)
    if not key or not plan:
        raise ValueError("Для тарифа этого ключа не настроена докупка LTE.")

    package = get_traffic_package_by_id(req.package_id)
    # У тарифа со своим списком пакеты хоста купить нельзя, даже зная их package_id.
    visible_ids = {int(p["package_id"]) for p in get_lte_packages_for_plan(plan, only_active=True)}
    if (
        not package
        or not lte_package_applies_to_plan(package, plan)
        or str(package.get("pool") or "main").strip().lower() != "lte"
        or int(package.get("is_active") if package.get("is_active") is not None else 1) != 1
        or int(package["package_id"]) not in visible_ids
    ):
        raise ValueError("Пакет не найден")

    try:
        price = float(package.get("price") or 0)
    except (TypeError, ValueError):
        price = 0.0
    if price <= 0:
        raise ValueError("Некорректная цена пакета.")

    size_gb = float(package.get("size_gb") or 0)
    lte_label = _lte_card_state(key).get("lte_label") or "LTE"
    metadata = {
        "user_id": user_id,
        "price": price,
        "action": "lte_gb_topup",
        "key_id": int(key["key_id"]),
        "package_id": int(package["package_id"]),
        "size_gb": size_gb,
        "host_name": key.get("host_name"),
        # Тариф ключа: у пакета хоста собственный plan_id равен 0.
        "plan_id": int(plan["plan_id"]),
    }
    return metadata, f"Докупка {_format_gb_amount(size_gb)} ГБ {lte_label}-трафика"


@app.get("/api/lte-packages")
async def api_lte_packages(request: Request, key_id: int):
    """Пакеты докупки LTE для ключа владельца. Цена/размер только с сервера."""
    user = _require_authenticated_user(request)
    if not user:
        return _unauthorized()
    user_id = int(user["telegram_id"])
    key, plan = _owned_lte_key_and_plan(user_id, key_id)
    if not key or not plan:
        return {"ok": False, "error": "Для тарифа этого ключа не настроена докупка LTE."}

    packages = get_lte_packages_for_plan(plan, only_active=True)
    if not packages:
        return {"ok": False, "error": "Пакеты докупки LTE для этого тарифа пока не настроены. Обратитесь к администратору."}

    lte = _lte_card_state(key)
    items = []
    for pkg in packages:
        size_gb = float(pkg.get("size_gb") or 0)
        price = float(pkg.get("price") or 0)
        items.append({
            "package_id": int(pkg["package_id"]),
            "size_gb": size_gb,
            "size_txt": _format_gb_amount(size_gb),
            "price": price,
        })
    return {
        "ok": True,
        "key_id": int(key["key_id"]),
        "lte_info": lte.get("lte_info") or "",
        "lte_label": lte.get("lte_label") or "LTE",
        "packages": items,
    }


@app.get("/api/device-packages")
async def api_device_packages(request: Request, key_id: int):
    user = _require_authenticated_user(request)
    if not user:
        return _unauthorized()
    key = get_key_by_id(key_id)
    if not key or int(key.get("user_id") or 0) != int(user["telegram_id"]):
        return {"ok": False, "error": "Ключ не найден."}
    card = device_quota.card(key)
    if not card["packages"]:
        return {"ok": False, "error": "Для этого ключа докупка устройств недоступна."}
    return {"ok": True, "key_id": key_id, "total": card["total"], "packages": card["packages"]}


@app.post("/api/create-device-topup-payment")
async def api_create_device_topup_payment(req: CreateDeviceTopUpPaymentRequest, request: Request):
    return await _create_package_payment(req, request)


@app.post("/api/create-lte-topup-payment")
async def api_create_lte_topup_payment(req: CreateLteTopUpPaymentRequest, request: Request):
    return await _create_package_payment(req, request)


async def _create_package_payment(
    req: CreateLteTopUpPaymentRequest | CreateDeviceTopUpPaymentRequest, request: Request,
):
    """Тип докупки задаёт маршрут. Все метаданные и сумма берутся с сервера."""
    try:
        user = _require_authenticated_user(
            request, token=req.token, init_data=req.init_data
        )
        if not user:
            return _unauthorized()
        user_id = int(user["telegram_id"])

        method_id = (req.payment_method or "").strip()
        method_error = _telegram_only_method_error(method_id, user, req.init_data)
        if method_error:
            return method_error

        try:
            if isinstance(req, CreateDeviceTopUpPaymentRequest):
                quote = device_quota.quote(user_id, req.key_id, req.package_id)
                if (
                    req.price != quote["price"]
                    or req.devices != quote["devices"]
                    or req.until != quote["until"]
                    or req.expires_at != quote["expires_at"]
                ):
                    return {
                        "ok": False, "requote": True,
                        "error": "Условия докупки изменились. Выберите пакет заново.",
                    }
                title = "Докупка устройств"
                description = f"{title}: +{quote['devices']} до {quote['until']}"
            else:
                quote, description = _lte_topup_quote(user_id, req)
                title = "Докупка LTE"
        except ValueError as e:
            return {"ok": False, "error": str(e)}

        price = quote["price"]
        bot_username = get_setting("telegram_bot_username") or ""
        return_url = payment_return_url(
            f"https://t.me/{bot_username}" if bot_username else "https://t.me", "keys"
        )

        if method_id in ("pay_balance", "pay_referral_balance"):
            referral = method_id == "pay_referral_balance"
            method = "ReferralBalance" if referral else "Balance"
            deduct = deduct_from_referral_balance if referral else deduct_from_balance
            pid = f"{method_id.removeprefix('pay_')}:{user_id}:{uuid.uuid4()}"
            meta = {**quote, "payment_method": method, "payment_id": pid}
            token = get_setting("telegram_bot_token")
            if not token:
                return {"ok": False, "error": "Бот не настроен (нет токена)"}
            bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
            try:
                if not deduct(user_id, price):
                    error = "Недостаточно средств на реферальном балансе" if referral else "Недостаточно средств"
                    return {"ok": False, "error": error}
                try:
                    fulfilled = await process_successful_payment(bot, meta)
                except Exception as e:
                    _rollback_internal_payment(
                        payment_id=pid, user_id=user_id, amount=price,
                        payment_method=method, plan_id=quote["plan_id"], reason=e,
                    )
                    wallet = "реферальный баланс" if referral else "баланс"
                    return {"ok": False, "error": f"Не удалось применить докупку, средства возвращены на {wallet}"}
            finally:
                await bot.session.close()
            if quote["action"] == "device_topup" and fulfilled is False:
                # Лимит мог измениться до потери ответа панели. Сверку и возврат
                # выполняет обработчик выдачи. У LTE успех может вернуть None.
                return {
                    "ok": False, "unconfirmed": True,
                    "error": "Не удалось подтвердить увеличение лимита. Проверьте баланс и карточку ключа или обратитесь в поддержку.",
                }
            message = "Оплачено с реферального баланса!" if referral else "Оплачено с баланса!"
            result = {"ok": True, "message": message, "paid": True}
            if quote["action"] == "device_topup":
                result["payment_id"] = pid
            return result

        if method_id == "pay_yookassa":
            shop_id, secret = get_setting("yookassa_shop_id"), get_setting("yookassa_secret_key")
            if not shop_id or not secret:
                return {"ok": False, "error": "YooKassa не настроена"}
            YookassaConfiguration.account_id = shop_id
            YookassaConfiguration.secret_key = secret
            pid = str(uuid.uuid4())
            meta = {**quote, "payment_method": "YooKassa", "payment_id": pid}
            pending_err = _create_payload_pending_or_error(pid, user_id, price, meta)
            if pending_err:
                return pending_err
            price_str = f"{price:.2f}"
            payload = {
                "amount": {"value": price_str, "currency": "RUB"},
                "confirmation": {"type": "redirect", "return_url": return_url},
                "capture": True,
                "description": description,
                "metadata": {"payment_id": pid},
            }
            receipt = _yookassa_receipt(description, price_str)
            if receipt:
                payload["receipt"] = receipt
            try:
                pay_obj = YookassaPayment.create(payload, pid)
                pay_url = pay_obj.confirmation.confirmation_url
                try:
                    provider_payment_id = getattr(pay_obj, "id", None)
                    if provider_payment_id:
                        meta2 = dict(meta)
                        meta2["yookassa_payment_id"] = str(provider_payment_id)
                        create_payload_pending(pid, user_id, price, meta2)
                except Exception as e:
                    logger.warning("YooKassa %s: failed to store provider id for %s: %s", quote["action"], pid, e)
                kb = create_payment_keyboard(pay_url)
                await _send_telegram_message(
                    user_id,
                    f"<b>{title} через ЮKassa</b>\n\n{description}\nСумма: <b>{price:.2f} RUB</b>",
                    kb,
                )
                return {"ok": True, "payment_url": pay_url, "payment_id": pid, "message": "Счёт создан"}
            except Exception as e:
                logger.error("YooKassa %s error: %s", quote["action"], e)
                return {"ok": False, "error": "Ошибка YooKassa. Попробуйте позже"}

        if method_id == "pay_platega":
            mid, key_secret = get_setting("platega_merchant_id"), get_setting("platega_secret")
            if not mid or not key_secret:
                return {"ok": False, "error": "Platega не настроена"}
            pid = str(uuid.uuid4())
            meta = {**quote, "payment_method": "Platega", "payment_id": pid}
            pending_err = _create_payload_pending_or_error(pid, user_id, price, meta)
            if pending_err:
                return pending_err
            try:
                platega = _platega_api() or PlategaAPI(mid, key_secret)
                url, txid = await platega.create_payment(
                    price, description, pid, return_url, return_url, _platega_method_code_from_settings(),
                )
                if url:
                    _store_platega_transaction_id(pid, user_id, price, meta, txid)
                    kb = create_payment_keyboard(url)
                    await _send_telegram_message(
                        user_id,
                        f"<b>{title} через Platega</b>\n\n{description}\nСумма: <b>{price:.2f} RUB</b>",
                        kb,
                    )
                    return {"ok": True, "payment_url": url, "payment_id": pid, "message": "Счёт создан"}
                return {"ok": False, "error": "Ошибка получения ссылки Platega"}
            except Exception as e:
                logger.error(f"Platega error: {e}")
                return {"ok": False, "error": "Ошибка Platega. Попробуйте позже"}

        if method_id == "pay_rollypay":
            if not _rollypay_is_enabled():
                return {"ok": False, "error": "RollyPay не настроена"}
            pid = str(uuid.uuid4())
            meta = {**quote, "payment_method": "RollyPay", "payment_id": pid}
            pending_err = _create_payload_pending_or_error(pid, user_id, price, meta)
            if pending_err:
                return pending_err
            try:
                rollypay = _rollypay_api()
                if not rollypay:
                    return {"ok": False, "error": "RollyPay не настроена"}
                url, provider_id = await rollypay.create_payment(
                    price, description, pid, return_url, return_url,
                    payment_method=(get_setting("rollypay_payment_method") or ""),
                    customer_id=str(user_id),
                )
                if url:
                    _store_rollypay_payment_id(pid, user_id, price, meta, provider_id)
                    kb = create_payment_keyboard(url)
                    await _send_telegram_message(
                        user_id,
                        f"<b>{title} по СБП</b>\n\n{description}\nСумма: <b>{price:.2f} RUB</b>",
                        kb,
                    )
                    return {"ok": True, "payment_url": url, "payment_id": pid, "message": "Счёт создан"}
                return {"ok": False, "error": "Ошибка получения ссылки RollyPay"}
            except Exception as e:
                logger.error("RollyPay %s error: %s", quote["action"], e, exc_info=True)
                return {"ok": False, "error": "Ошибка получения ссылки RollyPay"}

        if method_id == "pay_cryptobot":
            if not get_setting("cryptobot_token"):
                return {"ok": False, "error": "CryptoBot не настроен"}
            pid = str(uuid.uuid4())
            meta = {**quote, "payment_method": "CryptoBot", "payment_id": pid}
            pending_err = _create_payload_pending_or_error(pid, user_id, price, meta)
            if pending_err:
                return pending_err
            try:
                res = await create_cryptobot_api_invoice(amount=price, payload_str=pid)
                if res:
                    kb = create_cryptobot_payment_keyboard(res[0], res[1])
                    await _send_telegram_message(
                        user_id,
                        f"<b>{title} через CryptoBot</b>\n\n{description}\nСумма: <b>{price:.2f} RUB</b>",
                        kb,
                    )
                    return {"ok": True, "payment_url": res[0], "payment_id": pid, "message": "Счёт создан"}
                return {"ok": False, "error": "Ошибка API CryptoBot"}
            except Exception as e:
                logger.error(f"CryptoBot error: {e}")
                return {"ok": False, "error": "Ошибка CryptoBot. Попробуйте позже"}

        if method_id == "pay_heleket":
            if not ((get_setting("heleket_merchant_id") or "") and (get_setting("heleket_api_key") or "")):
                return {"ok": False, "error": "Heleket не настроен"}
            pid = str(uuid.uuid4())
            meta = {**quote, "payment_method": "Heleket", "payment_id": pid}
            pending_err = _create_payload_pending_or_error(pid, user_id, price, meta)
            if pending_err:
                return pending_err
            try:
                result = await create_heleket_payment_request(
                    amount=price, currency="RUB", description=description, order_id=pid,
                    return_url=return_url, user_id=user_id, email=user.get("email") or "no-email",
                )
                if result and result.get("payment_url"):
                    pay_url = result["payment_url"]
                    kb = create_payment_keyboard(pay_url)
                    await _send_telegram_message(
                        user_id,
                        f"<b>{title} через Crypto (Heleket)</b>\n\n{description}\nСумма: <b>{price:.2f} RUB</b>",
                        kb,
                    )
                    return {"ok": True, "payment_url": pay_url, "payment_id": pid, "message": "Счёт создан"}
                return {"ok": False, "error": "Ошибка создания платежа Heleket"}
            except Exception as e:
                logger.error("Heleket %s error: %s", quote["action"], e)
                return {"ok": False, "error": "Ошибка Heleket. Попробуйте позже"}

        if method_id == "pay_yoomoney":
            if (get_setting("yoomoney_enabled") or "false").strip().lower() != "true":
                return {"ok": False, "error": "YooMoney недоступен"}
            wallet = (get_setting("yoomoney_wallet") or "").strip()
            secret = (get_setting("yoomoney_secret") or "").strip()
            if not wallet or not secret:
                return {"ok": False, "error": "YooMoney не настроен"}
            pid = str(uuid.uuid4())
            meta = {**quote, "payment_method": "YooMoney", "payment_id": pid}
            pending_err = _create_payload_pending_or_error(pid, user_id, price, meta)
            if pending_err:
                return pending_err
            link = _build_yoomoney_link(wallet, Decimal(str(price)), pid, description)
            kb = create_yoomoney_payment_keyboard(link, pid)
            await _send_telegram_message(
                user_id,
                f"<b>{title} через YooMoney</b>\n\n{description}\nСумма: <b>{price:.2f} RUB</b>",
                kb,
            )
            return {"ok": True, "payment_url": link, "payment_id": pid, "message": "Счёт создан"}

        if method_id == "pay_tonconnect":
            return {"ok": False, "error": "TON Connect пока недоступен через WebApp"}

        if method_id == "pay_stars":
            try:
                stars_ratio = Decimal(str(get_setting("stars_per_rub") or "0"))
            except Exception:
                stars_ratio = Decimal("0")
            if (get_setting("stars_enabled") or "false").strip().lower() != "true" or stars_ratio <= 0:
                return {"ok": False, "error": "Stars отключены"}
            stars_amount = int((Decimal(str(price)) * stars_ratio).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            if stars_amount <= 0:
                stars_amount = 1
            pid = str(uuid.uuid4())
            if quote["action"] == "device_topup":
                # Тот же pre_checkout в боте перепроверяет владельца, цену, сумму Stars и срок.
                pid = f"device:{pid}"
                quote["stars_amount"] = stars_amount
            meta = {**quote, "payment_method": "Telegram Stars", "payment_id": pid}
            pending_err = _create_payload_pending_or_error(pid, user_id, price, meta)
            if pending_err:
                return pending_err
            sent = await _send_invoice_stars(user_id, title, description, pid, stars_amount)
            if not sent and quote["action"] == "device_topup":
                return {"ok": False, "error": "Не удалось отправить счёт в Telegram."}
            return {
                "ok": True,
                "message": "Счёт Stars отправлен в бот",
                "payment_id": pid,
                "payment_url": f"tg://resolve?domain={bot_username}" if bot_username else None,
                "stars": True,
            }

        return {"ok": False, "error": "Метод не поддерживается"}
    except Exception as e:
        logger.exception("API Create package topup error: %s", e)
        return {"ok": False, "error": "Не удалось выполнить запрос"}


# __all__ — имена, которые пакет раскладывает по остальным модулям, чтобы
# обращение по имени внутри функций разрешалось как до разделения
# (см. __init__.py). Значение берётся из текущей привязки модуля, поэтому
# затенение импортом воспроизводится само.
__all__ = [
    "api_device_packages",
    "api_create_device_topup_payment",
    "api_lte_packages",
    "api_create_lte_topup_payment",
]
