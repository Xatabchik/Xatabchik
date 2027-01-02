"""Доставка в форум только уже принятых обращений и ответов."""
import asyncio
import logging
from html import escape

from aiogram import types

from shop_bot import smart_support, support_activity
from shop_bot.data_manager.remnawave_repository import (
    get_admin_ids,
    get_setting,
    get_ticket,
    get_user,
    update_ticket_thread_info,
)
from .draft import Draft, FIELDS, FILES
from .ticket_media import detect_image_kind_bytes
from .ticket_view import button

logger = logging.getLogger(__name__)


def topic_name(ticket, author):
    subject = ticket.get("subject") or "Обращение без темы"
    prefix = "🔴 Важно: " if subject.startswith("⭐") else ""
    return f"#{ticket['ticket_id']} {prefix}{subject.lstrip('⭐️ ')[:40]} • от {author}"[:128]


def card_text(header_html, user_id):
    """Только для темы поддержки: заголовок уже экранирован вызывающим кодом."""
    activity = support_activity.recent(user_id)
    if activity is None:
        return header_html + "\n\nНе удалось загрузить ключ и транзакции."
    key = activity["key"]
    lines = [header_html, "", "🔑 <b>Последний ключ</b>"]
    lines.append(escape(f"{key['label']}\n{key['period']}") if key else "Ключей нет")
    lines.extend(["", "🧾 <b>Последние транзакции</b>"])
    for tx in activity["transactions"]:
        lines.append(f"<b>{escape(tx['amount'])}</b> · {escape(tx['status'])} · #{tx['id']}")
        lines.append(escape(f"{tx['action']} · {tx['method']} · {tx['date']}"))
    if not activity["transactions"]:
        lines.append("Транзакций нет")
    return "\n".join(lines)


def admin_actions(ticket_id):
    """Одинаковая карточка темы для обращений из Telegram, кабинета и Mini App."""
    ticket = get_ticket(ticket_id) or {}
    opened = ticket.get("status") == "open"
    rows = [
        [button("✅ Закрыть", f"admin_close_{ticket_id}") if opened
         else button("🔓 Переоткрыть", f"admin_reopen_{ticket_id}")],
        [button("🗑 Удалить", f"admin_delete_{ticket_id}")],
        [button("⭐ Важно", f"admin_star_{ticket_id}"), button("👤 Пользователь", f"admin_user_{ticket_id}"),
         button("📝 Заметка", f"admin_note_{ticket_id}")],
        [button("🗒 Заметки", f"admin_notes_{ticket_id}")],
    ]
    if smart_support.can_invite_refund(ticket):
        label = "✓ Форма возврата открыта" if ticket.get("refund_invited_at") else "Пользователь хочет возврат"
        rows.insert(1, [button(label, f"admin_refund_{ticket_id}")])
    if ticket.get("user_id"):
        if (get_user(ticket["user_id"]) or {}).get("is_banned"):
            rows.append([button("✅ Разбанить", f"admin_unban_user_{ticket_id}")])
        else:
            rows.append([button("🚫 Забанить", f"admin_ban_user_{ticket_id}")])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


async def create_topic(bot, chat, ticket, author):
    topic = await bot.create_forum_topic(chat_id=int(chat), name=topic_name(ticket, author))
    thread = int(topic.message_thread_id)
    if not update_ticket_thread_info(ticket["ticket_id"], str(chat), thread):
        raise RuntimeError("Не удалось связать тикет с форумом")
    return thread


def _summary(draft: Draft):
    lines = [smart_support.CATEGORIES[draft.category]]
    if draft.payment:
        lines.append(" • ".join(str(draft.payment[k]) for k in ("amount", "date", "method", "action", "status")))
    if draft.key_label:
        lines.append("Подписка: " + draft.key_label)
    if draft.data.get("reason"):
        lines.append("Причина: " + smart_support.REASONS[draft.data["reason"]])
    for key, label in FIELDS.items():
        if draft.data.get(key):
            lines.append(f"{label}: {draft.data[key]}")
    if draft.data.get("skip_ping"):
        lines.append(smart_support.PING_SKIPPED)
    lines.append(draft.data.get("text", ""))
    return "\n".join(lines)


async def notify(bot, ticket, user, *, message=None, draft=None, files=None, media=None):
    tid = ticket["ticket_id"]
    author = f"@{user.username}" if user.username else user.full_name or str(user.id)
    is_new = draft and not draft.existing_ticket_id
    title = "🆘 Новое обращение" if is_new else "📩 Новое сообщение"
    body = _summary(draft) if draft else (message.text or message.caption or "")
    header = f"{title} по тикету #{tid} от {author} (ID: {user.id})\nТема: {ticket.get('subject') or '—'}"
    chat = ticket.get("forum_chat_id") or get_setting("support_forum_chat_id")
    thread = ticket.get("message_thread_id")
    if chat:
        try:
            chat = int(chat)
            name = topic_name(ticket, author)
            if not thread:
                thread = await create_topic(bot, chat, ticket, author)
            else:
                try:
                    await bot.edit_forum_topic(chat_id=chat, message_thread_id=thread, name=name)
                except Exception:
                    logger.debug("Не удалось обновить заголовок темы %s", tid)
            dest = dict(chat_id=chat, message_thread_id=int(thread))
            safe_header = escape(header[:2100])
            if draft and ticket.get("provider_id"):
                safe_header += f"\nID провайдера: <code>{escape(str(ticket['provider_id'])[:256])}</code>"
            card = await asyncio.to_thread(card_text, safe_header, ticket["user_id"])
            await bot.send_message(**dest, text=card, reply_markup=admin_actions(tid))
            if message and (media or message.text):
                await bot.copy_message(**dest, from_chat_id=message.chat.id, message_id=message.message_id)
            else:
                for i in range(0, len(body), 4000):
                    await bot.send_message(**dest, text=escape(body[i:i + 4000]))
                for kind, payload in (files or {}).items():
                    ext, _ = detect_image_kind_bytes(payload[:16])
                    document = types.BufferedInputFile(payload, filename=kind + ext)
                    await bot.send_document(**dest, document=document, caption=FILES[kind])
        except Exception:
            logger.exception("Не удалось передать сообщение в форум, тикет #%s", tid)
    for aid in get_admin_ids() or []:
        try:
            await bot.send_message(int(aid), escape(f"{header}\n\n{body}"[:4000]))
        except Exception:
            logger.warning("Не удалось уведомить администратора о тикете #%s", tid)
