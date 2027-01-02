"""Доставка в форум только уже принятых обращений и ответов."""
import logging
from html import escape

from aiogram import types

from shop_bot import smart_support
from shop_bot.data_manager.remnawave_repository import (
    get_admin_ids,
    get_setting,
    update_ticket_thread_info,
)
from .draft import Draft, FIELDS, FILES
from .ticket_media import detect_image_kind_bytes

logger = logging.getLogger(__name__)


def topic_name(ticket, author):
    subject = ticket.get("subject") or "Обращение без темы"
    prefix = "🔴 Важно: " if subject.startswith("⭐") else ""
    return f"#{ticket['ticket_id']} {prefix}{subject.lstrip('⭐️ ')[:40]} • от {author}"[:128]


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


async def notify(bot, ticket, user, admin_actions, *, message=None, draft=None, files=None, media=None):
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
                topic = await bot.create_forum_topic(chat_id=chat, name=name)
                thread = topic.message_thread_id
                if not update_ticket_thread_info(tid, str(chat), int(thread)):
                    raise RuntimeError("Не удалось связать тикет с форумом")
            else:
                try:
                    await bot.edit_forum_topic(chat_id=chat, message_thread_id=thread, name=name)
                except Exception:
                    logger.debug("Не удалось обновить заголовок темы %s", tid)
            dest = dict(chat_id=chat, message_thread_id=int(thread))
            safe_header = escape(header[:3300])
            if draft and ticket.get("provider_id"):
                safe_header += f"\nID провайдера: <code>{escape(str(ticket['provider_id']))}</code>"
            await bot.send_message(**dest, text=safe_header, reply_markup=admin_actions(tid))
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
