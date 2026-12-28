"""Отложенные действия: подарок и реферальная ссылка.

Выделено из webapp/handlers.py: определения перенесены побайтово,
порядок регистрации маршрутов сохранён.
"""


# Импорт значением, а не через _link_namespace(): эти имена нужны уже в
# момент импорта — в декораторах маршрутов, аннотациях и значениях по
# умолчанию, то есть раньше, чем пакет успевает связать пространства имён.
# Модули-владельцы маршрутов не регистрируют, поэтому их ранний импорт
# порядок маршрутов не сдвигает.
from shop_bot.webapp.web_router._app import app
from shop_bot.webapp.web_router.models import PendingActionCompleteRequest


from fastapi import Request
from datetime import datetime
from shop_bot.data_manager.attribution import complete_after_login


def _pending_action_public_info(pending: dict) -> dict:
    """Собрать безопасный (без лишних деталей) ответ для UI по pending action —
    для GET .../info (до входа) и как основа для complete (после входа)."""
    from shop_bot.data_manager import database

    action_type = pending.get("action_type")
    now = datetime.utcnow()
    try:
        expires_at = datetime.strptime(str(pending["expires_at"]), "%Y-%m-%d %H:%M:%S")
    except Exception:
        expires_at = None

    if pending.get("consumed_at"):
        return {"ok": False, "valid": False, "action_type": action_type, "error": "already_used",
                "message": "Эта ссылка уже была использована."}
    if expires_at and expires_at < now:
        return {"ok": False, "valid": False, "action_type": action_type, "error": "expired",
                "message": "Срок действия ссылки истёк."}

    if action_type == "gift":
        gift = database.get_gift_by_code(pending.get("gift_code") or "")
        if not gift:
            return {"ok": False, "valid": False, "action_type": action_type, "error": "not_found",
                    "message": "Подарок не найден."}
        if gift.get("is_activated"):
            return {"ok": False, "valid": False, "action_type": action_type, "error": "already_activated",
                    "message": "Этот подарок уже был активирован."}
        return {
            "ok": True, "valid": True, "action_type": "gift",
            "message": "Вам доступен подарок — VPN-ключ будет активирован на ваш аккаунт после входа.",
            "host_name": gift.get("host_name"),
        }

    if action_type == "referral":
        return {
            "ok": True, "valid": True, "action_type": "referral",
            "message": "Вы перешли по приглашению. Оно действует при регистрации нового аккаунта.",
        }

    return {"ok": False, "valid": False, "action_type": action_type, "error": "invalid",
            "message": "Ссылка недействительна."}


@app.get("/api/webapp/pending-actions/info")
async def api_pending_action_info(pending_token: str):
    from shop_bot.data_manager import database
    pending = database.get_pending_action(pending_token)
    if not pending:
        return {"ok": False, "valid": False, "error": "invalid", "message": "Ссылка недействительна."}
    return _pending_action_public_info(pending)


@app.post("/api/webapp/pending-actions/complete")
async def api_pending_action_complete(req: PendingActionCompleteRequest, request: Request):
    """A retry uses the server-side identity and replays the committed outcome."""
    user = _resolve_authenticated_user(req.model_dump(), request)
    if not user:
        return {"ok": False, "error": "unauthorized", "message": "Требуется авторизация."}
    if not req.pending_token:
        return {"ok": False, "error": "invalid", "message": "Ссылка недействительна."}
    result = complete_after_login(int(user["telegram_id"]), req.pending_token)
    status = result.get("status") or result.get("error")
    messages = {
        **_REFERRAL_LINK_MESSAGES,
        "activated": "Подарок успешно активирован! Ключ добавлен в ваш профиль.",
        "already_activated": "Подарок уже активирован на ваш аккаунт.",
        "taken": "Этот подарок уже был активирован.",
        "not_found": "Подарок не найден.",
        "expired": "Срок действия ссылки истёк.",
        "already_used": "Эта ссылка уже была использована.",
        "invalid": "Ссылка недействительна.",
        "access_denied": "Доступ запрещён.",
    }
    return {
        **result,
        "ok": status in ("activated", "already_activated", "linked"),
        "message": messages.get(status, "Не удалось применить ссылку. Попробуйте ещё раз."),
    }


# __all__ — имена, которые пакет раскладывает по остальным модулям, чтобы
# обращение по имени внутри функций разрешалось как до разделения
# (см. __init__.py). Значение берётся из текущей привязки модуля, поэтому
# затенение импортом воспроизводится само.
__all__ = [
    "_pending_action_public_info",
    "api_pending_action_info",
    "api_pending_action_complete",
]
