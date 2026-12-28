import logging
import hashlib
import json
import random

from datetime import datetime


from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from shop_bot.data_manager.remnawave_repository import get_setting
from shop_bot.data_manager.database import get_button_configs, resolve_plan_lte_limit_bytes
from shop_bot.key_numbers import display_key_number
from shop_bot import contests

logger = logging.getLogger(__name__)

# Подключаем бота-поддержки из настроек, и заворачиваем в URL
# Получаем "сырое" значение из настроек
_raw_support = (get_setting("support_bot_username") or get_setting("support_user") or "").strip()

# Если значение есть и оно не начинается с http/https/tg, добавляем префикс
if _raw_support and not _raw_support.startswith(("http", "tg:")):
    SUPPORT_URL = f"https://t.me/{_raw_support.lstrip('@')}"
else:
    SUPPORT_URL = _raw_support


def _normalize_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if u.startswith(("http://", "https://", "tg://")):
        return u
    # allow 't.me/xxx' or '@user' like values
    if u.startswith("@"):
        return f"https://t.me/{u.lstrip('@')}"
    return "https://" + u.lstrip("/")


def _get_notifications_support_url() -> str:
    """Support URL for inactive usage reminder notifications (admin-configurable)."""
    custom = _normalize_url(get_setting("inactive_usage_reminder_support_url") or "")
    return custom or SUPPORT_URL


def _referrals_enabled() -> bool:
    value = get_setting("enable_referrals")
    return value is None or str(value).strip().lower() in {"true", "1", "yes", "on", "y"}


def _ru_days(n: int) -> str:
    """Русское склонение слова "день".

    1 день, 2/3/4 дня, 5-20 дней, 21 день, 22 дня, 25 дней, ...
    """
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return "день"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "дня"
    return "дней"

main_reply_keyboard = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="🏠 Главное меню")]],
    resize_keyboard=True,
    is_persistent=True,
)

def create_main_menu_keyboard(
    user_keys: list,
    trial_available: bool,
    is_admin: bool,
    *,
    show_create_bot: bool = True,
    show_partner_cabinet: bool = False,
    gifts_count: int | None = None,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    
    if trial_available:
        builder.button(text=(get_setting("btn_trial_text") or "🎁 Попробовать бесплатно"), callback_data="get_trial")

    # Franchise: partner cabinet button (shown only in managed clones for the owner)
    if show_partner_cabinet:
        builder.button(text="� Личный кабинет", callback_data="partner_cabinet")
    
    builder.button(text=(get_setting("btn_profile_text") or "👤 Мой профиль"), callback_data="show_profile")

    # Подсчитываем только обычные ключи без подарочных (tag != 'user_gift')
    regular_keys = [
        k for k in (user_keys or [])
        if str(k.get('tag') or '').strip().lower() not in ('user_gift', 'gift')
    ]
    keys_count = len(regular_keys)
    
    # Подсчитываем подарки (tag == 'user_gift')
    if gifts_count is None:
        gift_keys = [
            k for k in (user_keys or [])
            if str(k.get('tag') or '').strip().lower() in ('user_gift', 'gift')
        ]
        gifts_count = len(gift_keys)
    
    buy_text = (get_setting("btn_buy_key_text") or "🛒 Купить ключ")

    # Если у пользователя нет ни одного ключа, вместо «Мои ключи» показываем «Купить ключ».
    # Если ключи есть (активные или неактивные) — показываем «Мои ключи» со счётчиком, как раньше.
    add_separate_buy_button = True
    if keys_count > 0:
        base_my_keys = (get_setting("btn_my_keys_text") or "🔑 Мои ключи")
        builder.button(text=f"{base_my_keys} ({keys_count})", callback_data="manage_keys")
    else:
        builder.button(text=buy_text, callback_data="buy_new_key")
        add_separate_buy_button = False

    if add_separate_buy_button:
        builder.button(text=buy_text, callback_data="buy_new_key")
    
    # Показываем кнопку подарков со счётчиком, если они есть
    if gifts_count > 0:
        builder.button(text=f"🎁 Мои подарки ({gifts_count})", callback_data="show_inactive_gifts")
    
    builder.button(text=(get_setting("btn_gift_key_text") or "🎁 Подарить"), callback_data="gift_new_key")
    builder.button(text=(get_setting("btn_topup_text") or "💳 Пополнить баланс"), callback_data="top_up_start")

    builder.button(text="💼 Мой баланс", callback_data="referral_my_balance")

    if _referrals_enabled():
        builder.button(text=(get_setting("btn_referral_text") or "🤝 Реферальная программа"), callback_data="show_referral_program")

    # Franchise: create clone bot
    if show_create_bot:
        # Ленивый импорт для избежания циклической зависимости
        from shop_bot.webhook_server.app import franchise_settings
        if franchise_settings():
            builder.button(text="💼 Создать клон", callback_data="factory_create_bot")
    

    builder.button(text=(get_setting("btn_support_text") or "🆘 Поддержка"), callback_data="show_help")
    builder.button(text=(get_setting("btn_about_text") or "ℹ️ О проекте"), callback_data="show_about")
    

    builder.button(text=(get_setting("btn_speed_text") or "⚡ Скорость"), callback_data="user_speedtest_last")
    builder.button(text=(get_setting("btn_howto_text") or "❓ Как использовать"), callback_data="howto_vless")
    

    if is_admin:
        builder.button(text=(get_setting("btn_admin_text") or "⚙️ Админка"), callback_data="admin_menu")
    

    # Делаем адаптивную сетку: 2 кнопки в ряд, одиночные — отдельной строкой.
    buttons_total = sum(1 for _ in builder.buttons)
    if trial_available:
        buttons_total -= 1
    if is_admin:
        buttons_total -= 1
    if show_partner_cabinet:
        buttons_total -= 1

    layout: list[int] = []
    if trial_available:
        layout.append(1)
    if show_partner_cabinet:
        layout.append(1)

    if buttons_total > 0:
        layout.extend([2] * (buttons_total // 2))
        if buttons_total % 2:
            layout.append(1)

    if is_admin:
        layout.append(1)

    builder.adjust(*layout)
    
    return builder.as_markup()

def create_admin_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👥 Пользователи", callback_data="admin_users")
    builder.button(text="🎁 Выдать ключ", callback_data="admin_gift_key")
    builder.button(text="🌍 Ключи на хосте", callback_data="admin_host_keys")
    builder.button(text="🎟 Промокоды", callback_data="admin_promo_menu")

    # Группы
    builder.button(text="🖥 Система", callback_data="admin_system_menu")
    builder.button(text="⚙️ Настройки", callback_data="admin_settings_menu")

    builder.button(text="📢 Рассылка", callback_data="start_broadcast")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")

    builder.adjust(2, 2, 2, 1, 1, 1)
    return builder.as_markup()


def create_admin_system_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⚡ Тест скорости", callback_data="admin_speedtest")
    builder.button(text="📊 Мониторинг", callback_data="admin_monitor")
    builder.button(text="🗄 Бэкап БД", callback_data="admin_backup_db")
    builder.button(text="♻️ Восстановить БД", callback_data="admin_restore_db")
    builder.button(text="⬅️ Назад", callback_data="admin_menu")
    builder.adjust(2, 2, 1)
    return builder.as_markup()



def create_admin_settings_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👮 Администраторы", callback_data="admin_admins_menu")
    builder.button(text="🧾 Тарифы", callback_data="admin_plans")
    builder.button(text="🖥 Хосты", callback_data="admin_hosts_menu")
    builder.button(text="💳 Платежки", callback_data="admin_payments_menu")
    builder.button(text="👥 Рефералка", callback_data="admin_referral")
    builder.button(text="💼 Франшиза", callback_data="admin_franchise")
    builder.button(text="🧩 Модули", callback_data="admin_modules")
    builder.button(text="🎁 Триал", callback_data="admin_trial")
    builder.button(text="🔔 Уведомления", callback_data="admin_notifications_menu")
    builder.button(text="🛡️ Капча", callback_data="admin_captcha_settings")
    builder.button(text="💰 LTE / Сброс трафика", callback_data="admin_lte_settings_menu")
    builder.button(text="🧩 Конструктор кнопок", callback_data="admin_btn_constructor")
    builder.button(text="🔄 Автопродление", callback_data="admin_auto_renew")
    builder.button(text="⬅️ Назад", callback_data="admin_menu")
    builder.adjust(2, 2, 2, 2, 2, 1, 1, 1, 1)
    return builder.as_markup()


def create_admin_lte_settings_keyboard(*, dual_limit_interval_sec: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    interval_label = f"⏱ Интервал проверки лимитов: {dual_limit_interval_sec} сек"
    builder.button(text=interval_label, callback_data="admin_lte_set_interval")
    builder.button(text="⬅️ Назад", callback_data="admin_settings_menu")
    builder.adjust(1, 1)
    return builder.as_markup()


def create_admin_payments_menu_keyboard(status: dict) -> InlineKeyboardMarkup:
    """Меню выбора платежной системы."""
    def _mark(key: str) -> str:
        return "🟢" if bool(status.get(key)) else "🔴"

    builder = InlineKeyboardBuilder()
    builder.button(text=f"{_mark('yookassa')} YooKassa", callback_data="admin_payments_open:yookassa")
    builder.button(text=f"{_mark('heleket')} Heleket", callback_data="admin_payments_open:heleket")
    builder.button(text=f"{_mark('platega')} Platega", callback_data="admin_payments_open:platega")
    builder.button(text=f"{_mark('cryptobot')} CryptoBot", callback_data="admin_payments_open:cryptobot")
    builder.button(text=f"{_mark('tonconnect')} TonConnect", callback_data="admin_payments_open:tonconnect")
    builder.button(text=f"{_mark('stars')} Telegram Stars", callback_data="admin_payments_open:stars")
    builder.button(text=f"{_mark('yoomoney')} YooMoney", callback_data="admin_payments_open:yoomoney")
    builder.button(text="⬅️ Назад", callback_data="admin_settings_menu")
    builder.adjust(2, 2, 2, 2, 1)
    return builder.as_markup()


def create_admin_payment_detail_keyboard(provider: str, *, flags: dict | None = None) -> InlineKeyboardMarkup:
    """Клавиатура управления конкретной платежкой."""
    flags = flags or {}
    builder = InlineKeyboardBuilder()

    if provider == "yookassa":
        builder.button(text="📧 Почта для чеков", callback_data="admin_payments_set:yookassa:receipt_email")
        builder.button(text="🆔 Shop ID", callback_data="admin_payments_set:yookassa:shop_id")
        builder.button(text="🔑 Secret Key", callback_data="admin_payments_set:yookassa:secret_key")
        sbp_on = bool(flags.get("sbp_enabled"))
        builder.button(text=("🔴 СБП: выключить" if sbp_on else "🟢 СБП: включить"), callback_data="admin_payments_toggle:sbp")
        builder.adjust(2, 1, 1)
    elif provider == "cryptobot":
        builder.button(text="🔑 Token", callback_data="admin_payments_set:cryptobot:token")
        builder.adjust(1)
    elif provider == "heleket":
        builder.button(text="🆔 Merchant ID", callback_data="admin_payments_set:heleket:merchant_id")
        builder.button(text="🔑 API Key", callback_data="admin_payments_set:heleket:api_key")
        builder.button(text="🌐 Домен", callback_data="admin_payments_set:heleket:domain")
        builder.adjust(2, 1)
    elif provider == "platega":
        builder.button(text="🌐 Base URL", callback_data="admin_payments_set:platega:base_url")
        builder.button(text="🆔 Merchant ID", callback_data="admin_payments_set:platega:merchant_id")
        builder.button(text="🔑 Secret", callback_data="admin_payments_set:platega:secret")
        builder.button(text="⚙️ Active methods", callback_data="admin_payments_set:platega:active_methods")
        builder.adjust(2, 2)
    elif provider == "tonconnect":
        builder.button(text="👛 TON Wallet", callback_data="admin_payments_set:tonconnect:wallet")
        builder.button(text="🔑 TonAPI Key", callback_data="admin_payments_set:tonconnect:tonapi")
        builder.adjust(2)
    elif provider == "stars":
        stars_on = bool(flags.get("stars_enabled"))
        builder.button(text=("🔴 Stars: выключить" if stars_on else "🟢 Stars: включить"), callback_data="admin_payments_toggle:stars")
        builder.button(text="⭐ Коэф. (⭐ за 1₽)", callback_data="admin_payments_set:stars:ratio")
        builder.adjust(1, 1)
    elif provider == "yoomoney":
        ym_on = bool(flags.get("yoomoney_enabled"))
        builder.button(text=("🔴 YooMoney: выключить" if ym_on else "🟢 YooMoney: включить"), callback_data="admin_payments_toggle:yoomoney")
        builder.button(text="👛 Кошелёк", callback_data="admin_payments_set:yoomoney:wallet")
        builder.button(text="🔐 Секрет уведомлений", callback_data="admin_payments_set:yoomoney:secret")
        builder.button(text="🔑 API Token", callback_data="admin_payments_set:yoomoney:api_token")
        builder.button(text="🆔 client_id", callback_data="admin_payments_set:yoomoney:client_id")
        builder.button(text="🔑 client_secret", callback_data="admin_payments_set:yoomoney:client_secret")
        builder.button(text="↩️ redirect_uri", callback_data="admin_payments_set:yoomoney:redirect_uri")
        builder.button(text="✅ Проверить токен", callback_data="admin_payments_yoomoney_check")
        builder.adjust(1, 2, 2, 2, 1)

    builder.button(text="⬅️ Назад", callback_data="admin_payments_menu")
    return builder.as_markup()


def create_admin_payments_cancel_keyboard(back_callback: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data=back_callback)
    return builder.as_markup()


def create_admin_referral_summary_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔄 Обновить", callback_data="admin_referral")
    builder.button(text="⬅️ Назад", callback_data="admin_settings_menu")
    builder.adjust(1)
    return builder.as_markup()


def create_admin_referral_settings_keyboard(
    *,
    enabled: bool,
    days_bonus_enabled: bool,
    reward_type: str,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    toggle_text = "🔴 Выключить рефералку" if enabled else "🟢 Включить рефералку"
    builder.button(text=toggle_text, callback_data="admin_referral_toggle")

    days_text = "⏳ Отключить бонус +1 день" if days_bonus_enabled else "⏳ Включить бонус +1 день"
    builder.button(text=days_text, callback_data="admin_referral_toggle_days_bonus")

    reward_titles = {
        "percent_purchase": "💹 Тип: % от покупки",
        "fixed_purchase": "💰 Тип: фикс. сумма за покупку",
        "fixed_start_referrer": "🎁 Тип: стартовый бонус при старте",
    }
    builder.button(
        text=reward_titles.get(reward_type, "🎁 Тип начисления"),
        callback_data="admin_referral_set_type",
    )

    builder.button(text="📊 Изменить % за покупку", callback_data="admin_referral_set_percent")
    builder.button(text="💵 Изменить фикс. сумму", callback_data="admin_referral_set_fixed_amount")
    builder.button(text="💰 Изменить стартовый бонус", callback_data="admin_referral_set_start_bonus")
    builder.button(text="🎟 Изменить скидку новому", callback_data="admin_referral_set_discount")
    builder.button(text="💳 Мин. сумма для вывода", callback_data="admin_referral_set_min_withdrawal")

    builder.button(text="⬅️ Назад", callback_data="admin_settings_menu")

    builder.adjust(2, 1, 2, 2, 1, 1)
    return builder.as_markup()


def create_admin_franchise_settings_keyboard(enabled: bool) -> InlineKeyboardMarkup:
    """Создаёт клавиатуру настроек франшизы"""
    builder = InlineKeyboardBuilder()
    
    # Кнопка переключения статуса
    status_text = "🟢 Выключить франшизу" if enabled else "🔴 Включить франшизу"
    builder.button(text=status_text, callback_data="admin_franchise_toggle")
    
    # Кнопки для настроек
    builder.button(text="💰 Установить % комиссии", callback_data="admin_franchise_set_percent")
    builder.button(text="💳 Установить минимум вывода", callback_data="admin_franchise_set_min_withdraw")
    
    # Кнопка "Назад"
    builder.button(text="⬅️ Назад в админку", callback_data="admin_settings_menu")
    
    builder.adjust(1, 2, 1)
    return builder.as_markup()


def create_admin_auto_renew_keyboard(enabled: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    status_text = "\ud83d\udfe2 \u0412\u044b\u043a\u043b\u044e\u0447\u0438\u0442\u044c \u0430\u0432\u0442\u043e\u043f\u0440\u043e\u0434\u043b\u0435\u043d\u0438\u0435" if enabled else "\ud83d\udd34 \u0412\u043a\u043b\u044e\u0447\u0438\u0442\u044c \u0430\u0432\u0442\u043e\u043f\u0440\u043e\u0434\u043b\u0435\u043d\u0438\u0435"
    builder.button(text=status_text, callback_data="admin_auto_renew_toggle")
    builder.button(text="\u23f0 \u041e\u043a\u043d\u043e \u0441\u0440\u0430\u0431\u0430\u0442\u044b\u0432\u0430\u043d\u0438\u044f (\u0447\u0430\u0441\u043e\u0432)", callback_data="admin_auto_renew_set_hours")
    builder.button(text="\u2b05\ufe0f \u041d\u0430\u0437\u0430\u0434 \u0432 \u0430\u0434\u043c\u0438\u043d\u043a\u0443", callback_data="admin_settings_menu")
    builder.adjust(1)
    return builder.as_markup()


def create_admin_referral_type_keyboard(current_type: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    options = [
        ("percent_purchase", "💹 % от покупки"),
        ("fixed_purchase", "💰 Фикс. сумма за покупку"),
        ("fixed_start_referrer", "🎁 Стартовый бонус при старте"),
    ]
    for value, title in options:
        prefix = "✅ " if value == current_type else ""
        builder.button(
            text=f"{prefix}{title}",
            callback_data=f"admin_referral_type:{value}",
        )
    builder.button(text="⬅️ Назад", callback_data="admin_referral")
    builder.adjust(1)
    return builder.as_markup()


# === Hosts management (admin) ===

def _host_digest(host_name: str) -> str:
    """Safe stable digest for callback_data."""
    try:
        # Telegram callback_data limit is 64 bytes. Some action prefixes are long,
        # so we keep the digest short enough to always fit.
        return hashlib.sha1((host_name or '').encode('utf-8', 'ignore')).hexdigest()[:12]
    except Exception:
        return hashlib.sha1(str(host_name).encode('utf-8', 'ignore')).hexdigest()[:12]


def create_admin_hosts_menu_keyboard(hosts: list[dict]) -> InlineKeyboardMarkup:
    """Hosts list + add button."""
    builder = InlineKeyboardBuilder()

    if hosts:
        for h in hosts:
            name = h.get('host_name') or '—'
            digest = _host_digest(str(name))
            builder.button(text=f"🖥 {name}", callback_data=f"admin_hosts_open:{digest}")
    else:
        builder.button(text="Хостов нет", callback_data="noop")

    builder.button(text="➕ Добавить хост", callback_data="admin_hosts_add")
    builder.button(text="⬅️ Назад", callback_data="admin_settings_menu")

    rows = [1] * (len(hosts) if hosts else 1)
    rows.extend([1, 1])
    builder.adjust(*rows)
    return builder.as_markup()


def create_admin_host_manage_keyboard(host_digest: str, node_class: str = 'unlim', lte_default_limit_bytes: int = 0) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✏️ Переименовать", callback_data=f"admin_hosts_rename:{host_digest}")
    builder.button(text="🌐 URL панели", callback_data=f"admin_hosts_set_url:{host_digest}")
    builder.button(text="🔗 Ссылка подписки", callback_data=f"admin_hosts_set_sub:{host_digest}")

    builder.button(text="⚙️ Remnawave (URL)", callback_data=f"admin_hosts_set_rmw_url:{host_digest}")
    builder.button(text="🔐 Remnawave (Token)", callback_data=f"admin_hosts_set_rmw_token:{host_digest}")
    builder.button(text="🧩 Squad UUID", callback_data=f"admin_hosts_set_squad:{host_digest}")
    builder.button(text="🧬 Сквады (base/lte)", callback_data=f"admin_hosts_squads:{host_digest}")
    lte_limit_txt = f"{int(lte_default_limit_bytes) // (1024 ** 3)} ГБ" if int(lte_default_limit_bytes or 0) > 0 else "не задан"
    builder.button(text=f"💰 LTE-лимит хоста: {lte_limit_txt}", callback_data=f"admin_hosts_lte_limit:{host_digest}")
    builder.button(text="💰 LTE-пакеты хоста", callback_data=f"admin_hosts_lte_packages:{host_digest}")

    builder.button(text="🔌 SSH (speedtest)", callback_data=f"admin_hosts_set_ssh:{host_digest}")
    builder.button(text="🧾 Тарифы", callback_data=f"admin_hosts_to_plans:{host_digest}")

    class_label = "💰 Класс: Premium (LTE)" if (node_class or 'unlim') == 'premium' else "♾ Класс: Unlimited"
    builder.button(text=class_label, callback_data=f"admin_hosts_toggle_class:{host_digest}")

    builder.button(text="🗑 Удалить хост", callback_data=f"admin_hosts_delete:{host_digest}")
    builder.button(text="⬅️ К списку хостов", callback_data="admin_hosts_menu")

    builder.adjust(2, 2, 1, 1, 1, 1, 1, 1, 1)
    return builder.as_markup()


def create_admin_hosts_cancel_keyboard(back_cb: str = "admin_hosts_menu") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data=back_cb)
    builder.adjust(1)
    return builder.as_markup()


def create_admin_hosts_delete_confirm_keyboard(host_digest: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Да, удалить", callback_data=f"admin_hosts_delete_confirm:{host_digest}")
    builder.button(text="❌ Отмена", callback_data=f"admin_hosts_open:{host_digest}")
    builder.adjust(1)
    return builder.as_markup()


def create_admin_host_squads_keyboard(host_digest: str, squads: list[dict]) -> InlineKeyboardMarkup:
    """Список сквадов хоста с переключением активности и удалением."""
    builder = InlineKeyboardBuilder()
    class_icons = {"base": "♾", "lte": "💰", "other": "🧩"}
    rows = []
    if squads:
        for sq in squads:
            sid = sq.get('id')
            cls = sq.get('squad_class') or 'other'
            icon = class_icons.get(cls, "🧩")
            active = bool(sq.get('is_active'))
            uuid_short = str(sq.get('squad_uuid') or '')[:8]
            state_icon = "✅" if active else "🚫"
            builder.button(
                text=f"{state_icon} {icon} {cls} · {uuid_short}…",
                callback_data=f"admin_hosts_squad_toggle:{sid}:{host_digest}",
            )
            builder.button(text="🗑", callback_data=f"admin_hosts_squad_delete:{sid}:{host_digest}")
            rows.append(2)
    else:
        builder.button(text="Сквады не добавлены", callback_data="noop")
        rows.append(1)

    builder.button(text="➕ Добавить сквад", callback_data=f"admin_hosts_squad_add:{host_digest}")
    builder.button(text="⬅️ К хосту", callback_data=f"admin_hosts_open:{host_digest}")
    rows.extend([1, 1])

    builder.adjust(*rows)
    return builder.as_markup()


def create_admin_squad_class_keyboard(host_digest: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="♾ Base", callback_data=f"admin_hosts_squad_add_class:{host_digest}:base")
    builder.button(text="💰 LTE", callback_data=f"admin_hosts_squad_add_class:{host_digest}:lte")
    builder.button(text="🧩 Other", callback_data=f"admin_hosts_squad_add_class:{host_digest}:other")
    builder.button(text="❌ Отмена", callback_data=f"admin_hosts_squads:{host_digest}")
    builder.adjust(3, 1)
    return builder.as_markup()



def create_admin_trial_settings_keyboard(
    trial_enabled: bool,
    *,
    days: int | None = None,
    traffic_text: str | None = None,
    devices_text: str | None = None,
    default_host: str | None = None,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    toggle_text = "🔴 Выключить" if trial_enabled else "🟢 Включить"
    builder.button(text=f"{toggle_text} триал", callback_data="admin_trial_toggle")

    days_label = f"⏳ Дни: {days}" if days is not None else "⏳ Дни"
    traffic_label = f"📶 Трафик: {traffic_text}" if traffic_text else "📶 Лимит трафика (ГБ)"
    devices_label = f"📱 Устройства: {devices_text}" if devices_text else "📱 Лимит устройств"
    host_short = (default_host or "").strip()
    if len(host_short) > 16:
        host_short = host_short[:13] + "…"
    host_label = f"🖥 Группа тарифов: {host_short}" if host_short else "🖥 Группа тарифов: авто"

    builder.button(text=days_label, callback_data="admin_trial_set_days")
    builder.button(text=traffic_label, callback_data="admin_trial_set_traffic")
    builder.button(text=devices_label, callback_data="admin_trial_set_devices")
    builder.button(text=host_label, callback_data="admin_trial_set_host")
    builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")
    builder.adjust(1, 2, 2, 1)
    return builder.as_markup()


def create_admin_trial_host_keyboard(hosts: list[dict]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔄 Авто (все группы тарифов)", callback_data="admin_trial_select_host_")
    for h in hosts:
        name = h.get('host_name') or ''
        short = name if len(name) <= 32 else name[:29] + "…"
        builder.button(text=f"🖥 {short}", callback_data=f"admin_trial_select_host_{name}")
    builder.button(text="⬅️ Отмена", callback_data="admin_trial")
    builder.adjust(1)
    return builder.as_markup()

def create_admin_notifications_settings_keyboard(
    *,
    enabled: bool,
    interval_hours: float,
    support_url: str | None = None,
) -> InlineKeyboardMarkup:
    """Настройки уведомлений о неиспользовании трафика."""
    builder = InlineKeyboardBuilder()

    toggle_text = "🔕 Выключить уведомления" if enabled else "🔔 Включить уведомления"
    builder.button(text=toggle_text, callback_data="admin_inactive_reminder_toggle")

    interval_label = f"⏱ Интервал: {interval_hours:g} ч"
    builder.button(text=interval_label, callback_data="admin_inactive_reminder_set_interval")

    # Support URL for the notification keyboard
    su = (support_url or "").strip()
    short = su
    if len(short) > 24:
        short = short[:21] + "…"
    label = "🆘 Поддержка: не задана" if not su else f"🆘 Поддержка: {short}"
    builder.button(text=label, callback_data="admin_inactive_reminder_set_support_url")

    builder.button(text="⬅️ Назад", callback_data="admin_settings_menu")
    builder.adjust(1, 1, 1, 1)
    return builder.as_markup()



def create_admin_plans_host_menu_keyboard(plans: list[dict] | None = None) -> InlineKeyboardMarkup:
    """Меню тарифов для выбранного хоста (админка).

    Если переданы планы — отображает их как inline-кнопки.
    """
    builder = InlineKeyboardBuilder()

    if plans:
        for p in plans:
            try:
                pid = int(p.get("plan_id"))
            except Exception:
                continue
            name = str(p.get("plan_name") or "—")
            months = p.get("months")
            duration_days = p.get("duration_days")
            price = p.get("price")
            is_active = int(p.get("is_active", 1) or 0) == 1

            # duration label
            dur_txt = "—"
            try:
                dd = int(duration_days) if duration_days is not None else 0
            except Exception:
                dd = 0
            if dd and dd > 0:
                dur_txt = f"{dd}д"
            else:
                try:
                    dur_txt = f"{int(months)}м" if months is not None else "—"
                except Exception:
                    dur_txt = str(months or "—")

            try:
                price_txt = f"{float(price):.0f}₽"
            except Exception:
                price_txt = str(price or "—")

            prefix = "✅" if is_active else "🚫"
            text = f"{prefix} {name} • {dur_txt} • {price_txt}"
            builder.button(text=text, callback_data=f"admin_plans_open_{pid}")

        builder.adjust(1)

    builder.button(text="➕ Добавить тариф", callback_data="admin_plans_add")
    builder.button(text="⬅️ К выбору хоста", callback_data="admin_plans_back_to_hosts")
    builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")
    builder.adjust(1)
    return builder.as_markup()


def create_admin_plan_manage_keyboard(plan: dict) -> InlineKeyboardMarkup:
    plan_id = plan.get("plan_id")
    is_active = int(plan.get("is_active", 1) or 0) == 1
    toggle_text = "🚫 Скрыть" if is_active else "✅ Активировать"

    builder = InlineKeyboardBuilder()
    builder.button(text="✏️ Название", callback_data="admin_plan_edit_name")
    builder.button(text="⏳ Срок", callback_data="admin_plan_edit_duration")
    builder.button(text="💰 Цена", callback_data="admin_plan_edit_price")
    builder.button(text="📶 Трафик (ГБ)", callback_data="admin_plan_edit_traffic")
    builder.button(text="📱 Устройства", callback_data="admin_plan_edit_devices")

    # Toggle showing plan name for users when buying
    show_name = False
    try:
        meta_raw = plan.get("metadata")
        meta = json.loads(meta_raw) if meta_raw else {}
        show_name = bool(meta.get("show_name_in_tariffs"))
    except Exception:
        show_name = False
    show_name_label = "🏷 Название в тарифах: ✅" if show_name else "🏷 Название в тарифах: ❌"
    builder.button(text=show_name_label, callback_data="admin_plan_toggle_show_name")

    builder.button(text="📦 Пакеты ГБ (докупка)", callback_data=f"admin_plan_packages_{plan_id}")

    try:
        has_traffic_limit = int(plan.get("traffic_limit_bytes") or 0) > 0
    except Exception:
        has_traffic_limit = False

    if has_traffic_limit:
        try:
            reset_price = float(plan.get("main_reset_price_rub") or 0)
        except Exception:
            reset_price = 0.0
        reset_label = f"♻️ Цена сброса: {reset_price:.0f} RUB" if reset_price > 0 else "♻️ Цена сброса: не задана"
        builder.button(text=reset_label, callback_data="admin_plan_edit_main_reset_price")

    lte_limit = 0
    try:
        lte_limit = resolve_plan_lte_limit_bytes(plan)
        own_lte_limit = int(plan.get("lte_limit_bytes") or 0)
    except Exception:
        lte_limit = 0
        own_lte_limit = 0
    if lte_limit > 0:
        # Унаследованный от хоста лимит помечается, чтобы админ не искал его в форме тарифа.
        suffix = "" if own_lte_limit > 0 else " (хост)"
        lte_label = f"💰 LTE-лимит: {lte_limit // (1024**3)} ГБ{suffix}"
    else:
        lte_label = "💰 LTE-лимит: не задан"
    builder.button(text=lte_label, callback_data="admin_plan_edit_lte_limit")
    builder.button(text="💰 LTE-пакеты (докупка)", callback_data=f"admin_lte_packages_{plan_id}")

    builder.button(text=toggle_text, callback_data="admin_plan_toggle_active")
    builder.button(text="🗑 Удалить", callback_data="admin_plan_delete")
    builder.button(text="⬅️ Назад", callback_data="admin_plans_back_to_host_menu")
    reset_row = [1] if has_traffic_limit else []
    builder.adjust(2, 2, 2, 1, *reset_row, 1, 1, 1, 1, 1)
    return builder.as_markup()


def create_admin_traffic_packages_keyboard(plan_id: int | None, packages: list[dict], pool: str = 'main', *, host_digest: str | None = None) -> InlineKeyboardMarkup:
    """Список пакетов докупки. Область — тариф (`plan_id`) либо хост (`host_digest`, пакеты LTE хоста)."""
    builder = InlineKeyboardBuilder()
    for pkg in packages:
        pkg_id = pkg.get("package_id")
        try:
            size_gb = float(pkg.get("size_gb") or 0)
        except Exception:
            size_gb = 0.0
        try:
            price = float(pkg.get("price") or 0)
        except Exception:
            price = 0.0
        is_active = int(pkg.get("is_active", 1) or 0) == 1
        size_txt = f"{size_gb:.0f}" if size_gb == int(size_gb) else f"{size_gb:g}"
        prefix = "✅" if is_active else "🚫"
        builder.button(
            text=f"{prefix} {size_txt} ГБ — {price:.0f} RUB",
            callback_data=f"admin_pkg_open_{pkg_id}"
        )
    builder.adjust(1)
    if host_digest:
        builder.button(text="➕ Добавить пакет хоста", callback_data="admin_pkg_add_host_lte")
        builder.button(text="⬅️ Назад к хосту", callback_data=f"admin_hosts_open:{host_digest}")
    else:
        builder.button(text="➕ Добавить пакет", callback_data=f"admin_pkg_add_{plan_id}_{pool}")
        builder.button(text="⬅️ Назад к тарифу", callback_data=f"admin_plans_open_{plan_id}")
    builder.adjust(*( [1] * len(packages) + [1, 1] ))
    return builder.as_markup()


def create_admin_traffic_package_manage_keyboard(package_id: int, plan_id: int | None, is_active: bool, *, host_scope: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    toggle_text = "🚫 Скрыть" if is_active else "✅ Активировать"
    builder.button(text="📶 Изменить размер (ГБ)", callback_data=f"admin_pkg_edit_size_{package_id}")
    builder.button(text="💰 Изменить цену", callback_data=f"admin_pkg_edit_price_{package_id}")
    builder.button(text=toggle_text, callback_data=f"admin_pkg_toggle_{package_id}")
    builder.button(text="🗑 Удалить", callback_data=f"admin_pkg_delete_{package_id}")
    # У пакета хоста нет тарифа, поэтому «назад» ведёт на общий экран пакетов хоста.
    builder.button(text="⬅️ Назад", callback_data="admin_pkg_back_host" if host_scope else f"admin_plan_packages_{plan_id}")
    builder.adjust(2, 2, 1)
    return builder.as_markup()



def create_admin_plans_duration_type_keyboard() -> InlineKeyboardMarkup:
    """Выбор единиц срока тарифа при создании."""
    builder = InlineKeyboardBuilder()
    builder.button(text="📅 В месяцах", callback_data="admin_plans_duration_months")
    builder.button(text="📆 В днях", callback_data="admin_plans_duration_days")
    builder.button(text="⬅️ Назад", callback_data="admin_plans_back_to_host_menu")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(2, 2)
    return builder.as_markup()


def create_admin_plan_duration_type_keyboard() -> InlineKeyboardMarkup:
    """Выбор единиц срока тарифа при редактировании."""
    builder = InlineKeyboardBuilder()
    builder.button(text="📅 В месяцах", callback_data="admin_plan_duration_months")
    builder.button(text="📆 В днях", callback_data="admin_plan_duration_days")
    builder.button(text="⬅️ Назад", callback_data="admin_plan_back")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(2, 2)
    return builder.as_markup()

def create_admin_plan_delete_confirm_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Да, удалить", callback_data="admin_plan_delete_confirm")
    builder.button(text="❌ Отмена", callback_data="admin_plan_delete_cancel")
    builder.adjust(2)
    return builder.as_markup()



def create_admin_plan_edit_flow_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⬅️ Назад", callback_data="admin_plan_back")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(2)
    return builder.as_markup()


def create_admin_plans_flow_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⬅️ Назад", callback_data="admin_plans_back_to_host_menu")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(2)
    return builder.as_markup()

def create_admins_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Добавить админа", callback_data="admin_add_admin")
    builder.button(text="➖ Снять админа", callback_data="admin_remove_admin")
    builder.button(text="📋 Список админов", callback_data="admin_view_admins")
    builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")
    builder.adjust(2, 2)
    return builder.as_markup()

def create_admin_users_keyboard(users: list[dict], page: int = 0, page_size: int = 10) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    start = page * page_size
    end = start + page_size
    for u in users[start:end]:
        user_id = u.get('telegram_id') or u.get('user_id') or u.get('id')
        username = u.get('username') or '—'
        title = f"{user_id} • @{username}" if username != '—' else f"{user_id}"
        builder.button(text=title, callback_data=f"admin_view_user_{user_id}")

    total = len(users)
    have_prev = page > 0
    have_next = end < total
    if have_prev:
        builder.button(text="⬅️ Назад", callback_data=f"admin_users_page_{page-1}")
    if have_next:
        builder.button(text="Вперёд ➡️", callback_data=f"admin_users_page_{page+1}")
    builder.button(text="🔍 Поиск", callback_data="admin_users_search")
    builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")

    rows = [1] * len(users[start:end])
    tail = []
    if have_prev or have_next:
        tail.append(2 if (have_prev and have_next) else 1)
    tail.append(2)
    builder.adjust(*(rows + tail if rows else ([2] if (have_prev or have_next) else []) + [2]))
    return builder.as_markup()

def create_admin_user_actions_keyboard(user_id: int, is_banned: bool | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Начислить баланс", callback_data=f"admin_add_balance_{user_id}")
    builder.button(text="➖ Списать баланс", callback_data=f"admin_deduct_balance_{user_id}")
    builder.button(text="🎁 Выдать ключ", callback_data=f"admin_gift_key_{user_id}")
    builder.button(text="🤝 Рефералы пользователя", callback_data=f"admin_user_referrals_{user_id}")
    if is_banned is True:
        builder.button(text="✅ Разбанить", callback_data=f"admin_unban_user_{user_id}")
    else:
        builder.button(text="🚫 Забанить", callback_data=f"admin_ban_user_{user_id}")
    builder.button(text="✏️ Ключи пользователя", callback_data=f"admin_user_keys_{user_id}")
    builder.button(text="🗑 Удалить пользователя", callback_data=f"admin_delete_user_{user_id}")
    builder.button(text="⬅️ К списку", callback_data="admin_users")
    builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")

    builder.adjust(2, 2, 1, 2, 1, 2)
    return builder.as_markup()

def create_keys_management_keyboard(keys: list[dict], page: int = 0, gift_keys: list[dict] | None = None) -> InlineKeyboardMarkup:
    """Клавиатура списка ключей пользователя (раздел 'Мои ключи') с пагинацией."""
    builder = InlineKeyboardBuilder()
    items_per_page = 5
    gift_keys = gift_keys or []

    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    current_keys = keys[start_idx:end_idx]

    if current_keys:
        for key in current_keys:
            num = display_key_number(key)
            kid = key.get('key_id')
            expiry_date = datetime.fromisoformat(key['expiry_date'])
            status_icon = "✅" if expiry_date > datetime.now() else "❌"

            user_key_name = key.get('user_key_name')
            if user_key_name:
                button_text = f"{status_icon} #{num} {user_key_name}"
            else:
                host_name = key.get('host_name', 'Неизвестный хост')
                button_text = f"{status_icon} Ключ #{num} ({host_name}) (до {expiry_date.strftime('%d.%m.%Y')})"

            builder.button(text=button_text, callback_data=f"show_key_{kid}")
    else:
        builder.button(text="Ключей нет", callback_data="noop")

    builder.adjust(1)

    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"keys_page_{page-1}"))
    if end_idx < len(keys):
        nav_buttons.append(InlineKeyboardButton(text="Вперед ➡️", callback_data=f"keys_page_{page+1}"))
    if nav_buttons:
        builder.row(*nav_buttons)

    if len(keys) > 10:
        builder.row(InlineKeyboardButton(text="🔍 Найти ключ", callback_data="search_my_keys"))

    if gift_keys:
        gift_label = f"🎁 Отправленные подарки ({len(gift_keys)})"
        builder.row(InlineKeyboardButton(text=gift_label, callback_data="sent_gifts"))

    builder.row(InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_to_main_menu"))

    return builder.as_markup()


def create_sent_gifts_keyboard(gift_keys: list[dict], page: int = 0) -> InlineKeyboardMarkup:
    """Клавиатура раздела «Отправленные подарки»."""
    builder = InlineKeyboardBuilder()
    items_per_page = 5

    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    current_keys = gift_keys[start_idx:end_idx]

    if current_keys:
        for key in current_keys:
            kid = key.get('key_id')
            expiry_date = datetime.fromisoformat(key['expiry_date'])
            status_icon = "✅" if expiry_date > datetime.now() else "❌"
            user_key_name = key.get('user_key_name')
            if user_key_name:
                button_text = f"{status_icon} 🎁 {user_key_name}"
            else:
                host_name = key.get('host_name', '...')
                button_text = f"{status_icon} 🎁 Подарок #{display_key_number(key)} ({host_name})"
            builder.button(text=button_text, callback_data=f"show_key_{kid}")
    else:
        builder.button(text="Нет отправленных подарков", callback_data="noop")

    builder.adjust(1)

    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"gift_keys_page_{page-1}"))
    if end_idx < len(gift_keys):
        nav_buttons.append(InlineKeyboardButton(text="Вперед ➡️", callback_data=f"gift_keys_page_{page+1}"))
    if nav_buttons:
        builder.row(*nav_buttons)

    builder.row(InlineKeyboardButton(text="⬅️ К моим ключам", callback_data="manage_keys"))

    return builder.as_markup()


def create_admin_user_keys_keyboard(user_id: int, keys: list[dict], page: int = 0) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    items_per_page = 8  # В админке можно чуть больше, кнопки короче
    
    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    current_keys = keys[start_idx:end_idx]

    if current_keys:
        for k in current_keys:
            kid = k.get('key_id')
            host = k.get('host_name') or '—'
            email = k.get('key_email') or '—'
            user_key_name = k.get('user_key_name')
            expiry_date = datetime.fromisoformat(k['expiry_date'])
            
            # Если есть пользовательское название, показываем его вместо email
            if user_key_name:
                title = f"#{kid} • {user_key_name} • {host} (до {expiry_date.strftime('%d.%m.%Y')})"
            else:
                # Иначе показываем email как раньше
                title = f"#{kid} • {host} • {email[:20]}"
            
            builder.button(text=title, callback_data=f"admin_edit_key_{kid}")
    else:
        builder.button(text="Ключей нет", callback_data="noop")

    builder.adjust(1)

    # Кнопки навигации (только если страниц больше одной)
    nav_buttons = []
    if page > 0:
        # Используем префикс admin_user_keys_ для совместимости с хендлером ниже
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Пред.", callback_data=f"admin_user_keys_{user_id}_{page-1}"))
    if end_idx < len(keys):
        nav_buttons.append(InlineKeyboardButton(text="След. ➡️", callback_data=f"admin_user_keys_{user_id}_{page+1}"))
    
    if nav_buttons:
        builder.row(*nav_buttons)

    # Кнопка поиска (показываем, если ключей > 10)
    if len(keys) > 10:
        builder.row(InlineKeyboardButton(text="🔍 Найти ключ", callback_data=f"admin_search_user_keys_{user_id}"))

    # Кнопка возврата
    builder.row(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"admin_view_user_{user_id}"))
    
    return builder.as_markup()

def create_admin_key_actions_keyboard(key_id: int, user_id: int | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Добавить дни", callback_data=f"admin_key_extend_{key_id}")
    builder.button(text="🗑 Удалить ключ", callback_data=f"admin_key_delete_{key_id}")
    builder.button(text="⬅️ Назад к ключам", callback_data=f"admin_key_back_{key_id}")
    if user_id is not None:
        builder.button(text="👤 Перейти к пользователю", callback_data=f"admin_view_user_{user_id}")
        builder.adjust(2, 2)
    else:
        builder.adjust(2, 1)
    return builder.as_markup()

def create_admin_delete_key_confirm_keyboard(key_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Подтвердить удаление", callback_data=f"admin_key_delete_confirm_{key_id}")
    builder.button(text="❌ Отмена", callback_data=f"admin_key_delete_cancel_{key_id}")
    builder.adjust(1)
    return builder.as_markup()

def create_cancel_keyboard(callback: str = "admin_cancel") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data=callback)
    return builder.as_markup()


def create_admin_cancel_keyboard() -> InlineKeyboardMarkup:
    return create_cancel_keyboard("admin_cancel")


def create_admin_promo_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Создать промокод", callback_data="admin_promo_create")
    builder.button(text="📋 Список промокодов", callback_data="admin_promo_list")
    builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")
    builder.adjust(1)
    return builder.as_markup()


def create_admin_promo_discount_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="% Процент", callback_data="admin_promo_discount_percent")
    builder.button(text="₽ Фиксированная", callback_data="admin_promo_discount_amount")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(2, 1)
    return builder.as_markup()

def create_admin_promo_code_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔄 Сгенерировать автоматически", callback_data="admin_promo_code_auto")
    builder.button(text="✍️ Ввести вручную", callback_data="admin_promo_code_custom")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(1, 1, 1)
    return builder.as_markup()

def create_admin_promo_limit_keyboard(kind: str) -> InlineKeyboardMarkup:

    prefix = "admin_promo_limit_total_" if kind == "total" else "admin_promo_limit_user_"
    builder = InlineKeyboardBuilder()
    builder.button(text="♾ Без лимита", callback_data=f"{prefix}inf")
    for v in (1, 5, 10, 50, 100):
        builder.button(text=str(v), callback_data=f"{prefix}{v}")
    builder.button(text="✍️ Другое число", callback_data=f"{prefix}custom")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(2, 3, 1, 1)
    return builder.as_markup()

def create_admin_promo_valid_from_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⏱ Сейчас", callback_data="admin_promo_valid_from_now")
    builder.button(text="🗓 Сегодня 00:00", callback_data="admin_promo_valid_from_today")
    builder.button(text="🗓 Завтра 00:00", callback_data="admin_promo_valid_from_tomorrow")
    builder.button(text="➡️ Пропустить", callback_data="admin_promo_valid_from_skip")
    builder.button(text="✍️ Другая дата", callback_data="admin_promo_valid_from_custom")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(2, 2, 2)
    return builder.as_markup()

def create_admin_promo_valid_until_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="+1 день", callback_data="admin_promo_valid_until_plus1d")
    builder.button(text="+7 дней", callback_data="admin_promo_valid_until_plus7d")
    builder.button(text="+30 дней", callback_data="admin_promo_valid_until_plus30d")
    builder.button(text="➡️ Пропустить", callback_data="admin_promo_valid_until_skip")
    builder.button(text="✍️ Другая дата", callback_data="admin_promo_valid_until_custom")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(3, 2, 1)
    return builder.as_markup()

def create_admin_promo_description_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➡️ Пропустить", callback_data="admin_promo_desc_skip")
    builder.button(text="✍️ Ввести текст", callback_data="admin_promo_desc_custom")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(1)
    return builder.as_markup()


def create_admin_promo_segment_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Обычный (без ограничения)", callback_data="admin_promo_segment_none")
    builder.button(text="Нет активной подписки", callback_data="admin_promo_segment_no_sub")
    builder.button(text="Мин. сумма покупок", callback_data="admin_promo_segment_min_spent")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(1)
    return builder.as_markup()


def create_admin_promo_plans_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Все тарифы", callback_data="admin_promo_plans_all")
    builder.button(text="Ввести ID тарифов", callback_data="admin_promo_plans_custom")
    builder.button(text="❌ Отмена", callback_data="admin_cancel")
    builder.adjust(1)
    return builder.as_markup()

def create_broadcast_parse_mode_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔤 Без форматирования", callback_data="broadcast_pm_none")
    builder.button(text="🌐 HTML", callback_data="broadcast_pm_html")
    builder.button(text="✏️ MarkdownV2", callback_data="broadcast_pm_md2")
    builder.button(text="❌ Отмена", callback_data="cancel_broadcast")
    builder.adjust(1)
    return builder.as_markup()


def create_broadcast_options_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Добавить кнопку", callback_data="broadcast_add_button")
    builder.button(text="➡️ Пропустить", callback_data="broadcast_skip_button")
    builder.button(text="❌ Отмена", callback_data="cancel_broadcast")
    builder.adjust(2, 1)
    return builder.as_markup()

def create_broadcast_confirmation_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Отправить всем", callback_data="confirm_broadcast")
    builder.button(text="❌ Отмена", callback_data="cancel_broadcast")
    builder.adjust(2)
    return builder.as_markup()

def create_broadcast_cancel_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data="cancel_broadcast")
    return builder.as_markup()

def create_about_keyboard(channel_url: str | None, terms_url: str | None, privacy_url: str | None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    channel = _normalize_url(channel_url or "")
    terms = _normalize_url(terms_url or "")
    privacy = _normalize_url(privacy_url or "")
    if channel:
        builder.button(text="📰 Наш канал", url=channel)
    if terms:
        builder.button(text="📄 Условия использования", url=terms)
    if privacy:
        builder.button(text="🔒 Политика конфиденциальности", url=privacy)
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()
    
def create_support_keyboard(support_user: str | None = None) -> InlineKeyboardMarkup:
    """Кнопка техподдержки (всегда ведёт на фиксированный URL)."""
    builder = InlineKeyboardBuilder()
    if SUPPORT_URL:
        builder.button(text=(get_setting("btn_support_text") or "🆘 Поддержка"), url=SUPPORT_URL)
    else:
        builder.button(text=(get_setting("btn_support_text") or "🆘 Поддержка"), callback_data="support_menu")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_support_bot_link_keyboard(support_bot_username: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if SUPPORT_URL:
        builder.button(text="🆘 Открыть поддержку", url=SUPPORT_URL)
    else:
        builder.button(text="🆘 Открыть поддержку", callback_data="support_menu")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_inactive_usage_reminder_keyboard(connection_string: str | None) -> InlineKeyboardMarkup:
    """Клавиатура для напоминания, если пользователь не подключил устройство."""
    builder = InlineKeyboardBuilder()

    show_connect = (get_setting("key_info_show_connect_device") or "true").strip().lower() == "true"
    show_howto = (get_setting("key_info_show_howto") or "false").strip().lower() == "true"

    if show_connect:
        if connection_string:
            builder.button(text="🔗 Подключить устройство", url=connection_string)
        else:
            # fallback: открыть список ключей
            builder.button(text="🔗 Подключить устройство", callback_data="manage_keys")

    if show_howto:
        builder.button(text=(get_setting("btn_howto_text") or "❓ Как использовать"), callback_data="howto_vless")

    support_url = _get_notifications_support_url()
    if support_url:
        builder.button(text="🆘 Поддержка", url=support_url)
    else:
        # Нет настроенного URL поддержки — используем внутреннее меню поддержки,
        # чтобы не отправлять Telegram кнопку без url/callback_data (иначе он отклоняет весь запрос).
        builder.button(text="🆘 Поддержка", callback_data="support_menu")
    builder.button(text="🏠 Личный кабинет", callback_data="back_to_main_menu")

    builder.adjust(1)
    return builder.as_markup()

def create_support_menu_keyboard(has_external: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✍️ Новое обращение", callback_data="support_new_ticket")
    builder.button(text="📨 Мои обращения", callback_data="support_my_tickets")
    if has_external:
        builder.button(text="🆘 Внешняя поддержка", callback_data="support_external")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_tickets_list_keyboard(tickets: list[dict]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if tickets:
        for t in tickets:
            title = f"#{t['ticket_id']} • {t.get('status','open')}"
            if t.get('subject'):
                title += f" • {t['subject'][:20]}"
            builder.button(text=title, callback_data=f"support_view_{t['ticket_id']}")
    builder.button(text="⬅️ Назад", callback_data="support_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_ticket_actions_keyboard(ticket_id: int, is_open: bool = True) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if is_open:
        builder.button(text="💬 Ответить", callback_data=f"support_reply_{ticket_id}")
        builder.button(text="✅ Закрыть", callback_data=f"support_close_{ticket_id}")
    builder.button(text="⬅️ К списку", callback_data="support_my_tickets")
    builder.adjust(1)
    return builder.as_markup()

def create_host_selection_keyboard(hosts: list, action: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for host in hosts:
        callback_data = f"select_host_{action}_{host['host_name']}"
        builder.button(text=host['host_name'], callback_data=callback_data)
    builder.button(text="⬅️ Назад", callback_data="manage_keys" if action == 'new' else "back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_plans_keyboard(plans: list[dict], action: str, host_name: str, key_id: int = 0) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for plan in plans:
        callback_data = f"buy_{host_name}_{plan['plan_id']}_{action}_{key_id}"

        # Показываем только дни (duration_days, иначе months*30)
        days = 0
        try:
            days = int(plan.get('duration_days') or 0)
        except Exception:
            days = 0

        if not days:
            try:
                months = int(plan.get('months') or 0)
            except Exception:
                months = 0
            if months:
                days = months * 30

        dur_txt = f"{days} {_ru_days(days)}" if days else "—"

        try:
            price_val = float(plan.get('price') or 0)
        except Exception:
            price_val = 0.0

        # По настройке тарифа можно показывать название в списке покупок
        show_name = False
        try:
            meta_raw = plan.get('metadata')
            meta = json.loads(meta_raw) if meta_raw else {}
            show_name = bool(meta.get('show_name_in_tariffs'))
        except Exception:
            show_name = False

        if show_name:
            pname = str(plan.get('plan_name') or '').strip()
            if len(pname) > 24:
                pname = pname[:21] + '…'
            if pname:
                builder.button(text=f"{pname} • {dur_txt} - {price_val:.0f} RUB", callback_data=callback_data)
            else:
                builder.button(text=f"{dur_txt} - {price_val:.0f} RUB", callback_data=callback_data)
        else:
            builder.button(text=f"{dur_txt} - {price_val:.0f} RUB", callback_data=callback_data)

    back_callback = "manage_keys" if action == "extend" else "buy_new_key"
    builder.button(text="⬅️ Назад", callback_data=back_callback)
    builder.adjust(1)
    return builder.as_markup()


def create_payment_method_keyboard(
    payment_methods: dict,
    action: str,
    key_id: int,
    show_balance: bool | None = None,
    main_balance: float | None = None,
    referral_balance: float | None = None,
    price: float | None = None,
    promo_applied: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    def _label(setting_key: str, fallback: str) -> str:
        try:
            val = (get_setting(setting_key) or "").strip()
        except Exception:
            val = ""
        return val or fallback

    pm = {
        "yookassa": bool((get_setting("yookassa_shop_id") or "") and (get_setting("yookassa_secret_key") or "")),
        "heleket": bool((get_setting("heleket_merchant_id") or "") and (get_setting("heleket_api_key") or "")),
        "platega": bool((get_setting("platega_merchant_id") or "") and (get_setting("platega_secret") or "")),
        "rollypay": bool((get_setting("rollypay_api_key") or "").strip() and (get_setting("rollypay_signing_secret") or "").strip()),
        "cryptobot": bool(get_setting("cryptobot_token") or ""),
        "tonconnect": bool((get_setting("ton_wallet_address") or "") and (get_setting("tonapi_key") or "")),
        "yoomoney": ((get_setting("yoomoney_enabled") or "false").strip().lower() == "true"),

        "stars": ((get_setting("stars_enabled") or "false").strip().lower() == "true"),
    }


    if show_balance:
        label = _label("payment_label_balance", "💼 Оплатить с баланса")
        if main_balance is not None:
            try:
                label += f" ({main_balance:.0f} RUB)"
            except Exception:
                pass
        builder.button(text=label, callback_data="pay_balance")

    if referral_balance is not None and referral_balance > 0:
        ref_label = "💎 Реферальным балансом"
        try:
            ref_label += f" ({referral_balance:.0f} RUB)"
        except Exception:
            pass
        builder.button(text=ref_label, callback_data="pay_referral_balance")


    if pm.get("yookassa"):
        if (get_setting("sbp_enabled") or '').strip().lower() in ('true','1','on','yes','y'):
            builder.button(text=_label("payment_label_yookassa_sbp", "🏦 СБП / Банковская карта"), callback_data="pay_yookassa")
        else:
            builder.button(text=_label("payment_label_yookassa_card", "🏦 Банковская карта"), callback_data="pay_yookassa")

    if pm.get("platega"):
        builder.button(text=_label("payment_label_platega", "💳 Platega"), callback_data="pay_platega")
    if pm.get("rollypay"):
        builder.button(text=_label("payment_label_rollypay", "💳 СБП"), callback_data="pay_rollypay")



    if pm.get("cryptobot"):
        builder.button(text=_label("payment_label_cryptobot", "💎 Криптовалюта"), callback_data="pay_cryptobot")
    elif pm.get("heleket"):
        builder.button(text=_label("payment_label_heleket", "💎 Криптовалюта"), callback_data="pay_heleket")
    if pm.get("tonconnect"):
        callback_data_ton = "pay_tonconnect"
        logger.info(f"Creating TON button with callback_data: '{callback_data_ton}'")
        builder.button(text=_label("payment_label_tonconnect", "🪙 TON Connect"), callback_data=callback_data_ton)
    if pm.get("stars"):
        builder.button(text=_label("payment_label_stars", "⭐ Telegram Stars"), callback_data="pay_stars")
    if pm.get("yoomoney"):
        builder.button(text=_label("payment_label_yoomoney", "🏦 Банковская карта"), callback_data="pay_yoomoney")


    if not promo_applied:
        builder.button(text="🎟 Ввести промокод", callback_data="enter_promo_code")

    email_prompt_enabled = (get_setting("payment_email_prompt_enabled") or "false").strip().lower() == "true"
    if email_prompt_enabled:
        builder.button(text="⬅️ Назад", callback_data="back_to_email_prompt")
    else:
        builder.button(text="⬅️ Назад к тарифам", callback_data="back_to_plans")
    builder.adjust(1)
    return builder.as_markup()


def create_skip_email_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➡️ Продолжить без почты", callback_data="skip_email")
    builder.button(text="⬅️ Назад к тарифам", callback_data="back_to_plans")
    builder.adjust(1)
    return builder.as_markup()

def create_stars_invoice_keyboard() -> InlineKeyboardMarkup:
    """Кнопки под системной Pay ⭐: сначала Pay (требование Telegram), затем Назад."""
    builder = InlineKeyboardBuilder()
    builder.button(text="Оплатить ⭐", pay=True)
    builder.button(text="⬅️ Назад", callback_data="payment_stars_back")
    builder.adjust(1)
    return builder.as_markup()


def create_ton_connect_keyboard(connect_url: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🚀 Открыть кошелек", url=connect_url)
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_payment_keyboard(payment_url: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Перейти к оплате", url=payment_url)
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_yoomoney_payment_keyboard(payment_url: str, payment_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Перейти к оплате", url=payment_url)
    builder.button(text="🔄 Проверить оплату", callback_data=f"check_pending:{payment_id}")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_yookassa_payment_keyboard(payment_url: str, payment_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Перейти к оплате", url=payment_url)
    builder.button(text="🔄 Проверить оплату", callback_data=f"check_yookassa:{payment_id}")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_platega_payment_keyboard(payment_url: str, payment_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Перейти к оплате", url=payment_url)
    builder.button(text="🔄 Проверить оплату", callback_data=f"check_platega:{payment_id}")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()


def create_rollypay_payment_keyboard(payment_url: str, payment_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Перейти к оплате", url=payment_url)
    builder.button(text="🔄 Проверить оплату", callback_data=f"check_rollypay:{payment_id}")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()


def create_cryptobot_payment_keyboard(payment_url: str, invoice_id: int | str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Перейти к оплате", url=payment_url)
    builder.button(text="🔄 Проверить оплату", callback_data=f"check_crypto_invoice:{invoice_id}")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_topup_payment_method_keyboard(payment_methods: dict) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    def _label(setting_key: str, fallback: str) -> str:
        try:
            val = (get_setting(setting_key) or "").strip()
        except Exception:
            val = ""
        return val or fallback

    pm = {
        "yookassa": bool((get_setting("yookassa_shop_id") or "") and (get_setting("yookassa_secret_key") or "")),
        "heleket": bool((get_setting("heleket_merchant_id") or "") and (get_setting("heleket_api_key") or "")),
        "platega": bool((get_setting("platega_merchant_id") or "") and (get_setting("platega_secret") or "")),
        "rollypay": bool((get_setting("rollypay_api_key") or "").strip() and (get_setting("rollypay_signing_secret") or "").strip()),
        "cryptobot": bool(get_setting("cryptobot_token") or ""),
        "tonconnect": bool((get_setting("ton_wallet_address") or "") and (get_setting("tonapi_key") or "")),
        "yoomoney": ((get_setting("yoomoney_enabled") or "false").strip().lower() == "true"),
        "stars": ((get_setting("stars_enabled") or "false").strip().lower() == "true"),
    }

    if pm.get("yookassa"):
        if (get_setting("sbp_enabled") or '').strip().lower() in ('true','1','on','yes','y'):
            builder.button(text=_label("payment_label_yookassa_sbp", "🏦 СБП / Банковская карта"), callback_data="topup_pay_yookassa")
        else:
            builder.button(text=_label("payment_label_yookassa_card", "🏦 Банковская карта"), callback_data="topup_pay_yookassa")
    if pm.get("platega"):
        builder.button(text=_label("payment_label_platega", "💳 Platega"), callback_data="topup_pay_platega")
    if pm.get("rollypay"):
        builder.button(text=_label("payment_label_rollypay", "💳 СБП"), callback_data="topup_pay_rollypay")


    if pm.get("cryptobot"):
        builder.button(text=_label("payment_label_cryptobot", "💎 Криптовалюта"), callback_data="topup_pay_cryptobot")
    elif pm.get("heleket"):
        builder.button(text=_label("payment_label_heleket", "💎 Криптовалюта"), callback_data="topup_pay_heleket")
    if pm.get("tonconnect"):
        builder.button(text=_label("payment_label_tonconnect", "🪙 TON Connect"), callback_data="topup_pay_tonconnect")
    if pm.get("stars"):
        builder.button(text=_label("payment_label_stars", "⭐ Telegram Stars"), callback_data="topup_pay_stars")
    if pm.get("yoomoney"):
        builder.button(text=_label("payment_label_yoomoney", "🏦 Банковская карта"), callback_data="topup_pay_yoomoney")

    builder.button(text="⬅️ Назад", callback_data="show_profile")
    builder.adjust(1)
    return builder.as_markup()


def create_traffic_packages_keyboard(key_id: int, packages: list[dict]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for pkg in packages:
        pkg_id = pkg.get("package_id")
        try:
            size_gb = float(pkg.get("size_gb") or 0)
        except Exception:
            size_gb = 0.0
        try:
            price = float(pkg.get("price") or 0)
        except Exception:
            price = 0.0
        size_txt = f"{size_gb:.0f}" if size_gb == int(size_gb) else f"{size_gb:g}"
        builder.button(
            text=f"📶 {size_txt} ГБ — {price:.0f} RUB",
            callback_data=f"traffic_gb_pick_{key_id}_{pkg_id}"
        )
    builder.button(text="⬅️ Назад", callback_data=f"show_key_{key_id}")
    builder.adjust(1)
    return builder.as_markup()


def create_traffic_gb_payment_method_keyboard(payment_methods: dict) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    def _label(setting_key: str, fallback: str) -> str:
        try:
            val = (get_setting(setting_key) or "").strip()
        except Exception:
            val = ""
        return val or fallback

    pm = {
        "yookassa": bool((get_setting("yookassa_shop_id") or "") and (get_setting("yookassa_secret_key") or "")),
        "heleket": bool((get_setting("heleket_merchant_id") or "") and (get_setting("heleket_api_key") or "")),
        "platega": bool((get_setting("platega_merchant_id") or "") and (get_setting("platega_secret") or "")),
        "rollypay": bool((get_setting("rollypay_api_key") or "").strip() and (get_setting("rollypay_signing_secret") or "").strip()),
        "cryptobot": bool(get_setting("cryptobot_token") or ""),
        "tonconnect": bool((get_setting("ton_wallet_address") or "") and (get_setting("tonapi_key") or "")),
        "yoomoney": ((get_setting("yoomoney_enabled") or "false").strip().lower() == "true"),
        "stars": ((get_setting("stars_enabled") or "false").strip().lower() == "true"),
    }

    if pm.get("yookassa"):
        if (get_setting("sbp_enabled") or '').strip().lower() in ('true','1','on','yes','y'):
            builder.button(text=_label("payment_label_yookassa_sbp", "🏦 СБП / Банковская карта"), callback_data="trafficgb_pay_yookassa")
        else:
            builder.button(text=_label("payment_label_yookassa_card", "🏦 Банковская карта"), callback_data="trafficgb_pay_yookassa")
    if pm.get("platega"):
        builder.button(text=_label("payment_label_platega", "💳 Platega"), callback_data="trafficgb_pay_platega")
    if pm.get("rollypay"):
        builder.button(text=_label("payment_label_rollypay", "💳 СБП"), callback_data="trafficgb_pay_rollypay")
    if pm.get("cryptobot"):
        builder.button(text=_label("payment_label_cryptobot", "💎 Криптовалюта"), callback_data="trafficgb_pay_cryptobot")
    elif pm.get("heleket"):
        builder.button(text=_label("payment_label_heleket", "💎 Криптовалюта"), callback_data="trafficgb_pay_heleket")
    if pm.get("tonconnect"):
        builder.button(text=_label("payment_label_tonconnect", "🪙 TON Connect"), callback_data="trafficgb_pay_tonconnect")
    if pm.get("stars"):
        builder.button(text=_label("payment_label_stars", "⭐ Telegram Stars"), callback_data="trafficgb_pay_stars")
    if pm.get("yoomoney"):
        builder.button(text=_label("payment_label_yoomoney", "🏦 Банковская карта"), callback_data="trafficgb_pay_yoomoney")

    builder.button(text="💼 Оплатить с баланса", callback_data="trafficgb_pay_balance")
    builder.button(text="💎 Реферальным балансом", callback_data="trafficgb_pay_referral_balance")
    builder.button(text="⬅️ Отмена", callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()


def create_lte_packages_keyboard(key_id: int, packages: list[dict], lte_label: str = "LTE") -> InlineKeyboardMarkup:
    """Пакеты докупки независимого LTE-пула (premium-ноды 💰)."""
    pool_name = (lte_label or "LTE").strip() or "LTE"
    builder = InlineKeyboardBuilder()
    for pkg in packages:
        pkg_id = pkg.get("package_id")
        try:
            size_gb = float(pkg.get("size_gb") or 0)
        except Exception:
            size_gb = 0.0
        try:
            price = float(pkg.get("price") or 0)
        except Exception:
            price = 0.0
        size_txt = f"{size_gb:.0f}" if size_gb == int(size_gb) else f"{size_gb:g}"
        builder.button(
            text=f"💰 {size_txt} ГБ {pool_name} — {price:.0f} RUB",
            callback_data=f"lte_gb_pick_{key_id}_{pkg_id}"
        )
    builder.button(text="⬅️ Назад", callback_data=f"show_key_{key_id}")
    builder.adjust(1)
    return builder.as_markup()


def create_lte_gb_payment_method_keyboard(payment_methods: dict) -> InlineKeyboardMarkup:
    """Выбор способа оплаты докупки LTE-пула (полный аналог create_traffic_gb_payment_method_keyboard,
    но с callback-префиксом ltegb_pay_*)."""
    builder = InlineKeyboardBuilder()

    def _label(setting_key: str, fallback: str) -> str:
        try:
            val = (get_setting(setting_key) or "").strip()
        except Exception:
            val = ""
        return val or fallback

    pm = {
        "yookassa": bool((get_setting("yookassa_shop_id") or "") and (get_setting("yookassa_secret_key") or "")),
        "heleket": bool((get_setting("heleket_merchant_id") or "") and (get_setting("heleket_api_key") or "")),
        "platega": bool((get_setting("platega_merchant_id") or "") and (get_setting("platega_secret") or "")),
        "rollypay": bool((get_setting("rollypay_api_key") or "").strip() and (get_setting("rollypay_signing_secret") or "").strip()),
        "cryptobot": bool(get_setting("cryptobot_token") or ""),
        "tonconnect": bool((get_setting("ton_wallet_address") or "") and (get_setting("tonapi_key") or "")),
        "yoomoney": ((get_setting("yoomoney_enabled") or "false").strip().lower() == "true"),
        "stars": ((get_setting("stars_enabled") or "false").strip().lower() == "true"),
    }

    if pm.get("yookassa"):
        if (get_setting("sbp_enabled") or '').strip().lower() in ('true','1','on','yes','y'):
            builder.button(text=_label("payment_label_yookassa_sbp", "🏦 СБП / Банковская карта"), callback_data="ltegb_pay_yookassa")
        else:
            builder.button(text=_label("payment_label_yookassa_card", "🏦 Банковская карта"), callback_data="ltegb_pay_yookassa")
    if pm.get("platega"):
        builder.button(text=_label("payment_label_platega", "💳 Platega"), callback_data="ltegb_pay_platega")
    if pm.get("rollypay"):
        builder.button(text=_label("payment_label_rollypay", "💳 СБП"), callback_data="ltegb_pay_rollypay")
    if pm.get("cryptobot"):
        builder.button(text=_label("payment_label_cryptobot", "💎 Криптовалюта"), callback_data="ltegb_pay_cryptobot")
    elif pm.get("heleket"):
        builder.button(text=_label("payment_label_heleket", "💎 Криптовалюта"), callback_data="ltegb_pay_heleket")
    if pm.get("tonconnect"):
        builder.button(text=_label("payment_label_tonconnect", "🪙 TON Connect"), callback_data="ltegb_pay_tonconnect")
    if pm.get("stars"):
        builder.button(text=_label("payment_label_stars", "⭐ Telegram Stars"), callback_data="ltegb_pay_stars")
    if pm.get("yoomoney"):
        builder.button(text=_label("payment_label_yoomoney", "🏦 Банковская карта"), callback_data="ltegb_pay_yoomoney")

    builder.button(text="💼 Оплатить с баланса", callback_data="ltegb_pay_balance")
    builder.button(text="💎 Реферальным балансом", callback_data="ltegb_pay_referral_balance")
    builder.button(text="⬅️ Отмена", callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()


def create_main_reset_payment_method_keyboard(payment_methods: dict) -> InlineKeyboardMarkup:
    """Выбор способа оплаты разовой платной перезагрузки основного пула трафика."""
    builder = InlineKeyboardBuilder()

    def _label(setting_key: str, fallback: str) -> str:
        try:
            val = (get_setting(setting_key) or "").strip()
        except Exception:
            val = ""
        return val or fallback

    pm = {
        "yookassa": bool((get_setting("yookassa_shop_id") or "") and (get_setting("yookassa_secret_key") or "")),
        "heleket": bool((get_setting("heleket_merchant_id") or "") and (get_setting("heleket_api_key") or "")),
        "platega": bool((get_setting("platega_merchant_id") or "") and (get_setting("platega_secret") or "")),
        "rollypay": bool((get_setting("rollypay_api_key") or "").strip() and (get_setting("rollypay_signing_secret") or "").strip()),
        "cryptobot": bool(get_setting("cryptobot_token") or ""),
        "tonconnect": bool((get_setting("ton_wallet_address") or "") and (get_setting("tonapi_key") or "")),
        "yoomoney": ((get_setting("yoomoney_enabled") or "false").strip().lower() == "true"),
        "stars": ((get_setting("stars_enabled") or "false").strip().lower() == "true"),
    }

    if pm.get("yookassa"):
        builder.button(text=_label("payment_label_yookassa_card", "🏦 Банковская карта"), callback_data="mainreset_pay_yookassa")
    if pm.get("platega"):
        builder.button(text=_label("payment_label_platega", "💳 Platega"), callback_data="mainreset_pay_platega")
    if pm.get("cryptobot"):
        builder.button(text=_label("payment_label_cryptobot", "💎 Криптовалюта"), callback_data="mainreset_pay_cryptobot")
    elif pm.get("heleket"):
        builder.button(text=_label("payment_label_heleket", "💎 Криптовалюта"), callback_data="mainreset_pay_heleket")
    if pm.get("tonconnect"):
        builder.button(text=_label("payment_label_tonconnect", "🪙 TON Connect"), callback_data="mainreset_pay_tonconnect")
    if pm.get("stars"):
        builder.button(text=_label("payment_label_stars", "⭐ Telegram Stars"), callback_data="mainreset_pay_stars")
    if pm.get("yoomoney"):
        builder.button(text=_label("payment_label_yoomoney", "🏦 Банковская карта"), callback_data="mainreset_pay_yoomoney")

    builder.button(text="💼 Оплатить с баланса", callback_data="mainreset_pay_balance")
    builder.button(text="💎 Реферальным балансом", callback_data="mainreset_pay_referral_balance")
    builder.button(text="⬅️ Отмена", callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()


def create_search_keys_cancel_keyboard() -> InlineKeyboardMarkup:
    """Клавиатура для отмены поиска ключей пользователя."""
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data="cancel_search_keys")
    return builder.as_markup()


def create_rename_key_keyboard(key_id: int, has_name: bool = False) -> InlineKeyboardMarkup:
    """Клавиатура для переименования ключа."""
    builder = InlineKeyboardBuilder()
    if has_name:
        builder.button(text="🗑️ Удалить название", callback_data=f"remove_key_name_{key_id}")
    builder.button(text="❌ Отмена", callback_data=f"cancel_rename_key_{key_id}")
    builder.adjust(1)
    return builder.as_markup()


def create_search_keys_results_keyboard(keys: list, page: int = 0) -> InlineKeyboardMarkup:
    """Клавиатура с результатами поиска ключей."""
    builder = InlineKeyboardBuilder()
    items_per_page = 5
    
    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    current_keys = keys[start_idx:end_idx]

    if current_keys:
        for key in current_keys:
            num = display_key_number(key)
            expiry_date = datetime.fromisoformat(key['expiry_date'])
            status_icon = "✅" if expiry_date > datetime.now() else "❌"
            
            # Если есть пользовательское название, показываем его
            user_key_name = key.get('user_key_name')
            if user_key_name:
                button_text = f"{status_icon} #{num} {user_key_name}"
            else:
                # Иначе показываем полную информацию как раньше
                host_name = key.get('host_name', 'Неизвестный хост')
                button_text = f"{status_icon} Ключ #{num} ({host_name}) (до {expiry_date.strftime('%d.%m.%Y')})"
            
            builder.button(text=button_text, callback_data=f"show_key_{key['key_id']}")

    builder.adjust(1)

    # Кнопки пагинации
    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"search_keys_page_{page-1}"))
    if end_idx < len(keys):
        nav_buttons.append(InlineKeyboardButton(text="Вперед ➡️", callback_data=f"search_keys_page_{page+1}"))
    
    if nav_buttons:
        builder.row(*nav_buttons)

    builder.row(InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_search_keys"))
    
    return builder.as_markup()

def create_admin_search_keys_cancel_keyboard() -> InlineKeyboardMarkup:
    """Клавиатура для отмены поиска ключей администратором."""
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data="admin_cancel_search_keys")
    return builder.as_markup()

def create_admin_search_keys_results_keyboard(keys: list, page: int = 0, user_id: int | None = None) -> InlineKeyboardMarkup:
    """Клавиатура с результатами поиска ключей (для админа)."""
    builder = InlineKeyboardBuilder()
    items_per_page = 5
    
    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    current_keys = keys[start_idx:end_idx]

    if current_keys:
        for i, key in enumerate(current_keys):
            num = start_idx + i + 1
            key_id = key.get('key_id')
            email = (key.get('key_email') or '—')
            host_name = key.get('host_name', 'Неизвестный хост')
            
            try:
                expiry_date = datetime.fromisoformat(key['expiry_date'])
                expiry_str = expiry_date.strftime('%d.%m.%Y')
            except Exception:
                expiry_str = '—'
            
            button_text = f"#{key_id} • {email[:20]} • {host_name}"
            builder.button(text=button_text, callback_data=f"admin_edit_key_{key_id}")

    builder.adjust(1)

    # Кнопки пагинации
    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"admin_search_keys_page_{page-1}"))
    if end_idx < len(keys):
        nav_buttons.append(InlineKeyboardButton(text="Вперед ➡️", callback_data=f"admin_search_keys_page_{page+1}"))
    
    if nav_buttons:
        builder.row(*nav_buttons)

    # Кнопка отмены (если это поиск в списке конкретного пользователя, возвращаем к нему)
    if user_id is not None:
        builder.row(InlineKeyboardButton(text="⬅️ К пользователю", callback_data=f"admin_view_user_{user_id}"))
    else:
        builder.row(InlineKeyboardButton(text="❌ Отмена", callback_data="admin_cancel_search_keys"))
    
    return builder.as_markup()

def create_gifts_management_keyboard(gifts: list, page: int = 0) -> InlineKeyboardMarkup:
    """Клавиатура для управления неактивными подарками."""
    builder = InlineKeyboardBuilder()
    items_per_page = 5
    
    start_idx = page * items_per_page
    end_idx = start_idx + items_per_page
    current_gifts = gifts[start_idx:end_idx]

    if current_gifts:
        for gift in current_gifts:
            gift_id = gift.get('gift_id')
            num = display_key_number(gift) or gift_id
            host_name = gift.get('host_name', 'Неизвестный хост')
            is_activated = gift.get('is_activated', False)
            status_icon = "✅" if is_activated else "⏳"
            
            button_text = f"{status_icon} Подарок #{num} ({host_name})"
            builder.button(text=button_text, callback_data=f"show_gift_{gift_id}")

    builder.adjust(1)

    # Кнопки пагинации
    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"gifts_page_{page-1}"))
    if end_idx < len(gifts):
        nav_buttons.append(InlineKeyboardButton(text="Вперед ➡️", callback_data=f"gifts_page_{page+1}"))
    
    if nav_buttons:
        builder.row(*nav_buttons)

    # Кнопка меню
    builder.row(InlineKeyboardButton(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu"))
    
    return builder.as_markup()

def create_gift_info_keyboard(gift_id: int, key_id: int, is_activated: bool = False, connection_string: str | None = None, devices_list: list | None = None, gift_link: str | None = None) -> InlineKeyboardMarkup:
    """Клавиатура для информации о подарке (как обычный ключ, но без продления)."""
    builder = InlineKeyboardBuilder()
    
    # Если подарок не активирован и есть ссылка, добавляем кнопку для отправки ссылки
    if not is_activated and gift_link:
        builder.button(text="🎁 Отправить ссылку подарка", callback_data=f"send_gift_link_{gift_id}")
    
    show_connect = (get_setting("key_info_show_connect_device") or "true").strip().lower() == "true"
    show_howto = (get_setting("key_info_show_howto") or "false").strip().lower() == "true"

    if show_connect and connection_string:
        builder.button(text="🔗 Подключить устройство", url=connection_string)
    if show_howto:
        builder.button(text=(get_setting("btn_howto_text") or "❓ Как использовать"), callback_data=f"howto_vless_{key_id}")
    builder.button(text="📱 Показать QR-код", callback_data=f"show_qr_{key_id}")
    
    # Добавляем кнопки для удаления подключённых устройств
    if devices_list:
        for device in devices_list:
            hwid = device.get('hwid', '')
            device_model = device.get('deviceModel') or "Устройство"
            platform = device.get('platform')
            
            # Формируем название для кнопки
            if platform and platform.strip():
                device_name = f"{platform} ({device_model})"
            else:
                device_name = device_model
            
            button_text = f"❌ Удалить: {device_name}"
            if len(button_text) > 64:  # Telegram limit
                button_text = f"❌ Удалить {platform or 'устройство'}"
            
            builder.button(text=button_text, callback_data=f"delete_device_{key_id}_{hwid}")

    # "Активировать себе" — специально отделена пустой строкой-разделителем от кнопок выше,
    # чтобы её было сложнее нажать случайно вместо соседних кнопок.
    if not is_activated:
        builder.button(text="➖➖➖➖➖➖➖➖➖➖", callback_data="noop")
        builder.button(text="🎁 Активировать себе", callback_data=f"activate_own_gift_{gift_id}")

    # Кнопка удаления подарка (если не активирован)
    if not is_activated:
        builder.button(text="🗑️ Удалить подарок", callback_data=f"delete_gift_{gift_id}")
    
    builder.button(text="⬅️ Назад к подаркам", callback_data="show_inactive_gifts")
    builder.adjust(1)
    return builder.as_markup()

def create_key_info_keyboard(key_id: int, connection_string: str | None = None, devices_list: list | None = None, gift_code: str | None = None, gift_id: int | None = None, show_traffic_topup: bool = False, show_lte_topup: bool = False, show_main_reset: bool = False, auto_renew: bool = False, lte_label: str = "LTE") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    
    builder.button(text="➕ Продлить этот ключ", callback_data=f"extend_key_{key_id}")

    if show_traffic_topup:
        builder.button(text="📶 Докупить ГБ", callback_data=f"traffic_gb_start_{key_id}")

    if show_lte_topup:
        pool_name = (lte_label or "LTE").strip() or "LTE"
        builder.button(text=f"💰 Докупить {pool_name}", callback_data=f"lte_gb_start_{key_id}")

    if show_main_reset:
        builder.button(text="♻️ Сбросить основной", callback_data=f"main_reset_start_{key_id}")

    show_connect = (get_setting("key_info_show_connect_device") or "true").strip().lower() == "true"
    show_howto = (get_setting("key_info_show_howto") or "false").strip().lower() == "true"

    if show_connect and connection_string:
        builder.button(text="🔗 Подключить устройство", url=connection_string)
    if show_howto:
        builder.button(text=(get_setting("btn_howto_text") or "❓ Как использовать"), callback_data=f"howto_vless_{key_id}")
    builder.button(text="📱 Показать QR-код", callback_data=f"show_qr_{key_id}")
    
    # Добавляем кнопки для удаления подключённых устройств
    if devices_list:
        for device in devices_list:
            hwid = device.get('hwid', '')
            device_model = device.get('deviceModel') or "Устройство"
            platform = device.get('platform')
            
            # Формируем название для кнопки
            if platform and platform.strip():
                device_name = f"{platform} ({device_model})"
            else:
                device_name = device_model
            
            button_text = f"❌ Удалить: {device_name}"
            if len(button_text) > 64:  # Telegram limit
                button_text = f"❌ Удалить {platform or 'устройство'}"
            
            builder.button(text=button_text, callback_data=f"delete_device_{key_id}_{hwid}")
    
    # Кнопка отправки ссылки подарка (если это подарочный ключ)
    if gift_code and gift_id:
        builder.button(text="🎁 Отправить ссылку подарка", callback_data=f"send_gift_link_{gift_id}")
    
    ar_text = "🔄 Авто-продление: ВКЛ ✓" if auto_renew else "⏸ Авто-продление: ВЫКЛ"
    builder.button(text=ar_text, callback_data=f"auto_renew_key_{key_id}")

    # Кнопка переименования ключа (для всех ключей)
    builder.button(text="📝 Переименовать ключ", callback_data=f"rename_key_{key_id}")
    
    builder.button(text="⬅️ Назад к списку ключей", callback_data="manage_keys")
    builder.adjust(1)
    return builder.as_markup()
def create_howto_vless_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📱 Android", callback_data="howto_android")
    builder.button(text="📱 iOS", callback_data="howto_ios")
    builder.button(text="💻 Windows", callback_data="howto_windows")
    builder.button(text="🐧 Linux", callback_data="howto_linux")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(2, 2, 1)
    return builder.as_markup()

def create_howto_vless_keyboard_key(key_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📱 Android", callback_data=f"howto_android_{key_id}")
    builder.button(text="📱 iOS", callback_data=f"howto_ios_{key_id}")
    builder.button(text="💻 Windows", callback_data=f"howto_windows_{key_id}")
    builder.button(text="🐧 Linux", callback_data=f"howto_linux_{key_id}")
    builder.button(text="⬅️ Назад к ключу", callback_data=f"show_key_{key_id}")
    builder.adjust(2, 2, 1)
    return builder.as_markup()

def create_back_to_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    return builder.as_markup()

def create_profile_keyboard(
    show_notification_toggle: bool = False,
    notifications_enabled: bool = True,
    gifts_count: int | None = None,
    auto_renew_any_enabled: bool = False,
    show_auto_renew_toggle: bool = False,
    phone_label: str | None = None,
    show_phone_delete: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=(get_setting("btn_topup_text") or "💳 Пополнить баланс"), callback_data="top_up_start")

    # Переключатель автопродления всех ключей
    if show_auto_renew_toggle:
        ar_text = "🔄 Авто-продление: ВЫКЛ всё" if auto_renew_any_enabled else "🔄 Авто-продление: ВКЛ всё"
        builder.button(text=ar_text, callback_data="toggle_auto_renew_profile")
    
    # Кнопка для переключения уведомлений об истечении ключей
    if show_notification_toggle:
        button_text = "🔔 Отключить уведомления" if notifications_enabled else "🔕 Включить уведомления"
        builder.button(text=button_text, callback_data="toggle_expiry_notifications")

    if phone_label:
        builder.button(text=phone_label, callback_data="profile_phone")
    if show_phone_delete:
        builder.button(text="🗑 Удалить телефон", callback_data="profile_phone_delete")
    builder.button(text=(get_setting("btn_back_to_menu_text") or "⬅️ Назад в меню"), callback_data="back_to_main_menu")
    builder.adjust(1)
    return builder.as_markup()

def create_welcome_keyboard(channel_url: str | None, is_subscription_forced: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    
    if channel_url and is_subscription_forced:
        builder.button(text="📢 Перейти в канал", url=channel_url)
        builder.button(text="✅ Я подписался", callback_data="check_subscription_and_agree")
    elif channel_url:
        builder.button(text="📢 Наш канал (не обязательно)", url=channel_url)
        builder.button(text="✅ Принимаю условия", callback_data="check_subscription_and_agree")
    else:
        builder.button(text="✅ Принимаю условия", callback_data="check_subscription_and_agree")
        
    builder.adjust(1)
    return builder.as_markup()

def get_main_menu_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="🏠 В главное меню", callback_data="show_main_menu")

def get_buy_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="💳 Купить подписку", callback_data="buy_vpn")


def create_admin_users_pick_keyboard(users: list[dict], page: int = 0, page_size: int = 10, action: str = "gift") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    start = page * page_size
    end = start + page_size
    for u in users[start:end]:
        user_id = u.get('telegram_id') or u.get('user_id') or u.get('id')
        username = u.get('username') or '—'
        title = f"{user_id} • @{username}" if username != '—' else f"{user_id}"
        builder.button(text=title, callback_data=f"admin_{action}_pick_user_{user_id}")
    total = len(users)
    have_prev = page > 0
    have_next = end < total
    if have_prev:
        builder.button(text="⬅️ Назад", callback_data=f"admin_{action}_pick_user_page_{page-1}")
    if have_next:
        builder.button(text="Вперёд ➡️", callback_data=f"admin_{action}_pick_user_page_{page+1}")
    builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")
    rows = [1] * len(users[start:end])
    tail = []
    if have_prev or have_next:
        tail.append(2 if (have_prev and have_next) else 1)
    tail.append(1)
    builder.adjust(*(rows + tail if rows else ([2] if (have_prev or have_next) else []) + [1]))
    return builder.as_markup()

def create_admin_hosts_pick_keyboard(hosts: list[dict], action: str = "gift") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if hosts:
        for h in hosts:
            name = h.get('host_name')
            if action == "speedtest":

                builder.button(text=name, callback_data=f"admin_{action}_pick_host_{name}")
                builder.button(text="🛠 Автоустановка", callback_data=f"admin_speedtest_autoinstall_{name}")
            else:
                builder.button(text=name, callback_data=f"admin_{action}_pick_host_{name}")
    else:
        builder.button(text="Хостов нет", callback_data="noop")

    if action == "speedtest":
        builder.button(text="🚀 Запустить для всех", callback_data="admin_speedtest_run_all")
        builder.button(text="🔌 SSH цели", callback_data="admin_speedtest_ssh_targets")
    builder.button(text="⬅️ Назад", callback_data=f"admin_{action}_back_to_users")

    if action == "speedtest":
        rows = [2] * (len(hosts) if hosts else 1)

        tail = [2, 1]
    else:
        rows = [1] * (len(hosts) if hosts else 1)
        tail = [1]
    builder.adjust(*(rows + tail))
    return builder.as_markup()


def create_admin_ssh_targets_keyboard(ssh_targets: list[dict]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if ssh_targets:
        for t in ssh_targets:
            name = t.get('target_name')

            try:
                digest = hashlib.sha1((name or '').encode('utf-8', 'ignore')).hexdigest()
            except Exception:
                digest = hashlib.sha1(str(name).encode('utf-8', 'ignore')).hexdigest()

            builder.button(text=name, callback_data=f"stt:{digest}")
            builder.button(text="🛠 Автоустановка", callback_data=f"stti:{digest}")
    else:
        builder.button(text="SSH-целей нет", callback_data="noop")

    builder.button(text="🚀 Запустить для всех", callback_data="admin_speedtest_run_all_targets")
    builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")

    rows = [2] * (len(ssh_targets) if ssh_targets else 1)
    rows.extend([1, 1])
    builder.adjust(*rows)
    return builder.as_markup()

def create_admin_keys_for_host_keyboard(
    host_name: str,
    keys: list[dict],
    page: int = 0,
    page_size: int = 10,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    total = len(keys or [])
    if not keys:
        builder.button(text="Ключей на хосте нет", callback_data="noop")
        builder.button(text="⬅️ К выбору хоста", callback_data="admin_hostkeys_back_to_hosts")
        builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")
        builder.adjust(1)
        return builder.as_markup()

    start = max(page, 0) * page_size
    end = start + page_size
    page_items = keys[start:end]

    for k in page_items:
        kid = k.get('key_id')
        email = (k.get('key_email') or '—')
        expiry_raw = k.get('expiry_date') or '—'

        try:
            dt = datetime.fromisoformat(str(expiry_raw))
            expiry = dt.strftime('%d.%m.%Y')
        except Exception:
            expiry = str(expiry_raw)[:10]

        title = f"#{kid} • {email[:18]} • {expiry}"
        builder.button(text=title, callback_data=f"admin_edit_key_{kid}")

    have_prev = start > 0
    have_next = end < total
    if have_prev:
        builder.button(text="⬅️ Назад", callback_data=f"admin_hostkeys_page_{page-1}")
    if have_next:
        builder.button(text="Вперёд ➡️", callback_data=f"admin_hostkeys_page_{page+1}")

    # Кнопка поиска (показываем, если ключей > 10)
    if total > 10:
        builder.button(text="🔍 Найти ключ", callback_data="admin_search_all_keys")

    builder.button(text="⬅️ К выбору хоста", callback_data="admin_hostkeys_back_to_hosts")
    builder.button(text="⬅️ В админ-меню", callback_data="admin_menu")

    rows = [1] * len(page_items)
    tail = []
    if have_prev or have_next:
        tail.append(2 if (have_prev and have_next) else 1)
    if total > 10:
        tail.append(1)
    tail.append(2)
    builder.adjust(*(rows + tail if rows else tail))
    return builder.as_markup()

def create_admin_months_pick_keyboard(action: str = "gift") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for m in (1, 3, 6, 12):
        builder.button(text=f"{m} мес.", callback_data=f"admin_{action}_pick_months_{m}")
    builder.button(text="⬅️ Назад", callback_data=f"admin_{action}_back_to_hosts")
    builder.adjust(2, 2, 1)
    return builder.as_markup()


def create_dynamic_keyboard(
    menu_type: str,
    user_keys: list = None,
    trial_available: bool = False,
    is_admin: bool = False,
    *,
    show_create_bot: bool = True,
    show_partner_cabinet: bool = False,
    gifts_count: int | None = None,
) -> InlineKeyboardMarkup:
    """Create a keyboard based on database configuration"""
    try:
        button_configs = get_button_configs(menu_type)

        # === Franchise: inject buttons into main menu even when using dynamic config ===
        if menu_type == "main_menu" and button_configs:
            existing_callbacks = {cfg.get("callback_data") for cfg in button_configs}
            try:
                min_row = min(int(cfg.get("row_position", 0) or 0) for cfg in button_configs)
                max_row = max(int(cfg.get("row_position", 0) or 0) for cfg in button_configs)
            except Exception:
                min_row = 0
                max_row = 0

            if show_partner_cabinet and "partner_cabinet" not in existing_callbacks:
                button_configs = list(button_configs) + [
                    {
                        "button_id": "partner_cabinet",
                        "text": "📊 Личный кабинет",
                        "callback_data": "partner_cabinet",
                        "url": None,
                        "row_position": min_row - 1,
                        "column_position": 0,
                        "sort_order": -1000,
                        "button_width": 2,
                        "is_active": 1,
                    }
                ]

            if show_create_bot and "factory_create_bot" not in existing_callbacks:
                # Ленивый импорт для избежания циклической зависимости
                from shop_bot.webhook_server.app import franchise_settings as franchise_enabled
                
                # Проверяем, включена ли франшиза
                if franchise_enabled():
                    # Place the "Create bot" button ABOVE the "Admin" button (if it exists in config).
                    admin_rows: list[int] = []
                    for cfg in button_configs:
                        cb = cfg.get("callback_data")
                        bid = cfg.get("button_id")
                        if cb == "admin_menu" or bid == "admin":
                            try:
                                admin_rows.append(int(cfg.get("row_position", 0) or 0))
                            except Exception:
                                pass

                    target_row = (min(admin_rows) - 1) if admin_rows else (max_row + 1)

                    button_configs = list(button_configs) + [
                        {
                            "button_id": "factory_create_bot",
                            "text": "🤖 Создать бота",
                            "callback_data": "factory_create_bot",
                            "url": None,
                            "row_position": target_row,
                            "column_position": 0,
                            "sort_order": 1000,
                            "button_width": 1,
                            "is_active": 1,
                        }
                    ]

        # Группировка админ-меню:
        # - «Система» -> тест скорости / мониторинг / бэкап / восстановление
        # - «Настройки» -> администраторы / тарифы / триал
        if menu_type == "admin_menu" and button_configs:
            system_actions = {"admin_speedtest", "admin_monitor", "admin_backup_db", "admin_restore_db"}
            settings_actions = {"admin_admins_menu", "admin_plans", "admin_trial"}
            # Удаляем старые кнопки из главного админ-меню
            removed_rows = [cfg.get("row_position", 2) for cfg in button_configs if cfg.get("callback_data") in (system_actions | settings_actions)]
            target_row = min(removed_rows) if removed_rows else 2

            filtered = [cfg for cfg in button_configs if cfg.get("callback_data") not in (system_actions | settings_actions)]

            # Не дублируем, если пользователь уже добавил свои кнопки
            existing_callbacks = {cfg.get("callback_data") for cfg in filtered}
            if "admin_system_menu" not in existing_callbacks:
                filtered.append({
                    "button_id": "system_menu",
                    "text": "🖥 Система",
                    "callback_data": "admin_system_menu",
                    "url": None,
                    "row_position": target_row,
                    "column_position": 0,
                    "sort_order": 100,
                    "button_width": 1,
                    "is_active": 1,
                })
            if "admin_settings_menu" not in existing_callbacks:
                filtered.append({
                    "button_id": "settings_menu",
                    "text": "⚙️ Настройки",
                    "callback_data": "admin_settings_menu",
                    "url": None,
                    "row_position": target_row,
                    "column_position": 1,
                    "sort_order": 101,
                    "button_width": 1,
                    "is_active": 1,
                })
            button_configs = filtered


        # Ensure inactive-usage reminders (notifications) are reachable from the admin settings menu.
        if menu_type == "admin_settings_menu" and button_configs:
            existing_callbacks = {cfg.get("callback_data") for cfg in button_configs}
            if "admin_notifications_menu" not in existing_callbacks:
                try:
                    max_row = max(int(cfg.get("row_position", 0) or 0) for cfg in button_configs)
                except Exception:
                    max_row = 0
                button_configs = list(button_configs) + [
                    {
                        "button_id": "notifications",
                        "text": "🔔 Уведомления",
                        "callback_data": "admin_notifications_menu",
                        "url": None,
                        "row_position": max_row + 1,
                        "column_position": 0,
                        "sort_order": 998,
                        "button_width": 1,
                        "is_active": 1,
                    }
                ]

        # Ensure the button constructor is always reachable from the admin settings menu.
        if menu_type == "admin_settings_menu" and button_configs:
            existing_callbacks = {cfg.get("callback_data") for cfg in button_configs}
            if "admin_btn_constructor" not in existing_callbacks:
                try:
                    max_row = max(int(cfg.get("row_position", 0) or 0) for cfg in button_configs)
                except Exception:
                    max_row = 0
                button_configs = list(button_configs) + [
                    {
                        "button_id": "button_constructor",
                        "text": "🧩 Конструктор кнопок",
                        "callback_data": "admin_btn_constructor",
                        "url": None,
                        "row_position": max_row + 1,
                        "column_position": 0,
                        "sort_order": 999,
                        "button_width": 1,
                        "is_active": 1,
                    }
                ]

        # Ensure LTE / traffic reset settings are always reachable from the admin settings menu.
        if menu_type == "admin_settings_menu" and button_configs:
            existing_callbacks = {cfg.get("callback_data") for cfg in button_configs}
            if "admin_lte_settings_menu" not in existing_callbacks:
                try:
                    max_row = max(int(cfg.get("row_position", 0) or 0) for cfg in button_configs)
                except Exception:
                    max_row = 0
                button_configs = list(button_configs) + [
                    {
                        "button_id": "lte_settings",
                        "text": "💰 LTE / Сброс трафика",
                        "callback_data": "admin_lte_settings_menu",
                        "url": None,
                        "row_position": max_row + 1,
                        "column_position": 0,
                        "sort_order": 997,
                        "button_width": 1,
                        "is_active": 1,
                    }
                ]

        
        if not button_configs:
            logger.warning(f"No button configs found for {menu_type}, using fallback")

            if menu_type == "main_menu":
                return create_main_menu_keyboard(
                    user_keys or [],
                    trial_available,
                    is_admin,
                    show_create_bot=show_create_bot,
                    show_partner_cabinet=show_partner_cabinet,
                    gifts_count=gifts_count,
                )
            elif menu_type == "admin_menu":
                return create_admin_menu_keyboard()
            elif menu_type == "profile_menu":
                return create_profile_keyboard()
            elif menu_type == "support_menu":
                return create_support_menu_keyboard()
            elif menu_type == "admin_system_menu":
                return create_admin_system_menu_keyboard()
            elif menu_type == "admin_settings_menu":
                return create_admin_settings_menu_keyboard()
            else:
                return create_back_to_menu_keyboard()

        builder = InlineKeyboardBuilder()

        # Главный нюанс главного меню:
        # - если у пользователя 0 ключей, показываем «Купить ключ» вместо «Мои ключи»
        # - чтобы не было дубля, скрываем отдельную кнопку покупки (если она есть в конфиге)
        # - исключаем подарки из счётчика
        regular_keys = [
            k for k in (user_keys or [])
            if str(k.get('tag') or '').strip().lower() not in ('user_gift', 'gift')
        ]
        if gifts_count is None:
            gift_keys = [
                k for k in (user_keys or [])
                if str(k.get('tag') or '').strip().lower() in ('user_gift', 'gift')
            ]
            gifts_count = len(gift_keys)
        keys_count = len(regular_keys)
        buy_text_setting = (get_setting("btn_buy_key_text") or "🛒 Купить ключ")
        replaced_my_keys_with_buy = False
        has_balance = any(btn.get("callback_data") == "referral_my_balance" for btn in button_configs)
        

        rows: dict[int, list[dict]] = {}
        for config in button_configs:
            row_pos = config.get('row_position', 0)
            rows.setdefault(row_pos, []).append(config)


        layout: list[int] = []
        for row_pos in sorted(rows.keys()):
            original_row = sorted(rows[row_pos], key=lambda x: x.get('column_position', 0))
            included_row: list[dict] = []
            row_buttons_objs: list[InlineKeyboardButton] = []



            for cfg in original_row:
                text = cfg.get('text', '')
                callback_data = cfg.get('callback_data')
                url = cfg.get('url')
                button_id = cfg.get('button_id', '')


                if menu_type == "main_menu" and button_id == "trial" and not trial_available:

                    continue
                

                if menu_type == "main_menu" and button_id == "admin" and not is_admin:

                    continue

                if contests.ui_hidden() and contests.is_contest_callback(callback_data):
                    continue

                if callback_data == "show_referral_program" and not _referrals_enabled():
                    if has_balance:
                        continue
                    # Доступ к уже начисленным средствам остаётся и после отключения.
                    text, callback_data = "💼 Мой баланс", "referral_my_balance"
                    has_balance = True


                # Если ключей нет — меняем «Мои ключи» (по id или по action) на «Купить ключ»
                # (т.к. кнопки могут быть переименованы в админ-панели)
                if menu_type == "main_menu" and user_keys is not None:
                    is_my_keys_btn = (button_id == "my_keys") or (callback_data == "manage_keys")
                    is_buy_btn = (button_id == "buy_key") or (callback_data == "buy_new_key")

                    if is_my_keys_btn and keys_count == 0:
                        text = buy_text_setting
                        callback_data = "buy_new_key"
                        url = None
                        replaced_my_keys_with_buy = True

                    # Если «Мои ключи» уже заменили на покупку — скрываем отдельную кнопку покупки
                    if is_buy_btn and keys_count == 0 and replaced_my_keys_with_buy:
                        continue


                if menu_type == "main_menu" and user_keys is not None:
                    if "({len(user_keys)})" in text:
                        text = text.replace("({len(user_keys)})", f"({keys_count})")
                    if "({gifts_count})" in text:
                        text = text.replace("({gifts_count})", f"({gifts_count})")
                    if "{gifts_count}" in text:
                        text = text.replace("{gifts_count}", str(gifts_count))

                if url:
                    row_buttons_objs.append(InlineKeyboardButton(text=text, url=url))
                    included_row.append(cfg)
                elif callback_data:
                    row_buttons_objs.append(InlineKeyboardButton(text=text, callback_data=callback_data))
                    included_row.append(cfg)


            if not included_row:
                continue

            has_wide = any(int(b.get('button_width', 1) or 1) > 1 for b in included_row)
            if has_wide and row_buttons_objs:
                # В стандартном меню подарок и рефералка делят одну широкую строку.
                builder.row(*row_buttons_objs, width=1)
                layout.extend([1] * len(row_buttons_objs))
            else:

                if len(row_buttons_objs) >= 2:
                    builder.row(row_buttons_objs[0], row_buttons_objs[1])
                    layout.append(2)
                else:
                    builder.row(*row_buttons_objs)
                    layout.append(len(row_buttons_objs))




        return builder.as_markup()
        
    except Exception as e:
        logger.error(f"Error creating dynamic keyboard for {menu_type}: {e}")

        if menu_type == "main_menu":
            return create_main_menu_keyboard(user_keys or [], trial_available, is_admin)
        else:
            return create_back_to_menu_keyboard()

def create_dynamic_main_menu_keyboard(
    user_keys: list,
    trial_available: bool,
    is_admin: bool,
    *,
    show_create_bot: bool = True,
    show_partner_cabinet: bool = False,
    gifts_count: int | None = None,
) -> InlineKeyboardMarkup:
    """Create main menu keyboard using dynamic configuration"""
    return create_dynamic_keyboard(
        "main_menu",
        user_keys,
        trial_available,
        is_admin,
        show_create_bot=show_create_bot,
        show_partner_cabinet=show_partner_cabinet,
        gifts_count=gifts_count,
    )

def create_dynamic_admin_menu_keyboard() -> InlineKeyboardMarkup:
    """Create admin menu keyboard using dynamic configuration"""
    return create_dynamic_keyboard("admin_menu")
def create_dynamic_admin_system_menu_keyboard() -> InlineKeyboardMarkup:
    """Create admin system submenu keyboard using dynamic configuration"""
    return create_dynamic_keyboard("admin_system_menu")


def create_dynamic_admin_settings_menu_keyboard() -> InlineKeyboardMarkup:
    """Create admin settings submenu keyboard using dynamic configuration"""
    return create_dynamic_keyboard("admin_settings_menu")


def create_dynamic_profile_keyboard() -> InlineKeyboardMarkup:
    """Create profile keyboard using dynamic configuration"""
    return create_dynamic_keyboard("profile_menu")

def create_dynamic_support_menu_keyboard() -> InlineKeyboardMarkup:
    """Create support menu keyboard using dynamic configuration"""
    return create_dynamic_keyboard("support_menu")


# === Broadcast additions: button type & action pickers ===
BROADCAST_ACTIONS_MAP = {
    "show_profile": "👤 Профиль",
    "manage_keys": "🔑 Мои ключи",
    "buy_new_key": "🛒 Купить",
    "gift_new_key": "🎁 Подарить ключ",
    "top_up_start": "💳 Пополнить баланс",
    "show_referral_program": "👥 Рефералка",
    "show_help": "🆘 Поддержка",
    "show_about": "ℹ️ О боте",
    "admin_menu": "🛠 Админ-панель",
}

def create_broadcast_button_type_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔗 Кнопка-ссылка", callback_data="broadcast_btn_type_url")
    builder.button(text="⚙️ Кнопка из функционала", callback_data="broadcast_btn_type_action")
    builder.button(text="❌ Отмена", callback_data="cancel_broadcast")
    builder.adjust(2, 1)
    return builder.as_markup()

def create_broadcast_actions_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for cb, title in BROADCAST_ACTIONS_MAP.items():
        builder.button(text=title, callback_data=f"broadcast_action:{cb}")
    builder.button(text="⬅️ Назад (ссылка)", callback_data="broadcast_btn_type_url")
    builder.button(text="❌ Отмена", callback_data="cancel_broadcast")
    builder.adjust(2)
    return builder.as_markup()

# =============================
# Captcha keyboards
# =============================

def create_math_captcha_keyboard() -> InlineKeyboardMarkup:
    """Клавиатура для математической капчи с текстовым полем."""
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отмена", callback_data="cancel_captcha")
    return builder.as_markup()


def create_button_captcha_keyboard(emoji_options: list[str] | None = None) -> InlineKeyboardMarkup:
    """Клавиатура для капчи с выбором кнопки (смайлик или текст).
    
    Args:
        emoji_options: список опций для выбора (если None, используются случайные)
    """
    if not emoji_options:
        # Стандартные опции
        all_emojis = ["😊", "👍", "🔥", "❤️", "⭐", "✅", "🐱", "🤖", "😂", "🎉", "💪", "🚀"]
        emoji_options = random.sample(all_emojis, min(4, len(all_emojis)))
    
    builder = InlineKeyboardBuilder()
    for emoji in emoji_options:
        builder.button(text=emoji, callback_data=f"captcha_answer:{emoji}")
    builder.button(text="❌ Отмена", callback_data="cancel_captcha")
    builder.adjust(4)
    return builder.as_markup()