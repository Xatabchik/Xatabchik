"""Классические условия программы и просмотр настроек веб-панели."""

from asyncio import to_thread
from html import escape
from math import isfinite

from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from shop_bot.bot import keyboards
from shop_bot.data_manager import referral_tiers as tiers
from shop_bot.data_manager.remnawave_repository import get_setting, is_admin

__all__: list[str] = []

_WEB_SETTINGS = "Изменить условия можно в веб-панели: «Рефералка» → «Уровни и проценты» или «Настройки»."
_STALE = "Настройки уже изменились. Откройте раздел заново."
_REWARDS = {
    "percent_purchase": "Процент от каждой покупки реферала",
    "fixed_purchase": "Фиксированная сумма за покупку реферала",
    "fixed_start_referrer": "Стартовый бонус пригласившему",
}


class AdminReferral(StatesGroup):
    menu = State()
    waiting_for_percent = State()
    waiting_for_fixed_amount = State()
    waiting_for_start_bonus = State()
    waiting_for_min_withdrawal = State()
    waiting_for_discount = State()


def _setting(key: str, default: str) -> str:
    return escape(get_setting(key) or default)


def _days_enabled() -> bool:
    return (get_setting("enable_referral_days_bonus") or "true").strip().lower() in {"true", "1", "on", "yes"}


def _update_legacy(changes: dict[str, str], revision: int) -> bool:
    """Проверить режим и версию под той же блокировкой записи, что и веб-панель."""
    with tiers._connection(True) as conn:
        cfg = tiers._config(conn)
        if cfg["mode"] != "legacy" or cfg["revision"] != revision:
            return False
        values = {**changes, "referral_revision": str(revision + 1)}
        conn.executemany("INSERT OR REPLACE INTO bot_settings(key,value) VALUES (?,?)", values.items())
        return True


def _settings_menu(cfg: dict):
    status = "🟢 включена" if cfg["enabled"] else "🔴 выключена"
    modes = {"legacy": "Классический", "percent": "Единый процент", "tiered": "По уровням"}
    lines = [
        "👥 <b>Реферальная программа</b>",
        "",
        f"Статус: <b>{status}</b>",
        f"Режим: <b>{modes[cfg['mode']]}</b>",
    ]
    if cfg["mode"] == "legacy":
        reward = (get_setting("referral_reward_type") or "percent_purchase").strip()
        day = _days_enabled()
        lines.extend([
            f"Бонус +1 день за пробный период: {'да' if day else 'нет'}",
            f"Тип начисления: <b>{_REWARDS.get(reward, '—')}</b>",
            f"Процент за покупку: {cfg['percentage']:g}%",
            f"Фикс. сумма за покупку: {_setting('fixed_referral_bonus_amount', '50')} ₽",
            f"Стартовый бонус: {_setting('referral_on_start_referrer_amount', '20')} ₽",
        ])
        kb = keyboards.create_admin_referral_settings_keyboard(
            enabled=cfg["enabled"], days_bonus_enabled=day, reward_type=reward
        )
    else:
        kb = keyboards.create_admin_referral_summary_keyboard()
    if cfg["mode"] == "tiered":
        lines.extend([
            f"Дней до понижения: {cfg['grace_days']}",
            f"Уведомления об уровнях: {'да' if cfg['notifications'] else 'нет'}",
            "",
            "<b>Уровень · активные приглашённые · ставка</b>",
        ])
        for level in cfg["levels"][:15]:
            title = escape(f"{level['emoji']} {level['name']}".strip())
            lines.append(f"{title} · от {level['threshold']} · {level['percentage']:g}%")
        if len(cfg["levels"]) > 15:
            lines.append("Полный список уровней доступен в веб-панели.")
    elif cfg["mode"] == "percent":
        lines.append(f"За покупку: {cfg['percentage']:g}%")
    lines.extend([
        "",
        f"Скидка на первую покупку: {_setting('referral_discount', '5')}%",
        f"Минимальная сумма для вывода: {_setting('minimum_withdrawal', '100')} ₽",
        "",
        _WEB_SETTINGS,
    ])
    return "\n".join(lines), kb


async def _show_menu(message: types.Message, state: FSMContext, *, edit=False):
    cfg = await to_thread(tiers.config)
    text, kb = _settings_menu(cfg)
    await state.set_state(AdminReferral.menu)
    await state.update_data(referral_revision=cfg["revision"])
    if edit:
        try:
            await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in exc.message:
                return
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


async def _legacy_config(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("У вас нет прав.", show_alert=True)
        return None
    cfg = await to_thread(tiers.config)
    revision = (await state.get_data()).get("referral_revision", cfg["revision"])
    if cfg["mode"] != "legacy" or revision != cfg["revision"]:
        await callback.answer(_WEB_SETTINGS if cfg["mode"] != "legacy" else _STALE, show_alert=True)
        await _show_menu(callback.message, state, edit=True)
        return None
    return cfg


def register_referral(admin_router: Router) -> None:
    @admin_router.callback_query(F.data == "admin_referral")
    async def admin_referral_menu_entry(callback: types.CallbackQuery, state: FSMContext):
        if not is_admin(callback.from_user.id):
            await callback.answer("У вас нет прав.", show_alert=True)
            return
        await callback.answer()
        await _show_menu(callback.message, state, edit=True)

    @admin_router.callback_query(F.data == "admin_referral_set_type")
    async def admin_referral_set_type(callback: types.CallbackQuery, state: FSMContext):
        cfg = await _legacy_config(callback, state)
        if not cfg:
            return
        await state.update_data(referral_revision=cfg["revision"])
        await callback.answer()
        await callback.message.edit_text(
            "🎁 <b>Тип начисления реферального вознаграждения</b>\n\n"
            "Выберите, как начислять бонусы пригласившему:",
            reply_markup=keyboards.create_admin_referral_type_keyboard(get_setting("referral_reward_type")),
            parse_mode="HTML",
        )

    @admin_router.callback_query(F.data == "admin_referral_toggle")
    @admin_router.callback_query(F.data == "admin_referral_toggle_days_bonus")
    @admin_router.callback_query(F.data.startswith("admin_referral_type:"))
    async def admin_referral_change(callback: types.CallbackQuery, state: FSMContext):
        cfg = await _legacy_config(callback, state)
        if not cfg:
            return
        if callback.data == "admin_referral_toggle":
            changes = {"enable_referrals": "false" if cfg["enabled"] else "true"}
        elif callback.data == "admin_referral_toggle_days_bonus":
            changes = {"enable_referral_days_bonus": "false" if _days_enabled() else "true"}
        else:
            reward = callback.data.split(":", 1)[1]
            if reward not in _REWARDS:
                await callback.answer("Некорректный тип.", show_alert=True)
                return
            changes = {
                "referral_reward_type": reward,
                "enable_fixed_referral_bonus": "true" if reward == "fixed_start_referrer" else "false",
            }
        ok = await to_thread(_update_legacy, changes, cfg["revision"])
        await callback.answer("Обновлено" if ok else _STALE, show_alert=not ok)
        await _show_menu(callback.message, state, edit=True)

    def register_amount(field: str, setting: str, title: str, maximum: int):
        waiting = getattr(AdminReferral, f"waiting_for_{field}")
        prompt = f"Введите {'процент' if maximum == 100 else 'сумму в рублях'} (0–{maximum})."

        @admin_router.callback_query(F.data == f"admin_referral_set_{field}")
        async def edit_amount(callback: types.CallbackQuery, state: FSMContext):
            cfg = await _legacy_config(callback, state)
            if not cfg:
                return
            await state.update_data(referral_revision=cfg["revision"])
            await state.set_state(waiting)
            await callback.answer()
            await callback.message.edit_text(
                f"<b>{title}</b>\n\n{prompt}",
                reply_markup=keyboards.create_cancel_keyboard("admin_referral"),
                parse_mode="HTML",
            )

        @admin_router.message(waiting)
        async def save_amount(message: types.Message, state: FSMContext):
            if not is_admin(message.from_user.id):
                return
            cfg = await to_thread(tiers.config)
            revision = (await state.get_data()).get("referral_revision")
            if cfg["mode"] != "legacy" or revision != cfg["revision"]:
                await message.answer(_WEB_SETTINGS if cfg["mode"] != "legacy" else _STALE)
                await _show_menu(message, state)
                return
            try:
                amount = float((message.text or "").strip().replace(",", "."))
            except ValueError:
                await message.answer(f"❌ {prompt}")
                return
            if not isfinite(amount) or not 0 <= amount <= maximum:
                await message.answer(f"❌ {prompt}")
                return
            changes = {setting: f"{amount:.2f}"}
            if field == "start_bonus":
                changes["enable_fixed_referral_bonus"] = "true" if amount > 0 else "false"
            ok = await to_thread(_update_legacy, changes, revision)
            await message.answer("✅ Настройки обновлены." if ok else _STALE)
            await _show_menu(message, state)

    register_amount("percent", "referral_percentage", "📊 Процент вознаграждения", 100)
    register_amount("fixed_amount", "fixed_referral_bonus_amount", "💵 Фиксированная сумма за покупку", 100000)
    register_amount("start_bonus", "referral_on_start_referrer_amount", "💰 Стартовый бонус пригласившему", 100000)
    register_amount("min_withdrawal", "minimum_withdrawal", "💳 Минимальная сумма для вывода", 100000)
    register_amount("discount", "referral_discount", "🎟 Скидка для нового пользователя", 100)
