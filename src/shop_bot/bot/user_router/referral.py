"""Реферальная программа: статистика, реквизиты выплат и заявки на вывод.
"""

import uuid
import json
from asyncio import to_thread
from datetime import datetime, timedelta, timezone
from functools import wraps
from html import escape as html_escape
from math import isfinite
from ..callback_safety import (
    fast_callback_answer,
    catch_callback_errors,
)
from aiogram import (
    Router,
    F,
    types,
)
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from shop_bot.data_manager import referral_tiers as tiers
from shop_bot.data_manager.remnawave_repository import (
    add_to_balance,
    get_setting,
    get_balance,
    add_to_referral_balance,
    deduct_from_referral_balance,
    get_referral_balance,
    list_referral_payout_methods,
    add_referral_payout_method,
    delete_referral_payout_method,
    get_referral_payout_method,
    create_referral_withdrawal_request,
    list_referral_withdrawal_requests,
    log_transaction,
)
from shop_bot.data_manager import remnawave_repository as rw_repo

__all__: list[str] = []

_MSK = timezone(timedelta(hours=3))
_DISABLED = "Реферальная программа временно недоступна."
_PAGE_SIZE = 10


def _private_chat(handler):
    """Не выводить данные участника и реквизиты в общие чаты."""
    @wraps(handler)
    async def checked(event, *args, **kwargs):
        is_callback = isinstance(event, types.CallbackQuery)
        message = event.message if is_callback else event
        if message and message.chat.id == event.from_user.id:
            return await handler(event, *args, **kwargs)
        reason = "Откройте раздел в личном чате с ботом."
        if is_callback:
            await event.answer(reason, show_alert=True)
        else:
            await event.answer(reason)

    return checked


def _date_msk(value: str, *, date_only: bool = False) -> str:
    try:
        date = datetime.fromisoformat(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return date.astimezone(_MSK).strftime("%d.%m.%Y" if date_only else "%d.%m.%Y %H:%M МСК")
    except (TypeError, ValueError):
        return "—"


def _level_title(level: dict) -> str:
    return html_escape(f"{level['emoji']} {level['name']}".strip())


def _active_label(count: int) -> str:
    singular = count % 10 == 1 and count % 100 != 11
    return f"{count} активный участник" if singular else f"{count} активных участников"


def _tier_status(info: dict) -> list[str]:
    lines = [f"Ваш уровень: <b>{_level_title(info['level'])}</b>"]
    if info["grace_until"]:
        lines.append(
            f"Уровень сохранён до {_date_msk(info['grace_until'])}. "
            f"Порог для сохранения — {_active_label(info['level']['threshold'])}."
        )
    following = info["next_level"]
    if following:
        target = following["threshold"]
        active = info["active_count"]
        filled = min(10, 10 * active // target)
        lines.append(f"<code>{'█' * filled}{'░' * (10 - filled)}</code> {active}/{target}")
        lines.append(
            f"До уровня {_level_title(following)} ({following['percentage']:g}%): "
            f"ещё {_active_label(max(0, target - active))}."
        )
    else:
        lines.append("Вы на максимальном уровне.")
    return lines


def _history_entry(item: dict) -> str:
    kind = {"purchase": "Покупка", "start": "Регистрация", "topup": "Пополнение баланса"}.get(
        item["kind"], "Бонус"
    )
    details = [kind]
    if item["base_amount"] is not None:
        details.append(f"{item['base_amount']:.2f} ₽")
    if item["percentage"] is not None:
        details.append(f"{item['percentage']:g}%")
    if item["level_name"]:
        details.append(html_escape(item["level_name"]))
    return (
        f"{_date_msk(item['created_at'])} · <b>{item['amount']:+.2f} ₽</b>\n"
        + " · ".join(details)
    )


def _page_keyboard(section: str, page: int = 1, has_more: bool = False) -> types.InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if page > 1:
        builder.button(text="← Предыдущая", callback_data=f"{section}:{page - 1}")
    if has_more:
        builder.button(text="Следующая →", callback_data=f"{section}:{page + 1}")
    builder.adjust(2)
    builder.row(types.InlineKeyboardButton(text="⬅️ К программе", callback_data="show_referral_program"))
    builder.row(types.InlineKeyboardButton(text="🏠 Главное меню", callback_data="back_to_main_menu"))
    return builder.as_markup()


def register_referral(user_router: Router) -> None:
    """Регистрирует хендлеры блока в порядке исходного файла."""

    @user_router.callback_query(F.data == "show_referral_program")
    @registration_required
    @_private_chat
    async def referral_program_handler(callback: types.CallbackQuery):
        user_id = callback.from_user.id
        await callback.answer()
        info = await to_thread(tiers.summary, user_id)
        available_ref_balance = info["available"]
        withdraw_enabled = _ref_withdraw_enabled()
        min_withdraw = _ref_float_setting("minimum_withdrawal", 100.0)
        can_withdraw_now = withdraw_enabled and available_ref_balance >= min_withdraw

        # Как и в веб-кабинете, уже заработанными средствами можно распоряжаться.
        if not info["enabled"]:
            await callback.message.edit_text(
                f"{_DISABLED}\n\n💼 Реферальный баланс: <b>{available_ref_balance:.2f} ₽</b>",
                reply_markup=_kb_my_balance(withdraw_enabled, can_withdraw_now, back_to_menu=True),
            )
            return

        bot_username = (await callback.bot.get_me()).username
        webapp_link, referral_link = _build_referral_links(user_id, bot_username)
        tiered = info["mode"] == "tiered"
        text_lines = [
            "👥 <b>Реферальная программа</b>",
            "",
        ]
        if referral_link:
            text_lines.append(f"<b>Ссылка в Telegram:</b>\n<code>{html_escape(referral_link)}</code>")
            text_lines.append("")
        if webapp_link:
            text_lines.append(f"<b>Ссылка на сайт:</b>\n<code>{html_escape(webapp_link)}</code>")
            text_lines.append("")
        if tiered:
            text_lines.extend(_tier_status(info))
        reward = (get_setting("referral_reward_type") or "").strip() if info["mode"] == "legacy" else ""
        if reward == "fixed_purchase":
            bonus = f"{_ref_float_setting('fixed_referral_bonus_amount', 50):g} ₽ за покупку"
        elif reward == "fixed_start_referrer":
            bonus = f"{_ref_float_setting('referral_on_start_referrer_amount', 20):g} ₽ за регистрацию"
        else:
            personal = " (персональная ставка)" if tiered and info["override"] is not None else ""
            bonus = f"{info['percentage']:g}% от покупок{personal}"
        text_lines.append(f"🎁 <b>Ваш бонус:</b> {bonus}")
        if info["mode"] == "legacy" and _ref_is_true("enable_referral_days_bonus", default=True):
            text_lines.append("+1 день подписки за активацию пробного периода другом.")
        text_lines.extend(["", f"👥 Приглашено: <b>{info['total_count']}</b>"])
        if tiered:
            text_lines.extend([
                f"С активной оплаченной подпиской: <b>{info['active_count']}</b>",
                f"Неактивных: <b>{max(0, info['total_count'] - info['active_count'])}</b>",
                f"Начислено за месяц: {info['earned_month']:.2f} ₽",
                f"Выведено: {info['withdrawn']:.2f} ₽",
            ])
        text_lines.extend([
            f"Начислено всего: {info['earned']:.2f} ₽",
            f"💼 <b>Реферальный баланс: {available_ref_balance:.2f} ₽</b>",
        ])
        if withdraw_enabled:
            text_lines.append(f"<b>ℹ️ Минимальная сумма для вывода:</b> {min_withdraw:.0f} ₽")
        text = "\n".join(text_lines)

        share_text = _referral_share_text()

        builder = InlineKeyboardBuilder()
        if referral_link:
            share_tg = _telegram_share_url(referral_link, share_text)
            builder.button(
                text="📩 Поделиться (Telegram)" if webapp_link else "📩 Поделиться",
                url=share_tg,
            )
        if webapp_link:
            share_web = _telegram_share_url(webapp_link, share_text)
            builder.button(text="🌐 Поделиться (сайт)", url=share_web)
        if tiered:
            builder.button(text="📈 Уровни и условия", callback_data="referral_levels:1")
            builder.button(text="👥 Мои приглашённые", callback_data="referral_invitees:1")
            builder.button(text="🧮 История начислений", callback_data="referral_history:1")
        builder.button(text="🏆 Рейтинг", callback_data="show_referral_top")
        builder.button(text="🔄 Перевести на баланс", callback_data="referral_transfer_start")
        if can_withdraw_now:
            builder.button(text="💸 Вывести", callback_data="referral_withdraw_start")
        if withdraw_enabled:
            builder.button(text="🧾 Способы получения", callback_data="referral_payout_methods")
            builder.button(text="📋 Запросы на вывод", callback_data="referral_withdraw_requests")
        builder.button(text="⬅️ Назад", callback_data="back_to_main_menu")
        builder.adjust(1)
        await callback.message.edit_text(
            text, reply_markup=builder.as_markup(), disable_web_page_preview=True
        )


    @user_router.callback_query(F.data.regexp(r"^referral_levels:[1-9][0-9]{0,8}$"))
    @registration_required
    @_private_chat
    async def referral_levels(callback: types.CallbackQuery):
        info = await to_thread(tiers.summary, callback.from_user.id)
        if not info["enabled"] or info["mode"] != "tiered":
            await callback.answer("Уровни сейчас недоступны.", show_alert=True)
            return
        await callback.answer()
        levels = info["levels"]
        pages = max(1, (len(levels) + _PAGE_SIZE - 1) // _PAGE_SIZE)
        page = min(int(callback.data.split(":")[1]), pages)
        start = (page - 1) * _PAGE_SIZE
        lines = [f"📈 <b>Уровни программы · стр. {page}/{pages}</b>", "", *_tier_status(info)]
        lines.append(f"С активной оплаченной подпиской: {info['active_count']}")
        if info["override"] is not None:
            lines.append(f"Вместо ставки уровня действует персональная: {info['percentage']:g}%.")
        lines.append("\n<b>Уровень · активные приглашённые · ставка</b>")
        for level in levels[start:start + _PAGE_SIZE]:
            mark = "✓ " if level["id"] == info["level"]["id"] else ""
            lines.append(
                f"{mark}{_level_title(level)} · от {level['threshold']} · {level['percentage']:g}%"
            )
        await callback.message.edit_text(
            "\n".join(lines), reply_markup=_page_keyboard("referral_levels", page, page < pages)
        )

    @user_router.callback_query(F.data.regexp(r"^referral_(invitees|history):[1-9][0-9]{0,8}$"))
    @registration_required
    @_private_chat
    async def referral_page(callback: types.CallbackQuery):
        config = await to_thread(tiers.config)
        if not config["enabled"] or config["mode"] != "tiered":
            await callback.answer("Статистика сейчас недоступна.", show_alert=True)
            return
        await callback.answer()
        section, page = callback.data.split(":")
        user_id = callback.from_user.id
        if section == "referral_invitees":
            data = await to_thread(tiers.invitees, user_id, page=int(page), limit=_PAGE_SIZE)
            lines = [f"👥 <b>Мои приглашённые · стр. {data['page']}</b>", ""]
            for item in data["items"]:
                status = "🟢 активен" if item["active"] else "⚪ неактивен"
                date = _date_msk(item["registered_at"], date_only=True)
                lines.append(f"№ {item['number']} · {date} · {status}")
            if not data["items"]:
                lines.append("Приглашённых пока нет.")
        else:
            data = await to_thread(tiers.history, user_id, page=int(page), limit=_PAGE_SIZE)
            lines = [f"🧮 <b>История начислений · стр. {data['page']}</b>"]
            lines.extend("\n" + _history_entry(item) for item in data["items"])
            if not data["items"]:
                lines.append("\nНачислений пока нет.")
        await callback.message.edit_text(
            "\n".join(lines), reply_markup=_page_keyboard(section, data["page"], data["has_more"])
        )

    @user_router.callback_query(F.data == "show_referral_top")
    @registration_required
    @_private_chat
    async def referral_top_handler(callback: types.CallbackQuery):
        config = await to_thread(tiers.config)
        if not config["enabled"]:
            await callback.answer(_DISABLED, show_alert=True)
            return
        await callback.answer()
        ranking = await to_thread(tiers.ranking, callback.from_user.id)
        lines = ["🏆 <b>Рейтинг по активным приглашённым</b>", ""]
        if ranking["rank"] is not None:
            lines.append(f"Ваше место: <b>{ranking['rank']}</b> · Активных: {ranking['count']}")
        else:
            lines.append("Вы пока не участвуете в рейтинге.")
        lines.append("")
        if ranking["top"]:
            for index, row in enumerate(ranking["top"], 1):
                lines.append(f"{index}. {html_escape(row['name'])} — {row['count']}")
        else:
            lines.append("В рейтинге пока нет участников.")
        await callback.message.edit_text("\n".join(lines), reply_markup=_page_keyboard("show_referral_top"))


    # =============================
    # Referral balance / withdrawal
    # =============================

    def _ref_is_true(key: str, default: bool = False) -> bool:
        raw = str(get_setting(key) or ("true" if default else "false")).strip().lower()
        return raw in {"1", "true", "yes", "on", "y"}

    def _ref_float_setting(key: str, default: float) -> float:
        raw = str(get_setting(key) or str(default)).strip().replace(",", ".")
        try:
            return float(raw)
        except Exception:
            return float(default)

    def _ref_withdraw_enabled() -> bool:
        return _ref_is_true("referral_withdraw_enabled", False)

    def _ref_method_enabled(method_type: str) -> dict:
        return {
            "sbp": _ref_is_true("referral_withdraw_sbp_enabled", False),
            "card": _ref_is_true("referral_withdraw_card_enabled", False),
            "usdt_trc20": _ref_is_true("referral_withdraw_usdt_enabled", False),
        }.get(method_type, False)

    def _ref_sbp_banks() -> list[str]:
        raw = get_setting("referral_withdraw_sbp_banks") or ""
        return [b.strip() for b in raw.split(",") if b.strip()]

    _REF_METHOD_LABELS = {"sbp": "СБП", "card": "Номер карты", "usdt_trc20": "USDT TRC20"}

    def _ref_mask(item: dict) -> str:
        return rw_repo.mask_referral_requisite(item.get("requisite_value"), item.get("method_type"))

    def _kb_my_balance(
        withdraw_enabled: bool, can_withdraw_now: bool = False, *, back_to_menu: bool = False
    ) -> types.InlineKeyboardMarkup:
        b = InlineKeyboardBuilder()
        b.button(text="🔄 Перевести на баланс", callback_data="referral_transfer_start")
        if withdraw_enabled and can_withdraw_now:
            b.button(text="💸 Вывести", callback_data="referral_withdraw_start")
        if withdraw_enabled:
            b.button(text="🧾 Способы получения", callback_data="referral_payout_methods")
            b.button(text="📋 Запросы на вывод", callback_data="referral_withdraw_requests")
        b.button(text="⬅️ Назад", callback_data="back_to_main_menu" if back_to_menu else "show_referral_program")
        b.adjust(1)
        return b.as_markup()

    @user_router.callback_query(F.data == "referral_my_balance")
    async def referral_my_balance(callback: types.CallbackQuery, state: FSMContext):
        # Оставлено для обратной совместимости со старыми сообщениями/кнопками —
        # теперь баланс отображается прямо на экране "Реферальная программа".
        try:
            await state.clear()
        except Exception:
            pass
        await referral_program_handler(callback)

    _REF_STATUS_LABELS = {
        "new": "🕓 На рассмотрении",
        "processing": "⏳ В обработке",
        "paid": "✅ Выплачено",
        "rejected": "❌ Отклонено",
    }

    @user_router.callback_query(F.data == "referral_withdraw_requests")
    @catch_callback_errors
    @_private_chat
    async def referral_withdraw_requests(cb: types.CallbackQuery, state: FSMContext):
        try:
            await state.clear()
        except Exception:
            pass
        user_id = cb.from_user.id
        requests = list_referral_withdrawal_requests(user_id=user_id) or []
        lines = ["📋 <b>Запросы на вывод</b>", ""]
        if not requests:
            lines.append("У вас пока нет заявок на вывод средств.")
        else:
            for r in requests[:20]:
                status = _REF_STATUS_LABELS.get(r.get("status"), r.get("status"))
                amount = float(r.get("amount") or 0.0)
                label = _REF_METHOD_LABELS.get(r.get("method_type"), r.get("method_type"))
                masked = _ref_mask(r)
                extra = f" ({r.get('bank_name')})" if r.get("bank_name") else ""
                created = r.get("created_at") or ""
                lines.append(
                    f"• <b>{amount:.2f} ₽</b> — {label}{extra} •{masked}\n"
                    f"  Статус: {status}\n"
                    f"  Дата: {created}"
                )
                if r.get("status") == "rejected" and r.get("reject_reason"):
                    lines.append(f"  Причина: {html_escape(str(r.get('reject_reason')))}")
        b = InlineKeyboardBuilder()
        b.button(text="⬅️ Назад", callback_data="show_referral_program")
        b.adjust(1)
        await cb.message.edit_text("\n".join(lines), reply_markup=b.as_markup(), disable_web_page_preview=True)
        await fast_callback_answer(cb)


    @user_router.callback_query(F.data == "referral_transfer_start")
    @catch_callback_errors
    @_private_chat
    async def referral_transfer_start(cb: types.CallbackQuery, state: FSMContext):
        try:
            await state.clear()
        except Exception:
            pass
        user_id = cb.from_user.id
        balance = float(get_referral_balance(user_id) or 0.0)
        if balance <= 0:
            await cb.answer("На реферальном балансе нет средств.", show_alert=True)
            return
        b = InlineKeyboardBuilder()
        b.button(text="❌ Отмена", callback_data="referral_my_balance")
        b.adjust(1)
        await state.set_state(ReferralWithdraw.waiting_transfer_amount)
        await cb.message.edit_text(
            f"🔄 <b>Перевод на основной баланс</b>\n\nДоступно на реферальном балансе: <b>{balance:.2f} ₽</b>\n\n"
            f"Введите сумму для перевода (например: <code>{balance:.0f}</code>), "
            f"минимальная сумма не ограничена:",
            reply_markup=b.as_markup(),
        )
        await fast_callback_answer(cb)

    @user_router.message(ReferralWithdraw.waiting_transfer_amount)
    @registration_required
    @_private_chat
    async def referral_transfer_amount(message: types.Message, state: FSMContext):
        user_id = message.from_user.id
        raw = (message.text or "").replace(",", ".").strip()
        try:
            amount = float(raw)
        except Exception:
            await message.answer("Не понял сумму. Пришлите число, например 100.")
            return
        if not isfinite(amount) or amount <= 0:
            await message.answer("Сумма должна быть больше нуля.")
            return
        current = float(get_referral_balance(user_id) or 0.0)
        if amount > current:
            await message.answer(f"На реферальном балансе недостаточно средств. Доступно: {current:.2f} ₽.")
            return
        if not deduct_from_referral_balance(user_id, amount):
            await message.answer("❌ Не удалось списать средства с реферального баланса. Попробуйте позже.")
            return
        ok = add_to_balance(user_id, amount)
        if not ok:
            # Откатываем списание, если зачисление не удалось
            try:
                add_to_referral_balance(user_id, amount)
            except Exception:
                logger.error(f"Не удалось откатить перевод реферального баланса для {user_id} после неудачного зачисления.")
            await message.answer("❌ Не удалось зачислить средства на основной баланс. Попробуйте позже.")
            return
        try:
            log_username = message.from_user.username or f"@{user_id}"
            log_transaction(
                username=log_username,
                transaction_id=None,
                payment_id=str(uuid.uuid4()),
                user_id=user_id,
                status='paid',
                amount_rub=amount,
                amount_currency=None,
                currency_name=None,
                payment_method='ReferralTransfer',
                metadata=json.dumps({"action": "referral_transfer"})
            )
        except Exception as e:
            logger.warning(f"Не удалось залогировать перевод реферального баланса для {user_id}: {e}")
        try:
            await state.clear()
        except Exception:
            pass
        new_ref_balance = float(get_referral_balance(user_id) or 0.0)
        new_main_balance = float(get_balance(user_id) or 0.0)
        withdraw_enabled_now = _ref_withdraw_enabled()
        min_withdraw_now = _ref_float_setting("minimum_withdrawal", 100.0)
        await message.answer(
            f"✅ Переведено {amount:.2f} ₽ на основной баланс.\n\n"
            f"Реферальный баланс: {new_ref_balance:.2f} ₽\n"
            f"Основной баланс: {new_main_balance:.2f} ₽",
            reply_markup=_kb_my_balance(withdraw_enabled_now, new_ref_balance >= min_withdraw_now)
        )

    def _kb_payout_methods(items: list[dict], withdraw_enabled: bool) -> types.InlineKeyboardMarkup:
        b = InlineKeyboardBuilder()
        if withdraw_enabled:
            b.button(text="➕ Добавить способ", callback_data="referral_payout_method_add")
        for m in items[:20]:
            mid = int(m.get("id") or 0)
            if mid <= 0:
                continue
            label = _REF_METHOD_LABELS.get(m.get("method_type"), m.get("method_type"))
            masked = _ref_mask(m)
            extra = f" ({m.get('bank_name')})" if m.get("bank_name") else ""
            b.button(text=f"🗑 {label}{extra} •{masked}", callback_data=f"rpm_delete:{mid}")
        b.button(text="⬅️ Назад", callback_data="referral_my_balance")
        b.adjust(1)
        return b.as_markup()

    @user_router.callback_query(F.data == "referral_payout_methods")
    @catch_callback_errors
    @_private_chat
    async def referral_payout_methods(cb: types.CallbackQuery, state: FSMContext):
        try:
            await state.clear()
        except Exception:
            pass
        withdraw_enabled = _ref_withdraw_enabled()
        if not withdraw_enabled:
            await cb.answer("Вывод средств временно недоступен.", show_alert=True)
            return
        user_id = cb.from_user.id
        items = list_referral_payout_methods(user_id) or []
        lines = ["🧾 <b>Способы получения</b>", ""]
        if not items:
            lines.append("Пока нет сохранённых способов получения.\nНажмите «Добавить способ».")
        else:
            for i, m in enumerate(items, 1):
                label = _REF_METHOD_LABELS.get(m.get("method_type"), m.get("method_type"))
                masked = _ref_mask(m)
                extra = f" ({m.get('bank_name')})" if m.get("bank_name") else ""
                lines.append(f"{i}. {label}{extra}: <code>{masked}</code>")
        await cb.message.edit_text(
            "\n".join(lines), reply_markup=_kb_payout_methods(items, withdraw_enabled), disable_web_page_preview=True
        )
        await fast_callback_answer(cb)

    def _kb_method_types() -> types.InlineKeyboardMarkup:
        b = InlineKeyboardBuilder()
        if _ref_method_enabled("sbp"):
            b.button(text="🏦 СБП", callback_data="rpm_add_type:sbp")
        if _ref_method_enabled("card"):
            b.button(text="💳 Номер карты", callback_data="rpm_add_type:card")
        if _ref_method_enabled("usdt_trc20"):
            b.button(text="💵 USDT TRC20", callback_data="rpm_add_type:usdt_trc20")
        b.button(text="❌ Отмена", callback_data="referral_payout_methods")
        b.adjust(1)
        return b.as_markup()

    @user_router.callback_query(F.data == "referral_payout_method_add")
    @catch_callback_errors
    @_private_chat
    async def referral_payout_method_add(cb: types.CallbackQuery, state: FSMContext):
        if not _ref_withdraw_enabled():
            await cb.answer("Недоступно.", show_alert=True)
            return
        if not (_ref_method_enabled("sbp") or _ref_method_enabled("card") or _ref_method_enabled("usdt_trc20")):
            await cb.answer("Администратор пока не подключил ни одного способа получения.", show_alert=True)
            return
        await cb.message.edit_text(
            "Выберите способ получения:", reply_markup=_kb_method_types()
        )
        await fast_callback_answer(cb)

    def _kb_bank_choice(banks: list[str]) -> types.InlineKeyboardMarkup:
        b = InlineKeyboardBuilder()
        for i, bank in enumerate(banks[:30]):
            b.button(text=bank, callback_data=f"rpm_bank:{i}")
        b.button(text="❌ Отмена", callback_data="referral_payout_methods")
        b.adjust(2)
        return b.as_markup()

    @user_router.callback_query(F.data.startswith("rpm_add_type:"))
    @catch_callback_errors
    @_private_chat
    async def referral_payout_method_add_type(cb: types.CallbackQuery, state: FSMContext):
        method_type = (cb.data or "").split(":", 1)[1]
        if not _ref_method_enabled(method_type):
            await cb.answer("Этот способ временно недоступен.", show_alert=True)
            return
        await state.update_data(rpm_type=method_type)
        if method_type == "sbp":
            banks = _ref_sbp_banks()
            if not banks:
                await cb.answer("Список банков не настроен администратором.", show_alert=True)
                return
            await state.update_data(rpm_banks=banks)
            await state.set_state(ReferralWithdraw.waiting_method_bank)
            await cb.message.edit_text("🏦 Выберите банк:", reply_markup=_kb_bank_choice(banks))
        else:
            await state.set_state(ReferralWithdraw.waiting_method_value)
            prompt = "💳 Введите номер карты:" if method_type == "card" else "💵 Введите адрес кошелька USDT TRC20:"
            await cb.message.edit_text(prompt, reply_markup=_kb_payout_methods([], True))
        await fast_callback_answer(cb)

    @user_router.callback_query(F.data.startswith("rpm_bank:"), ReferralWithdraw.waiting_method_bank)
    @catch_callback_errors
    @_private_chat
    async def referral_payout_method_bank_choice(cb: types.CallbackQuery, state: FSMContext):
        data = await state.get_data()
        banks = data.get("rpm_banks") or []
        try:
            idx = int((cb.data or "").split(":", 1)[1])
            bank = banks[idx]
        except Exception:
            await cb.answer("Некорректный выбор.", show_alert=True)
            return
        await state.update_data(rpm_bank=bank)
        await state.set_state(ReferralWithdraw.waiting_method_value)
        await cb.message.edit_text(
            f"🏦 Банк: <b>{html_escape(bank)}</b>\n\nВведите номер телефона (СБП):",
        )
        await fast_callback_answer(cb)

    @user_router.message(ReferralWithdraw.waiting_method_value)
    @registration_required
    @_private_chat
    async def referral_payout_method_value(message: types.Message, state: FSMContext):
        data = await state.get_data()
        method_type = data.get("rpm_type")
        bank = data.get("rpm_bank")
        value = (message.text or "").strip()
        if not value:
            await message.answer("Значение не может быть пустым. Попробуйте снова.")
            return
        ok, msg, _new_id = add_referral_payout_method(message.from_user.id, method_type, value, bank_name=bank)
        await message.answer(("✅ " if ok else "❌ ") + msg)
        try:
            await state.clear()
        except Exception:
            pass
        items = list_referral_payout_methods(message.from_user.id) or []
        withdraw_enabled = _ref_withdraw_enabled()
        lines = ["🧾 <b>Способы получения</b>", ""]
        for i, m in enumerate(items, 1):
            label = _REF_METHOD_LABELS.get(m.get("method_type"), m.get("method_type"))
            masked = _ref_mask(m)
            extra = f" ({m.get('bank_name')})" if m.get("bank_name") else ""
            lines.append(f"{i}. {label}{extra}: <code>{masked}</code>")
        await message.answer("\n".join(lines), reply_markup=_kb_payout_methods(items, withdraw_enabled))

    @user_router.callback_query(F.data.startswith("rpm_delete:"))
    @catch_callback_errors
    @_private_chat
    async def referral_payout_method_delete(cb: types.CallbackQuery, state: FSMContext):
        try:
            mid = int((cb.data or "").split(":", 1)[1])
        except Exception:
            await cb.answer("Некорректные данные.", show_alert=True)
            return
        ok, msg = delete_referral_payout_method(mid, cb.from_user.id)
        await cb.answer(("✅ " if ok else "❌ ") + msg, show_alert=not ok)
        items = list_referral_payout_methods(cb.from_user.id) or []
        withdraw_enabled = _ref_withdraw_enabled()
        lines = ["🧾 <b>Способы получения</b>", ""]
        if not items:
            lines.append("Пока нет сохранённых способов получения.")
        else:
            for i, m in enumerate(items, 1):
                label = _REF_METHOD_LABELS.get(m.get("method_type"), m.get("method_type"))
                masked = _ref_mask(m)
                extra = f" ({m.get('bank_name')})" if m.get("bank_name") else ""
                lines.append(f"{i}. {label}{extra}: <code>{masked}</code>")
        await cb.message.edit_text(
            "\n".join(lines), reply_markup=_kb_payout_methods(items, withdraw_enabled), disable_web_page_preview=True
        )
        await fast_callback_answer(cb)

    @user_router.callback_query(F.data == "referral_withdraw_start")
    @catch_callback_errors
    @_private_chat
    async def referral_withdraw_start(cb: types.CallbackQuery, state: FSMContext):
        try:
            await state.clear()
        except Exception:
            pass
        if not _ref_withdraw_enabled():
            await cb.answer("Вывод средств временно недоступен.", show_alert=True)
            return
        user_id = cb.from_user.id
        balance = float(get_referral_balance(user_id) or 0.0)
        min_withdraw = _ref_float_setting("minimum_withdrawal", 100.0)
        if balance < min_withdraw:
            await cb.answer(
                f"Минимальная сумма для вывода {min_withdraw:.0f} ₽. У вас {balance:.2f} ₽.", show_alert=True
            )
            return
        items = [
            m for m in (list_referral_payout_methods(user_id) or [])
            if _ref_method_enabled((m.get("method_type") or "").strip().lower())
        ]
        if not items:
            await cb.message.edit_text(
                "🧾 Сначала добавьте способ получения средств.",
                reply_markup=_kb_payout_methods([], True),
            )
            await fast_callback_answer(cb)
            return
        b = InlineKeyboardBuilder()
        for m in items[:20]:
            mid = int(m.get("id") or 0)
            label = _REF_METHOD_LABELS.get(m.get("method_type"), m.get("method_type"))
            masked = _ref_mask(m)
            extra = f" ({m.get('bank_name')})" if m.get("bank_name") else ""
            b.button(text=f"{label}{extra} •{masked}", callback_data=f"rwd_method:{mid}")
        b.button(text="❌ Отмена", callback_data="referral_my_balance")
        b.adjust(1)
        await state.set_state(ReferralWithdraw.waiting_withdraw_choose_method)
        await cb.message.edit_text(
            f"💸 <b>Вывод средств</b>\n\nДоступно: <b>{balance:.2f} ₽</b>\n\nВыберите способ получения:",
            reply_markup=b.as_markup(),
        )
        await fast_callback_answer(cb)

    @user_router.callback_query(F.data.startswith("rwd_method:"), ReferralWithdraw.waiting_withdraw_choose_method)
    @catch_callback_errors
    @_private_chat
    async def referral_withdraw_choose_method(cb: types.CallbackQuery, state: FSMContext):
        try:
            mid = int((cb.data or "").split(":", 1)[1])
        except Exception:
            await cb.answer("Некорректные данные.", show_alert=True)
            return
        method = get_referral_payout_method(mid, cb.from_user.id)
        if not method:
            await cb.answer("Способ получения не найден.", show_alert=True)
            return
        balance = float(get_referral_balance(cb.from_user.id) or 0.0)
        min_withdraw = _ref_float_setting("minimum_withdrawal", 100.0)
        await state.update_data(rwd_method_id=mid)
        await state.set_state(ReferralWithdraw.waiting_withdraw_amount)
        b = InlineKeyboardBuilder()
        b.button(text="❌ Отмена", callback_data="referral_withdraw_start")
        b.adjust(1)
        await cb.message.edit_text(
            f"Доступно: <b>{balance:.2f} ₽</b>\nМинимум: <b>{min_withdraw:.0f} ₽</b>\n\n"
            f"Введите сумму для вывода числом (например: <code>{min_withdraw:.0f}</code>):",
            reply_markup=b.as_markup(),
        )
        await fast_callback_answer(cb)

    @user_router.message(ReferralWithdraw.waiting_withdraw_amount)
    @registration_required
    @_private_chat
    async def referral_withdraw_amount(message: types.Message, state: FSMContext):
        if not _ref_withdraw_enabled():
            await message.answer("Вывод средств временно недоступен.")
            try:
                await state.clear()
            except Exception:
                pass
            return
        data = await state.get_data()
        method_id = data.get("rwd_method_id")
        min_withdraw = _ref_float_setting("minimum_withdrawal", 100.0)
        raw = (message.text or "").replace(",", ".").strip()
        try:
            amount = float(raw)
        except Exception:
            await message.answer(f"Не понял сумму. Пришлите число, например {min_withdraw:.0f}.")
            return
        if not isfinite(amount) or amount < min_withdraw:
            await message.answer(f"Минимальная сумма для вывода: {min_withdraw:.0f} ₽.")
            return
        ok, msg, new_id = create_referral_withdrawal_request(message.from_user.id, amount, int(method_id))
        await message.answer(("✅ " if ok else "❌ ") + msg)
        if ok and new_id:
            method = get_referral_payout_method(int(method_id))
            admin_text = rw_repo.format_referral_withdrawal_admin_notice(
                request_id=new_id,
                user_id=message.from_user.id,
                username=message.from_user.username,
                amount=amount,
                method_type=(method or {}).get("method_type"),
                bank_name=(method or {}).get("bank_name"),
                requisite_value=(method or {}).get("requisite_value"),
            )
            for admin_id in (rw_repo.get_admin_ids() or set()):
                try:
                    await message.bot.send_message(int(admin_id), admin_text, parse_mode="HTML")
                except Exception:
                    logger.warning(
                        "Не удалось уведомить администратора %s о заявке на вывод",
                        admin_id,
                        exc_info=True,
                    )
        try:
            await state.clear()
        except Exception:
            pass
        withdraw_enabled = _ref_withdraw_enabled()
        balance = float(get_referral_balance(message.from_user.id) or 0.0)
        min_withdraw_now = _ref_float_setting("minimum_withdrawal", 100.0)
        lines = ["💼 <b>Мой баланс</b>", "", f"Реферальный баланс: <b>{balance:.2f} ₽</b>"]
        await message.answer("\n".join(lines), reply_markup=_kb_my_balance(withdraw_enabled, balance >= min_withdraw_now))
