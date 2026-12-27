"""Public website on its own origin, sharing the Mini App's account and payment API."""

import asyncio
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

from shop_bot.data_manager import database
from shop_bot.data_manager import remnawave_repository as repository
from shop_bot.webapp.handlers import app as mini_app
from shop_bot.webapp.site_settings import SITE_BRAND, SITE_LOGO, SITE_ORIGIN, site_template_context
from shop_bot.webapp.web_router._core import _WEBAPP_PAGE_CSP
from shop_bot.webapp.web_router.auth_session import (
    _legacy_auth_token_redirect,
    _require_authenticated_user,
    _resolve_user_from_request_token,
    _set_webapp_auth_cookie,
)
from shop_bot.webapp.web_router.render_keys import _process_template_placeholders
from shop_bot.webapp.web_router.render_page import _render_main_page
from shop_bot.webapp.web_router.render_plans import _duration_label


WEBAPP_DIR = Path(__file__).parent
templates = Environment(
    loader=FileSystemLoader(WEBAPP_DIR / "site_templates"),
    autoescape=select_autoescape(("html",)),
)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def protect_website_pages(request, call_next):
    response = await call_next(request)
    if request.url.path in {"/", "/login", "/cabinet"}:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            _WEBAPP_PAGE_CSP.replace(
                "frame-ancestors 'self' https://web.telegram.org https://k.telegram.org",
                "frame-ancestors 'none'",
            )
        )
    elif request.url.path.startswith("/api/site/"):
        response.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/static/site/"):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Cache-Control", "public, max-age=0, must-revalidate")
    return response


def _landing():
    plans = []
    for host in repository.get_all_hosts():
        name = host["host_name"]
        for plan in repository.get_active_plans_for_host(name):
            plans.append({
                "name": plan.get("plan_name"),
                "host": name,
                "description": (host.get("description") or "").split("\n", 1)[0],
                "duration": _duration_label(plan.get("months"), plan.get("duration_days")),
                "price": f'{float(plan["price"]):.2f}'.rstrip("0").rstrip(".").replace(".", ","),
            })
    terms_url = (repository.get_setting("terms_url") or "").strip()
    try:
        terms = urlsplit(terms_url)
        if terms.scheme not in {"https", "http"} or not terms.hostname:
            terms_url = ""
    except ValueError:
        terms_url = ""
    return templates.get_template("landing.html").render(
        brand=SITE_BRAND, logo=SITE_LOGO, plans=plans, terms_url=terms_url,
    )


def _pending_url(request, path):
    token = request.query_params.get("pending_token")
    return f"{path}?{urlencode({'pending_token': token})}" if token else path


@app.get("/", response_class=HTMLResponse)
async def landing(request: Request):
    if "token" in request.query_params:
        return _legacy_auth_token_redirect(request, request.query_params.get("token"))
    if request.query_params.get("pending_token"):
        return RedirectResponse(_pending_url(request, "/cabinet"), status_code=303)
    return HTMLResponse(await asyncio.to_thread(_landing))


@app.get("/login", response_class=HTMLResponse)
async def login(request: Request):
    if _resolve_user_from_request_token({}, request):
        return RedirectResponse(_pending_url(request, "/cabinet"), status_code=303)
    template = (WEBAPP_DIR / "site_templates" / "login.html").read_text(encoding="utf-8")
    html = _process_template_placeholders(
        template, 0, repository.get_webapp_settings(), site_template_context()
    )
    response = HTMLResponse(html)
    # Discard a stale cookie before the existing login script runs.
    if request.cookies.get("auth_token"):
        response.delete_cookie("auth_token", path="/", secure=True, samesite="lax")
    return response


@app.get("/cabinet", response_class=HTMLResponse)
async def cabinet(request: Request):
    user = _resolve_user_from_request_token({}, request)
    if not user:
        return RedirectResponse(_pending_url(request, "/login"), status_code=303)
    return await _render_main_page(int(user["telegram_id"]), website=True)


@app.get("/api/site/notifications")
async def notifications(request: Request):
    user = _require_authenticated_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    keys = await asyncio.to_thread(repository.get_user_keys, int(user["telegram_id"]))
    recent = sorted(keys, key=lambda key: key.get("created_at") or "", reverse=True)[:30]
    return {
        "notifications": [
            {
                "id": f"key-{key['key_id']}",
                "title": "Подписка создана",
                "message": f"VPN-ключ {key.get('key_email') or key['key_id']} готов к использованию",
                "created_at": key.get("created_at") or "",
            }
            for key in recent
        ]
    }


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
    sent_gifts = []
    for gift in database.get_user_inactive_gifts(int(user["telegram_id"])):
        plan = repository.get_plan_by_id(gift["plan_id"]) if gift.get("plan_id") else None
        plan = plan or {}
        sent_gifts.append({
            "plan_name": plan.get("plan_name") or gift["host_name"],
            "days": plan.get("duration_days") or (plan.get("months") or 0) * 30,
            "created_at": gift["created_at"],
            "status": "ready",
            "link": f"{SITE_ORIGIN}/gift/{quote(gift['gift_code'], safe='')}",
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
    _set_webapp_auth_cookie(response, token)
    return response


app.mount("/static/site", StaticFiles(directory=WEBAPP_DIR / "site_static"), name="site-static")
app.mount("/", mini_app)
