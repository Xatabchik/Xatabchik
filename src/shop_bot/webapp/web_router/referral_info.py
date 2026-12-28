"""Сводка и обезличенная статистика реферальной программы."""

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import shop_bot.data_manager.remnawave_repository as rw_repo
from shop_bot.data_manager import referral_tiers as tiers
from shop_bot.data_manager.remnawave_repository import get_setting
from shop_bot.webapp.site_settings import normalize_origin, public_base_url
from shop_bot.webapp.web_router._app import app


async def _referral_request(request: Request):
    try:
        data = await request.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if any(data.get(key) is not None and not isinstance(data[key], str) for key in ("token", "init_data")):
        return None, data
    return _require_authenticated_user(request, data=data), data


def _public_level(level):
    if level is None:
        return None
    return {key: level[key] for key in ("id", "name", "emoji", "threshold", "percentage")}


@app.post("/api/user/referral-info")
async def api_user_referral_info(request: Request):
    user, _ = await _referral_request(request)
    if not user:
        return _unauthorized()

    uid = user["telegram_id"]
    stats = await run_in_threadpool(tiers.summary, uid)
    bot_username = (get_setting("telegram_bot_username") or "").strip().lstrip("@")
    webapp_domain = public_base_url(normalize_origin(get_setting("webapp_domain")))
    bot_link = f"https://t.me/{bot_username}?start=ref_{uid}" if bot_username else ""
    webapp_link = f"{webapp_domain}/ref/{uid}" if webapp_domain else ""
    share_text = (get_setting("referral_share_text") or "").strip() or (
        "🌐Обход глушилок и блокировок на любом устройстве! 😊"
    )

    # При отключении программы оставляем доступ к заработанным средствам.
    result = {
        "ok": True,
        "enabled": stats["enabled"],
        "mode": stats["mode"],
        "bot_link": bot_link if stats["enabled"] else "",
        "webapp_link": webapp_link if stats["enabled"] else "",
        "share_text": share_text if stats["enabled"] else "",
        "count": stats["total_count"],
        "earned": stats["earned"],
        "available": stats["available"],
        "has_open_request": rw_repo.has_open_referral_withdrawal_request(uid),
    }
    if stats["enabled"] and stats["mode"] == "tiered":
        result.update({key: stats[key] for key in (
            "active_count", "total_count", "percentage", "override",
            "grace_until", "earned_month", "withdrawn",
        )})
        result["level"] = _public_level(stats["level"])
        result["next_level"] = _public_level(stats["next_level"])
        result["levels"] = [_public_level(level) for level in stats["levels"]]
    return result


async def _referral_page(request: Request, *, fetch, fields):
    user, data = await _referral_request(request)
    if not user:
        return _unauthorized()
    page, limit = data.get("page", 1), data.get("limit", 10)
    if not (type(page) is int and 1 <= page <= 1_000_000 and type(limit) is int and 1 <= limit <= 50):
        return JSONResponse({"ok": False, "error": "Некорректная страница или размер списка."}, status_code=400)

    uid = user["telegram_id"]
    config = await run_in_threadpool(tiers.config)
    if not config["enabled"] or config["mode"] != "tiered":
        return JSONResponse({"ok": False, "error": "Статистика недоступна."}, status_code=403)

    rows = await run_in_threadpool(fetch, uid, page=page, limit=limit)
    items = [{key: row[key] for key in fields} for row in rows["items"]]
    if "active" in fields:
        for item in items:
            item["active"] = bool(item["active"])
    return {
        "ok": True,
        "page": rows["page"],
        "has_more": rows["has_more"],
        "items": items,
    }


@app.post("/api/referral/invitees")
async def api_referral_invitees(request: Request):
    return await _referral_page(
        request, fetch=tiers.invitees, fields=("number", "active", "registered_at"),
    )


@app.post("/api/referral/history")
async def api_referral_history(request: Request):
    return await _referral_page(
        request, fetch=tiers.history,
        fields=("amount", "base_amount", "percentage", "level_name", "created_at", "kind",
                "title", "status", "status_label", "request_id", "processed_at"),
    )


# __all__ — имена, которые пакет раскладывает по остальным модулям, чтобы
# обращение по имени внутри функций разрешалось как до разделения
# (см. __init__.py). Значение берётся из текущей привязки модуля, поэтому
# затенение импортом воспроизводится само.
__all__ = [
    "api_user_referral_info",
    "api_referral_invitees",
    "api_referral_history",
]
