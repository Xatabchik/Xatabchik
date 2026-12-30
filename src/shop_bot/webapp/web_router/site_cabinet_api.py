"""API кабинета: конкурс, телефон, уведомления, настройки и сессии.

Эти маршруты нужны и сайту, и Mini App. Сайт монтирует Mini App, поэтому
достаточно зарегистрировать их здесь, до catch-all.
"""

from shop_bot.webapp.web_router._app import app

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from shop_bot import contests
from shop_bot.data_manager import database
from shop_bot.data_manager import remnawave_repository as repository
from shop_bot.webapp.site_settings import public_base_url

_CONTEST_MSK = timezone(timedelta(hours=3))
_MAX_ID = (1 << 63) - 1
_CONTEST_PAGE_SIZE = 8


def _contest_when(timestamp) -> str:
    return datetime.fromtimestamp(int(timestamp), _CONTEST_MSK).strftime("%d.%m.%Y в %H:%M МСК")


def _contest_status(contest, now: int) -> tuple[str, str]:
    if contest["drawn_at"] is not None:
        return "drawn", "Конкурс завершён"
    if not contest["enabled"]:
        return "paused", "Конкурс приостановлен. Новые билеты пока не начисляются."
    if now < int(contest["starts_at"]):
        return "upcoming", "Старт: " + _contest_when(contest["starts_at"])
    if now >= int(contest["ends_at"]):
        return "waiting", "Приём завершён. Ждём итогов эфира."
    return "active", "Билеты принимаются"


def _contest_summary(item, now):
    status, text = _contest_status(item, now)
    return {
        "id": item["id"],
        "title": item["title"],
        "status": status,
        "status_text": text,
        "starts_at": _contest_when(item["starts_at"]),
        "ends_at": _contest_when(item["ends_at"]),
        "draw_at": _contest_when(item["draw_at"]),
        "ticket_count": item["count"],
        "prizes": item["prizes"],
    }


def _contest_win(win):
    # Keep the API allowlist independent of any future admin or delivery fields.
    return {
        key: win[key]
        for key in ("contest_id", "title", "place", "prize", "label", "ticket_id")
    } | {"issued": win["issued_at"] is not None}


def _contest_ticket(ticket, catalog):
    win = ticket["win"]
    winning_draw = catalog.get(win["contest_id"], {}).get("drawn_at") if win else None
    links = []
    for item in ticket["contests"]:
        cid = item["id"]
        if cid not in catalog:
            continue
        link = {key: item[key] for key in ("id", "title", "status")}
        # The shared query reports eligibility. A loss in an earlier draw stays
        # a loss even if this number subsequently wins a different contest.
        drawn_at = catalog[cid]["drawn_at"]
        if win and cid == win["contest_id"]:
            link["outcome"] = f"Выиграл · {win['place']} место"
        elif item["status"] == contests.TICKET_STATUSES["not_participating"]:
            if drawn_at is not None and (winning_draw is None or drawn_at <= winning_draw):
                link["outcome"] = "Не выиграл здесь"
            elif win:
                link["outcome"] = "Выиграл в другом конкурсе"
        links.append(link)
    return {
        "id": ticket["id"],
        "label": ticket["label"],
        "status": ticket["status"],
        "reason": ticket["reason"],
        "awarded_at": _contest_when(ticket["awarded_at"]),
        "contests": links,
        "win": _contest_win(win) if win else None,
    }


def _parse_site_time(value: str):
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19] if fmt.endswith("%S") else text[:10], fmt)
        except ValueError:
            continue
    return None


def _gift_origin() -> str:
    webapp_domain = (repository.get_setting("webapp_domain") or "").strip().rstrip("/")
    if webapp_domain and not webapp_domain.lower().startswith(("http://", "https://")):
        webapp_domain = f"https://{webapp_domain}"
    return public_base_url(webapp_domain)


@app.get("/api/site/contest")
def site_contest(
    request: Request,
    response: Response,
    view: Literal["contest", "list", "archive", "tickets", "active", "wins", "ticket", "visibility"] = "contest",
    contest_id: int | None = Query(None, gt=0, le=_MAX_ID),
    ticket_id: int | None = Query(None, gt=0, le=_MAX_ID),
    page: int = Query(0, ge=0, le=2**31 - 1),
):
    response.headers["Cache-Control"] = "private, no-store"
    user = _require_authenticated_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    if contests.ui_hidden():
        return {"ok": True, "contest": None, "hidden": True}
    if view == "visibility":
        return {"ok": True, "hidden": False}
    if view == "ticket" and ticket_id is None:
        raise HTTPException(status_code=400, detail="Укажите билет")
    user_id = int(user["telegram_id"])
    is_catalog = view in ("list", "archive")
    state = contests.participant_state(
        user_id,
        contest_id,
        view="contest" if is_catalog else view,
        page=0 if is_catalog else page,
        size=4 if view == "contest" else _CONTEST_PAGE_SIZE,
        ticket_id=ticket_id,
    )
    if not state:
        return {"ok": True, "contest": None}
    now = int(time.time())
    if is_catalog:
        entries = [
            item for item in state["contests"]
            if (item["drawn_at"] is not None) == (view == "archive")
        ]
        pages = max(1, (len(entries) + _CONTEST_PAGE_SIZE - 1) // _CONTEST_PAGE_SIZE)
        page = min(page, pages - 1)
        start = page * _CONTEST_PAGE_SIZE
        return {
            "ok": True, "page": page, "pages": pages,
            "contests": [_contest_summary(item, now) for item in entries[start:start + _CONTEST_PAGE_SIZE]],
        }
    catalog = {item["id"]: item for item in state["contests"]}
    result = {
        "ok": True,
        "page": state["page"],
        "pages": state["pages"],
        "tickets": [_contest_ticket(ticket, catalog) for ticket in state["tickets"]],
        "wins": [_contest_win(win) for win in state["wins"]],
    }
    if view == "contest":
        contest = state["contest"]
        result["contest"] = {
            **_contest_summary(contest, now),
            "description": contest["description"],
            "help_text": contest["help_text"],
            "rule_lines": contest["rule_lines"],
        }
    if view == "ticket" and result["wins"] and contests.can_claim(user_id, ticket_id):
        if database.phone_request_enabled():
            result["needs_phone"] = not database.get_user_phone(user_id)
    return result


class ContestClaim(BaseModel):
    ticket_id: int = Field(gt=0, le=_MAX_ID)
    phone: str = Field(max_length=64)


@app.post("/api/site/contest/claim")
def site_contest_claim(request: Request, claim: ContestClaim):
    user = _require_authenticated_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    if request.headers.get("X-Site-Action") != "contest-claim" or not database.phone_request_enabled():
        raise HTTPException(status_code=403, detail="Запрос телефона недоступен")
    user_id = int(user["telegram_id"])
    if not contests.can_claim(user_id, claim.ticket_id):
        raise HTTPException(status_code=404, detail="Получение приза недоступно")
    # This only provides a missing contact. Issuing the prize is an admin action.
    if not database.get_user_phone(user_id):
        try:
            database.set_user_phone(user_id, claim.phone)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@app.post("/api/site/phone")
async def site_phone_set(request: Request):
    user = _require_authenticated_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not database.phone_request_enabled():
        raise HTTPException(status_code=403, detail="Запрос телефона выключен")
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if payload.get("clear"):
        try:
            database.clear_user_phone(int(user["telegram_id"]))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "phone": ""}
    try:
        phone = database.set_user_phone(int(user["telegram_id"]), payload.get("phone"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "phone": phone}


@app.get("/api/site/notifications")
async def notifications(request: Request):
    user = _require_authenticated_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    keys = await asyncio.to_thread(repository.get_user_keys, int(user["telegram_id"]))
    items = []
    now = datetime.now()
    for key in keys:
        label = key.get("key_email") or key.get("key_id")
        created = key.get("created_at") or ""
        items.append({
            "id": f"key-{key['key_id']}",
            "title": "Подписка создана",
            "message": f"VPN-ключ {label} готов к использованию",
            "created_at": created,
            "_sort": created,
        })
        expiry = key.get("expire_at") or key.get("expiry_date") or ""
        parsed = _parse_site_time(expiry)
        if parsed and parsed <= now + timedelta(days=7):
            expired = parsed <= now
            items.append({
                "id": f"expiry-{key['key_id']}",
                "title": "Подписка закончилась" if expired else "Подписка скоро закончится",
                "message": f"VPN-ключ {label}: срок до {expiry}",
                "created_at": expiry,
                "_sort": expiry,
            })
    for row in database.list_cabinet_notifications(int(user["telegram_id"])):
        created = row.get("created_at") or ""
        items.append({
            "id": f"broadcast-{row['id']}",
            "title": row.get("title") or "Рассылка",
            "message": row.get("message") or "",
            "created_at": created,
            "_sort": created,
        })
    items.sort(key=lambda item: item.get("_sort") or "", reverse=True)
    return {
        "notifications": [
            {key: item[key] for key in ("id", "title", "message", "created_at")}
            for item in items[:40]
        ]
    }


@app.get("/api/site/settings")
def site_settings_get(request: Request):
    user = _require_authenticated_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    enabled = repository.is_subscription_expiry_notifications_enabled(int(user["telegram_id"]))
    return {
        "expiry_notifications": bool(enabled),
        "phone_request_enabled": database.phone_request_enabled(),
    }


@app.post("/api/site/settings")
async def site_settings_set(request: Request):
    user = _require_authenticated_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if "expiry_notifications" not in payload:
        raise HTTPException(status_code=400, detail="expiry_notifications required")
    wanted = bool(payload.get("expiry_notifications"))
    user_id = int(user["telegram_id"])
    current = repository.is_subscription_expiry_notifications_enabled(user_id)
    if bool(current) != wanted:
        repository.toggle_subscription_expiry_notifications(user_id)
    return {"expiry_notifications": repository.is_subscription_expiry_notifications_enabled(user_id)}


@app.get("/api/site/gifts")
def gifts(request: Request):
    user = _require_authenticated_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    plans = []
    for host in repository.get_all_hosts():
        host_name = host["host_name"]
        for plan in repository.get_active_plans_for_host(host_name):
            plans.append({
                "id": plan["plan_id"], "host": host_name, "name": plan["plan_name"],
                "price": float(plan["price"]),
            })
    origin = _gift_origin()
    sent_gifts = []
    for gift in database.get_user_inactive_gifts(int(user["telegram_id"])):
        plan = repository.get_plan_by_id(gift["plan_id"]) if gift.get("plan_id") else None
        plan = plan or {}
        link = ""
        if origin:
            link = f"{origin}/gift/{quote(gift['gift_code'], safe='')}"
        sent_gifts.append({
            "plan_name": plan.get("plan_name") or gift["host_name"],
            "days": plan.get("duration_days") or (plan.get("months") or 0) * 30,
            "created_at": gift["created_at"],
            "status": "ready",
            "link": link,
        })
    return {"plans": plans, "gifts": sent_gifts}


@app.post("/api/site/close-sessions")
def close_sessions(request: Request):
    if request.headers.get("X-Site-Action") != "close-sessions":
        raise HTTPException(status_code=403, detail="Request denied")
    user = _require_authenticated_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    token = str(uuid4())
    if not database.update_user_auth_token(int(user["telegram_id"]), token):
        return JSONResponse({"ok": False}, status_code=500)
    response = JSONResponse({"ok": True})
    _set_webapp_auth_cookie(response, token, request)
    return response
