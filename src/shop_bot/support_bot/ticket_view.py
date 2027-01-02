"""Клавиатуры и публичная история обращений Telegram."""
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import types

from shop_bot.smart_support import can_request_refund
from .draft import FILES


def button(text: str, data: str):
    return types.InlineKeyboardButton(text=text, callback_data=data)


def keyboard(*buttons):
    return types.InlineKeyboardMarkup(inline_keyboard=[[b] for b in buttons])


def menu():
    return types.ReplyKeyboardMarkup(
        keyboard=[[types.KeyboardButton(text=text)] for text in (
            "✍️ Новое обращение", "💡 Предложить идею", "📨 Мои обращения"
        )],
        resize_keyboard=True,
    )


def refund_button(ticket_id):
    return button("Оформить возврат", f"support_refund_{ticket_id}")


def refund_invitation(ticket_id):
    from shop_bot.smart_support import REFUND_INVITATION

    return dict(text=f"Тикет #{ticket_id}\n{REFUND_INVITATION}", reply_markup=keyboard(refund_button(ticket_id)))


def actions(ticket):
    tid = ticket["ticket_id"]
    buttons = []
    if ticket["status"] == "open":
        buttons.append(button("💬 Ответить", f"support_reply_{tid}"))
        if can_request_refund(ticket):
            buttons.append(refund_button(tid))
        buttons.append(button("✅ Закрыть", f"support_close_{tid}"))
    buttons.append(button("⬅️ К списку", "support_my_tickets"))
    return buttons


def ticket_list(tickets, page=0):
    start = page * 15
    buttons = []
    for ticket in tickets[start:start + 15]:
        status = "🟢 Открыт" if ticket["status"] == "open" else "🔒 Закрыт"
        title = f"#{ticket['ticket_id']} • {status} • {ticket.get('subject') or 'Без темы'}"
        buttons.append(button(title[:64], f"support_view_{ticket['ticket_id']}"))
    if page:
        buttons.append(button("← Назад", f"support_list_{page - 1}"))
    if len(tickets) > start + 15:
        buttons.append(button("Далее →", f"support_list_{page + 1}"))
    buttons.append(button("✍️ Новое обращение", "support_new_ticket"))
    return ("Ваши обращения:" if tickets else "У вас пока нет обращений."), keyboard(*buttons)


def _date(value):
    try:
        stamp = datetime.fromisoformat(str(value))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone(timedelta(hours=3))).strftime("%d.%m.%Y %H:%M МСК")
    except (ValueError, OverflowError):
        return "—"


def ticket_history(ticket, messages, page=None):
    tid = ticket["ticket_id"]
    subject = ticket.get("subject") or "—"
    status = "🟢 Открыт" if ticket["status"] == "open" else "🔒 Закрыт"
    header = f"🧾 Тикет #{tid} — статус: {status}\nТема: {subject[:300]}"
    if subject.startswith("⭐ "):
        header += "\n⭐ Важно"
    pages = [""]
    for m in messages:
        if m.get("sender") not in ("user", "admin"):
            continue
        who = "Вы" if m["sender"] == "user" else "Поддержка"
        text = f"\n\n{who} ({_date(m.get('created_at'))}):\n{m.get('content') or ''}"
        if m.get("media"):
            text += "\n📎 " + FILES.get(m.get("attachment_kind"), "Вложение")
        if len(pages[-1]) + len(text) > 3400 and pages[-1]:
            pages.append("")
        pages[-1] += text[:3400]
        pages.extend(text[i:i + 3400] for i in range(3400, len(text), 3400))
    page = min(page, len(pages) - 1) if page is not None else len(pages) - 1
    buttons = []
    if page:
        buttons.append(button("← Ранее", f"support_view_{tid}_{page - 1}"))
    if page + 1 < len(pages):
        buttons.append(button("Далее →", f"support_view_{tid}_{page + 1}"))
    return escape(header + pages[page]), keyboard(*buttons, *actions(ticket))
