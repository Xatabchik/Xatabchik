"""Доставка рассылки в Telegram и на почту, если адрес указан."""

from __future__ import annotations

import html
import logging
import re

from shop_bot.data_manager.db.users import is_email_only_user
from shop_bot.modules.email_sender import send_plain_email

logger = logging.getLogger(__name__)

_ANCHOR_RE = re.compile(
    r'(?is)<a\s+[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>'
)
_TAG_RE = re.compile(r"<[^>]+>")
_BREAK_RE = re.compile(r"(?i)<br\s*/?>|</p\s*>")


def html_to_plain(value: str) -> str:
    """Снять HTML-разметку Telegram, оставив текст и адреса ссылок."""

    def _anchor(match: re.Match) -> str:
        label = _TAG_RE.sub("", match.group(2)).strip()
        href = html.unescape(match.group(1)).strip()
        if label and href and label != href:
            return f"{label} ({href})"
        return label or href

    text = _ANCHOR_RE.sub(_anchor, str(value or ""))
    text = _BREAK_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    return html.unescape(text).strip()


def user_email(user: dict | None) -> str:
    return str((user or {}).get("auth_email") or "").strip()


def can_receive_telegram(user: dict | None) -> bool:
    user = user or {}
    user_id = user.get("telegram_id")
    if user.get("is_banned") or user.get("is_unreachable"):
        return False
    if is_email_only_user(user_id):
        return False
    return user_id is not None


def store_broadcast_notification(user_id: int, title: str, body: str) -> bool:
    """Положить текст рассылки в уведомления кабинета."""
    from shop_bot.data_manager import database

    text = str(body or "").strip()
    if not text:
        return False
    try:
        return database.add_cabinet_notification(int(user_id), title or "Рассылка", text) is not None
    except Exception as exc:
        logger.warning("Не удалось сохранить уведомление рассылки для %s: %s", user_id, exc)
        return False


def send_broadcast_email(user: dict | None, subject: str, body: str) -> bool:
    """Отправить текст рассылки на auth_email. False, если адреса нет или письмо не ушло."""
    address = user_email(user)
    text = str(body or "").strip()
    if not address or not text:
        return False
    try:
        return bool(send_plain_email(address, subject or "Рассылка", text))
    except Exception as exc:
        logger.warning("Не удалось отправить рассылку на почту %s: %s", address, exc)
        return False


def bot_broadcast_email_body(message, *, button_text: str | None = None, button_url: str | None = None) -> str:
    """Текст письма для рассылки, запущенной в боте."""
    raw = getattr(message, "text", None) or getattr(message, "caption", None) or ""
    body = html_to_plain(raw)
    lines = [body] if body else []
    if not body and any(
        getattr(message, kind, None)
        for kind in ("photo", "video", "animation", "document", "audio", "voice", "sticker")
    ):
        lines.append("В рассылке есть вложение. Оно доступно в Telegram-боте.")
    label = str(button_text or "").strip()
    url = str(button_url or "").strip()
    if label and url:
        lines.append(f"{label}: {url}")
    elif label:
        lines.append(label)
    return "\n\n".join(lines).strip()
