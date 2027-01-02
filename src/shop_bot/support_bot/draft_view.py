"""Экраны черновика пользователя в Telegram."""
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from html import escape

from aiogram import types

from shop_bot import smart_support, support_refund_policy
from shop_bot.data_manager import database
from shop_bot.data_manager.remnawave_repository import get_setting

from .draft import Draft, FIELDS, FILES, PAGE, PAYMENT_CATEGORIES
from .links import telegram_link


def payment_info(payment: dict) -> str:
    if not payment:
        return "Другой платёж • требуется проверка"
    text = (
        f"{payment['amount']} • {payment['date']}\n"
        f"{payment['method']} • {payment['action']} • {payment['status']}"
    )
    return escape(text)


def profile_info(data: dict) -> str:
    return "\n".join(f"{title}: {escape(data.get(k) or '—')}" for k, title in FIELDS.items())


def _period(draft: Draft) -> dict:
    """Только фактический период выбранного платежа, без догадок по дате счёта."""
    if not draft.payment:
        return {}
    with closing(sqlite3.connect(database.DB_FILE)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT starts_at,auto,paid_at,consent_at,disabled_at FROM support_periods "
            "WHERE payment_id=? AND user_id=?",
            (draft.payment["payment_id"], draft.user_id),
        ).fetchone()
    return dict(row) if row else {}


def refund_terms(draft: Draft, period: dict, auto: bool) -> str:
    lines = [
        "Проверим, был ли предоставлен оплаченный доступ. Если оплата получена, "
        "а предоставить доступ по вине сервиса в разумный срок невозможно, "
        "предусмотрен полный возврат (п. 4.2).",
    ]
    if auto:
        if period.get("auto"):
            msk = support_refund_policy.msk
            lines.append(
                f"Согласие на автопродление: {msk(period.get('consent_at'))}\n"
                f"Списание: {msk(period.get('paid_at'))}\n"
                f"Отключение: {msk(period.get('disabled_at'))}"
            )
        lines.append(
            "Сверим согласие, списание и отключение автопродления. Списание до отключения "
            "по общему правилу не возвращается, кроме п. 4.2 и случаев по закону. "
            "Правило 24 часов для него не действует. Заявка не отменяет автопродление. "
            "Управление: в боте магазина откройте «Мои ключи» → нужный ключ → «Авто-продление»."
        )
    else:
        lines.append(
            "После активации возврат обычно не предусмотрен. Для исключения по п. 4.3 "
            "подайте запрос в течение 24 часов с начала доступа по этой покупке или "
            "новому периоду продления. Это не гарантирует одобрения. Права по закону сохраняются."
        )
        start = period.get("starts_at")
        if start and draft.data.get("reason") != "no_access":
            window = support_refund_policy.window(start, datetime.now(timezone.utc), False)
            lines.append(
                f"Начало периода: {support_refund_policy.msk(start)}.\n"
                f"Срок для исключения: {window['deadline']} включительно. "
                "Даже после него можно сообщить о непредоставлении доступа или иных основаниях по закону."
            )
        else:
            lines.append("Начало доступа и применимые сроки проверит поддержка.")
    if not draft.image_only:
        lines.append(
            "Нужен документ об оплате сервису (п. 4.4). Если платили посреднику, "
            "за возвратом перевода обратитесь к нему. Прямой платёж сервису проверим отдельно (пп. 4.5–4.6)."
        )
    return escape("\n\n".join(lines))


def screen(draft: Draft) -> tuple[str, types.InlineKeyboardMarkup]:
    draft.refresh()
    rows = []
    lines = []
    step, data = draft.step, draft.data

    def button(label, action, value=None):
        return types.InlineKeyboardButton(text=label[:64], callback_data=draft.button(action, value))

    def add(label, action, value=None):
        rows.append([button(label, action, value)])

    def pages(items):
        start = draft.offset
        nav = []
        if start:
            nav.append(button("← Ранее", "page", start - PAGE))
        if start + PAGE < len(items):
            nav.append(button("Далее →", "page", start + PAGE))
        if nav:
            rows.append(nav)

    if draft.existing_ticket_id:
        lines.append(f"<b>Возврат в тикете #{draft.existing_ticket_id}</b>")
    elif draft.category and step != "category":
        lines.append(f"<b>{escape(smart_support.CATEGORIES[draft.category])}</b>")

    if step == "category":
        lines.append("Помощь с оплатой, включая Telegram Stars." if draft.payments_only else "Выберите категорию обращения.")
        for category, label in smart_support.PUBLIC_CATEGORIES.items():
            if not draft.payments_only or category in PAYMENT_CATEGORIES:
                add(label, "category", category)
    elif step == "idea":
        lines.append("Напишите идею одним текстовым сообщением. Сразу передадим её поддержке.")
    elif step == "profile":
        lines.append("Проверьте данные подключения:\n" + profile_info(data))
        if draft.next_field:
            add("Заполнить недостающее", "go", draft.next_field)
        else:
            add("Всё верно", "go", "ping")
        for name, title in FIELDS.items():
            add(f"Изменить: {title}", "go", name)
    elif step == "region_search":
        lines.append("Напишите название региона или его часть. Например, «моск» или «татар».")
    elif step in FIELDS:
        values = smart_support.options(draft.user_id)["catalogs"][step]
        lines.append(f"{FIELDS[step]}: выберите из списка или укажите свой вариант.")
        if step == "region" and values:
            add("Найти регион", "go", "region_search")
        if draft.search:
            query = draft.search.casefold().replace("ё", "е")
            values = [item for item in values if query in item.casefold().replace("ё", "е")]
            lines.append(f"Поиск: {escape(draft.search)}" if values else "Ничего не найдено. Попробуйте другое название.")
        elif len(values) > PAGE:
            lines.append("Для поиска напишите часть названия.")
        if draft.offset >= len(values):
            draft.offset = 0
        if len(values) > PAGE:
            lines.append(f"Страница {draft.offset // PAGE + 1} из {(len(values) + PAGE - 1) // PAGE}")
        for item in values[draft.offset:draft.offset + PAGE]:
            add(item, "field", item)
        pages(values)
        if draft.search:
            add("Сбросить поиск", "reset_search")
        add("Свой вариант", "go", "custom")
    elif step == "custom":
        lines.append(f"{FIELDS[draft.history[-1][0]]}: напишите свой вариант одним сообщением.")
    elif step == "payments":
        opts = smart_support.options(draft.user_id, offset=draft.offset)
        payments = opts["payments"]
        if draft.category == "balance":
            payments = [p for p in payments if p["action"] == "Пополнение баланса"]
        lines.append("Выберите операцию. Время указано по Москве." if payments else "Подходящих операций нет.")
        for n, payment in enumerate(payments, 1):
            lines.append(f"{n}. {payment_info(payment)}")
            add(f"{n}. {payment['amount']} • {payment['date']}", "payment", payment)
        if draft.offset:
            add("Более новые", "page", draft.offset - 2)
        if opts["has_more"]:
            add("Более ранние", "page", draft.offset + 2)
        add("Другой платёж", "go", "other")
    elif step == "other":
        lines.append("Как вы платили? Найдём операцию по документу.")
        add("Внешняя оплата, в том числе Stars", "unknown", False)
        if draft.category != "balance":
            add("Списание с баланса", "unknown", True)
    elif step == "recent":
        lines.append("Обработка оплаты может занять до 5 минут.")
        add("Подожду", "wait")
        add("Всё равно создать обращение", "continue")
    elif step == "keys":
        keys = smart_support.options(draft.user_id)["keys"]
        lines.append("Выберите подписку, к которой относится платёж.")
        for key in keys[draft.offset:draft.offset + PAGE]:
            add(key["label"], "key", key)
        pages(keys)
        add("Нет в списке", "key")
    elif step == "reason":
        if draft.key_label:
            lines.append("Подписка: " + escape(draft.key_label))
        lines.append("Почему вы хотите вернуть средства?")
        for reason, label in smart_support.REASONS.items():
            add(label, "reason", reason)
    elif step in FILES:
        if step == "receipt":
            if draft.key_label:
                lines.append("Подписка: " + escape(draft.key_label))
            if draft.image_only:
                lines.append("Пришлите скриншот истории операций со списанием с баланса (JPG или PNG).")
            elif draft.category == "refund":
                lines.append("Пришлите чек или другой документ о платеже сервису (JPG, PNG или PDF).")
            else:
                lines.append("Пришлите чек об оплате (JPG, PNG или PDF).")
        elif step == "ping":
            program = data["program"]
            guides = smart_support.PING_GUIDES
            lines.append(f"<b>Как измерить пинг в {escape(program)}</b>")
            lines.append(guides.get(program.casefold(), guides["default"]) + "\n" + smart_support.PING_RESULT)
            lines.append("Пришлите снимок сюда (JPG или PNG). Если не получается, этот шаг можно пропустить.")
            add("Пропустить, я не знаю", "skip_ping")
        else:
            if data.get("skip_ping"):
                lines.append("Проверка пинга пропущена.")
            lines.append("Пришлите скриншот настроек программы (JPG или PNG).")
        lines.append("До 10 МБ. Можно добавить комментарий в подпись.")
        if step in draft.files:
            add("Оставить прежний файл", "keep")
    elif step == "review":
        if draft.category == "connection":
            lines.append(profile_info(data))
            if data.get("skip_ping"):
                lines.append("Проверка пинга пропущена.")
                add("Добавить скриншот пинга", "go", "ping")
        else:
            lines.append(payment_info(draft.payment))
            if draft.key_label:
                lines.append("Подписка: " + escape(draft.key_label))
            if data.get("reason"):
                lines.append("Причина: " + escape(smart_support.REASONS[data["reason"]]))
            if draft.reuse_receipt:
                lines.append(f"📎 Используем чек из обращения #{draft.existing_ticket_id}. Повторная загрузка не нужна.")
            elif draft.payment.get("verified_debit"):
                lines.append("Запись о списании с баланса приложится автоматически.")
        for name in draft.files:
            lines.append(f"📎 {FILES[name]}")
            add(f"Заменить: {FILES[name]}", "go", name)
        if data.get("text"):
            text = data["text"]
            lines.append("Комментарий: " + escape(text[:800] + ("…" if len(text) > 800 else "")))
            add("Убрать комментарий", "clear_text")
        lines.append("Проверьте данные. По желанию отправьте комментарий текстом или нажмите «Отправить».")
        add("Отправить", "submit")

    if draft.category == "refund" and step in ("receipt", "review"):
        period = _period(draft)
        auto = bool(period.get("auto") or data.get("reason") == "auto" or draft.payment.get("action") == "Автопродление")
        lines.append(refund_terms(draft, period, auto))
        if auto:
            url = telegram_link(get_setting("telegram_bot_username"))
            if url:
                rows.append([types.InlineKeyboardButton(text="Управление автопродлением в магазине", url=url)])
    nav = []
    if draft.history:
        nav.append(button("⬅️ Назад", "back"))
    nav.append(button("Отмена", "cancel"))
    rows.append(nav)
    return "\n\n".join(lines), types.InlineKeyboardMarkup(inline_keyboard=rows)
