"""Статус пользователя, переименование ключа, транзакции, поиск.

Выделено из webapp/handlers.py: определения перенесены побайтово,
порядок регистрации маршрутов сохранён.
"""


# Импорт значением, а не через _link_namespace(): эти имена нужны уже в
# момент импорта — в декораторах маршрутов, аннотациях и значениях по
# умолчанию, то есть раньше, чем пакет успевает связать пространства имён.
# Модули-владельцы маршрутов не регистрируют, поэтому их ранний импорт
# порядок маршрутов не сдвигает.
from shop_bot.webapp.web_router._app import app
from shop_bot.webapp.web_router._core import KEYS_SEARCH_RATE_LIMIT, limiter
from shop_bot.webapp.web_router.models import (
    DeleteAllDevicesRequest,
    KeysLiveStateRequest,
    PersonalKeyRequest,
    RenameKeyRequest,
    SearchKeysRequest,
)


from fastapi import Request
from shop_bot.data_manager.remnawave_repository import get_user_keys

KEYS_LIVE_STATE_RATE_LIMIT = "20/minute"


@app.get("/api/user-status")
async def api_user_status(request: Request):
    try:
        user = _require_authenticated_user(request)
        if not user:
            return _unauthorized()
        user_id = int(user["telegram_id"])
            
        keys = get_user_keys(user_id)
        formatted_keys = []
        if keys:
            keys = _sort_keys_newest_first(_personal_keys(keys))
            await _enrich_keys_live(keys)
            formatted_keys = [_process_key_data(k) for k in keys]
        
        return {
            "ok": True,
            "keys": formatted_keys,
            "balance": float(user.get("balance") or 0.0),
            "total_spent": float(user.get("total_spent") or 0.0),
        }
    except Exception as e:
        logger.error(f"User status error: {e}")
        return {"ok": False, "error": "Не удалось выполнить запрос"}


@app.post("/api/key/personal")
async def api_key_personal(req: PersonalKeyRequest, request: Request):
    try:
        user = _resolve_user_from_request_token({"token": req.token}, request)
        if not user or user.get("is_banned"):
            return {"ok": False, "error": "Access denied"}
        from shop_bot.data_manager.remnawave_repository import set_key_personal

        ok, error = set_key_personal(int(user["telegram_id"]), req.key_id, bool(req.personal))
        if ok:
            return {"ok": True, "personal": bool(req.personal)}
        return {"ok": False, "error": error or "Не удалось сохранить отметку"}
    except Exception as e:
        logger.error(f"Error updating personal key: {e}")
        return {"ok": False, "error": "Не удалось сохранить отметку"}


@app.post("/api/key/rename")
async def api_key_rename(req: RenameKeyRequest, request: Request):
    try:
        user = _resolve_user_from_request_token({"token": req.token}, request)
        if not user or user.get('is_banned'):
            return {"ok": False, "error": "Access denied"}

        user_id = user.get("telegram_id")
        from shop_bot.data_manager.remnawave_repository import get_key_by_id, update_key_name
        key = get_key_by_id(req.key_id)
        if not key or key.get("user_id") != user_id:
            return {"ok": False, "error": "Ключ не найден"}

        new_name = req.new_name.strip() if req.new_name else ""
        if new_name and len(new_name) > 30:
            return {"ok": False, "error": "Название слишком длинное (макс. 30 символов)"}

        success = update_key_name(req.key_id, new_name or None)
        if success:
            return {"ok": True}
        return {"ok": False, "error": "Не удалось обновить название"}
    except Exception as e:
        logger.error(f"Error renaming key: {e}")
        return {"ok": False, "error": "Не удалось выполнить запрос"}


@app.post("/api/key/devices/delete-all")
async def api_key_devices_delete_all(req: DeleteAllDevicesRequest, request: Request):
    try:
        user = _resolve_user_from_request_token({"token": req.token}, request)
        if not user or user.get('is_banned'):
            return {"ok": False, "error": "Access denied"}

        user_id = user.get("telegram_id")
        from shop_bot.data_manager.remnawave_repository import get_key_by_id
        from shop_bot.modules import remnawave_api

        key = get_key_by_id(req.key_id)
        if not key or key.get("user_id") != user_id:
            return {"ok": False, "error": "Ключ не найден"}

        uuid_val = key.get("remnawave_user_uuid")
        if not uuid_val:
            return {"ok": False, "error": "Ключ не имеет привязки к серверу"}

        host = req.host_name or key.get("host_name")
        email = key.get("key_email") or key.get("email")
        devices_data = await remnawave_api.get_connected_devices_count(
            uuid_val, host_name=host, email=email
        )
        devices = (devices_data or {}).get("devices") or []

        if not devices:
            return {"ok": True, "deleted": 0}

        deleted = 0
        for d in devices:
            device_id = d.get("hwid") if isinstance(d, dict) else str(d)
            if device_id:
                success = await remnawave_api.delete_user_device(
                    uuid_val, device_id, host_name=host, email=email
                )
                if success:
                    deleted += 1

        return {"ok": True, "deleted": deleted, "total": len(devices)}
    except Exception as e:
        logger.error(f"Error deleting all devices: {e}")
        return {"ok": False, "error": "Не удалось выполнить запрос"}


@app.get("/api/user/transactions")
async def api_user_transactions(
    request: Request,
    page: int = 1,
    per_page: int = 10,
):
    try:
        user = _require_authenticated_user(request)
        if not user:
            return _unauthorized()
        user_id = int(user["telegram_id"])

        from shop_bot.data_manager.remnawave_repository import get_transactions_paginated
        transactions, total = get_transactions_paginated(page=page, per_page=per_page, user_id=user_id)

        status_labels = {
            "pending": "Ожидает оплаты",
            "paid": "Оплачено",
            "success": "Оплачено",
            "succeeded": "Оплачено",
            "completed": "Оплачено",
            "refunded": "Возвращен",
            "partially_refunded": "Частично возвращен",
            "cancelled": "Отменена",
            "canceled": "Отменена",
        }
        safe_txs = []
        for tx in transactions:
            raw_status = (tx.get("status") or "").strip()
            safe_txs.append({
                "transaction_id": tx.get("transaction_id"),
                "payment_id": tx.get("payment_id") or "",
                "provider_transaction_id": tx.get("provider_transaction_id") or "",
                "amount_rub": tx.get("amount_rub"),
                "payment_method": tx.get("payment_method") or "—",
                "status": raw_status,
                "status_label": status_labels.get(raw_status.lower(), raw_status or "—"),
                "created_date": tx.get("created_date"),
                "action_label": tx.get("action_label") or "Оплата",
                "plan_name": tx.get("plan_name") or "—",
                "host_name": tx.get("host_name") or "—",
            })

        return {
            "ok": True,
            "transactions": safe_txs,
            "total": total,
            "page": page,
            "per_page": per_page,
            "has_more": (page * per_page) < total,
        }
    except Exception as e:
        logger.error(f"Error fetching transactions: {e}")
        return {"ok": False, "error": "Не удалось выполнить запрос"}


@app.post("/api/keys/search")
@limiter.limit(KEYS_SEARCH_RATE_LIMIT)
async def api_keys_search(req: SearchKeysRequest, request: Request):
    try:
        user = _resolve_user_from_request_token({"token": req.token}, request)
        if not user or user.get('is_banned'):
            return {"ok": False, "error": "Access denied"}

        user_id = user.get("telegram_id")
        from shop_bot.data_manager.remnawave_repository import search_user_keys_by_email
        q = (req.query or "").strip()
        if not q:
            return {"ok": False, "error": "Запрос поиска пустой"}
        if len(q) < 2:
            return {"ok": False, "error": "Минимум 2 символа для поиска"}
        if len(q) > KEYS_SEARCH_QUERY_MAX_LEN:
            return {"ok": False, "error": "Запрос поиска слишком длинный"}

        keys = search_user_keys_by_email(user_id, q)
        found_keys = keys[:20]
        await _enrich_keys_live(found_keys)
        # Reuse the same card renderer as the main "Мои ключи" list so search
        # results get full parity: same buttons, same data-* event wiring.
        html = _get_profile_keys_html(found_keys) if found_keys else ""
        items = []
        for key in found_keys:
            data = _process_key_data(key)
            items.append({
                "key_id": data.get("key_id"),
                "is_gift": bool(data.get("is_gift")),
                "name": data.get("user_key_name") or data.get("name") or "Подписка",
                "host_name": data.get("host_name") or "",
                "expire_date_str": data.get("expire_date_str") or "",
                "remaining_str": data.get("remaining_str") or "",
                "status_text": data.get("status_text") or "",
            })

        return {"ok": True, "html": html, "items": items, "total": len(found_keys)}
    except Exception as e:
        logger.error(f"Error searching keys: {e}")
        return {"ok": False, "error": "Не удалось выполнить запрос"}


@app.post("/api/keys/live-state")
@limiter.limit(KEYS_LIVE_STATE_RATE_LIMIT)
async def api_keys_live_state(req: KeysLiveStateRequest, request: Request):
    """Актуальное состояние ключей пользователя для уже нарисованных карточек:
    статус автопродления (из БД, общей с ботом) и «подключено / лимит» устройств
    (из панели). Только ключи самого пользователя; идентичность — из токена."""
    try:
        user = _require_authenticated_user(
            request, token=req.token, init_data=req.init_data
        )
        if not user or user.get("is_banned"):
            return _unauthorized()
        keys = [k for k in (get_user_keys(int(user["telegram_id"])) or []) if k.get("key_id") is not None]
        await _enrich_keys_live(keys)
        states = []
        for k in keys:
            data = _process_key_data(k)
            states.append({
                "key_id": int(k["key_id"]),
                "auto_renew": bool(data["auto_renew"]),
                "hwid_info": data["hwid_info"],
                "device_extra_info": data["device_extra_info"],
                "show_device_topup": data["show_device_topup"],
            })
        return {"ok": True, "keys": states}
    except Exception as e:
        logger.error(f"Keys live state error: {e}")
        return {"ok": False, "error": "Не удалось обновить состояние ключей"}


# __all__ — имена, которые пакет раскладывает по остальным модулям, чтобы
# обращение по имени внутри функций разрешалось как до разделения
# (см. __init__.py). Значение берётся из текущей привязки модуля, поэтому
# затенение импортом воспроизводится само.
__all__ = [
    "api_keys_live_state",
    "KEYS_LIVE_STATE_RATE_LIMIT",
    "api_user_status",
    "api_key_rename",
    "api_key_devices_delete_all",
    "api_user_transactions",
    "api_keys_search",
]
