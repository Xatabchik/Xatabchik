"""Public website on its own origin, sharing the Mini App's account and payment API."""

import asyncio
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from shop_bot.data_manager import remnawave_repository as repository
from shop_bot.webapp.handlers import app as mini_app
from shop_bot.webapp.site_settings import (
    brand_settings,
    enter_public_site,
    leave_public_site,
)
from shop_bot.webapp.web_router._core import _WEBAPP_PAGE_CSP
from shop_bot.webapp.web_router.auth_session import (
    _clear_webapp_auth_cookie,
    _legacy_auth_token_redirect,
    _resolve_user_from_request_token,
    _set_webapp_auth_cookie,
)
from shop_bot.webapp.web_router.render_keys import _process_template_placeholders
from shop_bot.webapp.web_router.public_pages import resume_invitation
from shop_bot.webapp.web_router.render_page import _render_main_page
from shop_bot.webapp.web_router.render_plans import _duration_label


WEBAPP_DIR = Path(__file__).parent
templates = Environment(
    loader=FileSystemLoader(WEBAPP_DIR / "site_templates"),
    autoescape=select_autoescape(("html",)),
)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

_LOGIN_HOME_REDIRECT = """function appendPendingToken(url) {
            if (url === '/') {
                const query = PENDING_TOKEN ? '?pending_token=' + encodeURIComponent(PENDING_TOKEN) : '';
                return '/cabinet' + query + window.location.hash;
            }
            if (!PENDING_TOKEN) return url;
            return url + (url.includes('?') ? '&' : '?') + 'pending_token=' + encodeURIComponent(PENDING_TOKEN);
        }"""


@app.middleware("http")
async def protect_website_pages(request, call_next):
    token = enter_public_site()
    try:
        response = await call_next(request)
    finally:
        leave_public_site(token)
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
    return response


def _landing():
    brand = brand_settings()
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
        brand=brand["title"],
        logo=brand["logo"],
        icon=brand["icon"],
        plans=plans,
        terms_url=terms_url,
    )


def _site_login_html():
    template = (WEBAPP_DIR / "login.html").read_text(encoding="utf-8")
    template = template.replace("<body>", '<body class="site-login">', 1)
    template = template.replace(
        """function appendPendingToken(url) {
            if (!PENDING_TOKEN) return url;
            return url + (url.includes('?') ? '&' : '?') + 'pending_token=' + encodeURIComponent(PENDING_TOKEN);
        }""",
        _LOGIN_HOME_REDIRECT,
        1,
    )
    template = template.replace(
        "</head>",
        '<link rel="stylesheet" href="/static/css/site.css" />\n</head>',
        1,
    )
    template = template.replace(
        '<body class="site-login">',
        '<body class="site-login">\n    <a class="site-back" href="/"><span class="material-symbols-rounded">arrow_back</span> На главную</a>',
        1,
    )
    brand = brand_settings()
    settings = repository.get_webapp_settings()
    return _process_template_placeholders(
        template,
        0,
        settings,
        {"webapp_logo": brand["logo"], "webapp_icon": brand["icon"]},
    )


def _pending_url(request, path):
    token = request.query_params.get("pending_token")
    suffix = request.url.fragment
    url = f"{path}?{urlencode({'pending_token': token})}" if token else path
    return f"{url}#{suffix}" if suffix else url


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
    resume = resume_invitation(request)
    if resume:
        return resume
    response = HTMLResponse(await asyncio.to_thread(_site_login_html))
    if request.cookies.get("auth_token") or request.cookies.get("auth_present"):
        _clear_webapp_auth_cookie(response, request)
    return response


@app.get("/cabinet", response_class=HTMLResponse)
async def cabinet(request: Request):
    user = _resolve_user_from_request_token({}, request)
    if not user:
        return RedirectResponse(_pending_url(request, "/login"), status_code=303)
    response = await _render_main_page(int(user["telegram_id"]), website=True)
    cookie_token = request.cookies.get("auth_token")
    if cookie_token and not user.get("is_banned"):
        _set_webapp_auth_cookie(response, cookie_token, request)
    return response


app.mount("/", mini_app)
