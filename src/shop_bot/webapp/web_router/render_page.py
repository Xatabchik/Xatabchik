"""Сборка главной страницы Mini App и корневой маршрут.

Выделено из webapp/handlers.py: определения перенесены побайтово,
порядок регистрации маршрутов сохранён.

Пути к шаблонам и статике считаются от `__file__` на один каталог выше,
чем в исходнике: файл переехал в подпакет, а каталог `webapp/` остался
прежним. Это единственное место, где текст определений изменён.
"""


# Импорт значением, а не через _link_namespace(): эти имена нужны уже в
# момент импорта — в декораторах маршрутов, аннотациях и значениях по
# умолчанию, то есть раньше, чем пакет успевает связать пространства имён.
# Модули-владельцы маршрутов не регистрируют, поэтому их ранний импорт
# порядок маршрутов не сдвигает.
from shop_bot.webapp.web_router._app import app


from fastapi import Request
from fastapi.responses import HTMLResponse
from shop_bot.data_manager.remnawave_repository import (
    get_setting,
    get_user_keys,
    get_msk_time,
    get_webapp_settings,
    get_user,
    get_referral_count,
    get_all_hosts,
    get_plans_for_host,
)
import hashlib
import os
from datetime import datetime
from pathlib import Path
import asyncio
import traceback
from shop_bot.modules import remnawave_api
from shop_bot import contests

_WEBAPP_DIR = Path(__file__).resolve().parent.parent
_SITE_SECTIONS = _WEBAPP_DIR / "site_templates" / "cabinet_sections.html"
_SITE_CABINET_JS = _WEBAPP_DIR / "static" / "js" / "site-cabinet.js"

_SITE_MENU = """
                    <button type="button" class="site-menu-item" data-site-hash="notifications">
                        <span class="material-symbols-rounded text-[16px] text-gray-400">info</span>
                        <span class="text-[13px] font-medium">Уведомления</span>
                    </button>
                    <button type="button" class="site-menu-item" data-site-hash="settings">
                        <span class="material-symbols-rounded text-[16px] text-gray-400">settings</span>
                        <span class="text-[13px] font-medium">Настройки</span>
                    </button>
"""

_SITE_NAV = """
        <button type="button" class="site-desk-brand" data-site-hash="">
            <img alt="">
            <span class="site-desk-brand-title"></span>
        </button>
        <button type="button" id="nav-buy" class="nav-tab site-desk-nav" data-site-hash="bay">
            <span class="material-symbols-rounded text-[22px]">shopping_bag</span>
            <span class="text-[9px] font-bold">Купить</span>
        </button>
        <button type="button" id="nav-renew" class="nav-tab site-desk-nav" data-site-hash="rebay">
            <span class="material-symbols-rounded text-[22px]">autorenew</span>
            <span class="text-[9px] font-bold">Продление</span>
        </button>
        <button type="button" id="nav-contest" class="nav-tab site-desk-nav" data-site-hash="contest">
            <span class="material-symbols-rounded text-[22px]">confirmation_number</span>
            <span class="text-[9px] font-bold">Конкурсы</span>
        </button>
        <button type="button" id="nav-notifications" class="nav-tab site-desk-nav" data-site-hash="notifications">
            <span class="material-symbols-rounded text-[22px]">info</span>
            <span class="text-[9px] font-bold">Уведомления</span>
            <b class="site-notification-badge" id="site-notification-badge" hidden></b>
        </button>
        <button type="button" id="nav-settings" class="nav-tab site-desk-nav" data-site-hash="settings">
            <span class="material-symbols-rounded text-[22px]">settings</span>
            <span class="text-[9px] font-bold">Настройки</span>
        </button>
        <button type="button" id="site-nav-logout" class="nav-tab site-desk-nav">
            <span class="material-symbols-rounded text-[22px]">logout</span>
            <span class="text-[9px] font-bold">Выйти</span>
        </button>
"""


def _site_cabinet_js_href() -> str:
    href = "/static/js/site-cabinet.js"
    if _SITE_CABINET_JS.is_file():
        digest = hashlib.sha256(_SITE_CABINET_JS.read_bytes()).hexdigest()[:12]
        href = f"{href}?v={digest}"
    return href


def _inject_desk_heading(content: str, page_id: str, heading: str) -> str:
    marker = f'<div id="{page_id}"'
    start = content.find(marker)
    if start < 0:
        return content
    header_end = content.find("</header>", start)
    if header_end < 0:
        return content
    insert_at = header_end + len("</header>")
    return content[:insert_at] + heading + content[insert_at:]


def _without_contest_ui(content: str) -> str:
    start = content.find("<!-- contest-entry -->")
    end = content.find("<!-- /contest-entry -->")
    if start >= 0 and end > start:
        content = content[:start] + content[end + len("<!-- /contest-entry -->"):]
    start = content.find("<!-- contest-page -->")
    end = content.find("<!-- /contest-page -->")
    if start >= 0 and end > start:
        content = content[:start] + content[end + len("<!-- /contest-page -->"):]
    return content


def _inject_website_cabinet(content: str, *, miniapp: bool = False) -> str:
    contest_hidden = contests.ui_hidden()
    site_nav = _SITE_NAV
    if contest_hidden:
        site_nav = site_nav.replace(
            """        <button type="button" id="nav-contest" class="nav-tab site-desk-nav" data-site-hash="contest">
            <span class="material-symbols-rounded text-[22px]">confirmation_number</span>
            <span class="text-[9px] font-bold">Конкурсы</span>
        </button>
""",
            "",
        )
    content = content.replace(
        "</head>",
        '<link rel="stylesheet" href="/static/css/site.css" />\n</head>',
        1,
    )
    cabinet_class = "website-cabinet miniapp-cabinet" if miniapp else "website-cabinet"
    if contest_hidden:
        cabinet_class += " contest-ui-hidden"
    content = content.replace(
        'class="bg-background-light dark:bg-background-dark text-gray-900 dark:text-gray-100 h-screen [height:100dvh] flex justify-center antialiased selection:bg-primary selection:text-white transition-colors duration-300">',
        (
            f'class="{cabinet_class} bg-background-light dark:bg-background-dark text-gray-900 dark:text-gray-100 h-screen [height:100dvh] flex justify-center antialiased selection:bg-primary selection:text-white transition-colors duration-300">'
        ),
        1,
    )
    content = content.replace(
        '                    <button id="logout-btn-menu"',
        _SITE_MENU + '                    <button id="logout-btn-menu"',
        1,
    )
    content = content.replace(
        "    </nav>\n    <!-- ======== Конец НИЖНЕЕ МЕНЮ НАВИГАЦИИ ======== -->",
        site_nav + "    </nav>\n    <!-- ======== Конец НИЖНЕЕ МЕНЮ НАВИГАЦИИ ======== -->",
        1,
    )
    sections = _SITE_SECTIONS.read_text(encoding="utf-8") if _SITE_SECTIONS.is_file() else ""
    if contest_hidden:
        sections = _without_contest_ui(sections)
    content = content.replace("</body>", sections + "\n</body>", 1)
    content = content.replace(
        "</body>",
        f'<script src="{_site_cabinet_js_href()}" defer></script>\n</body>',
        1,
    )
    content = _inject_desk_heading(
        content,
        "home-page",
        """
        <section class="site-desk-heading">
            <div><h1>Главная</h1><span>Профиль, баланс и ваш ключ.</span></div>
        </section>""",
    )
    content = _inject_desk_heading(
        content,
        "keys-page",
        """
        <section class="site-desk-heading">
            <div><h1>Ключи</h1><span>Личные и подарочные</span></div>
        </section>""",
    )
    content = _inject_desk_heading(
        content,
        "finance-page",
        """
        <section class="site-desk-heading">
            <div><h1>Финансы</h1><span>Баланс, потраченная сумма и история операций.</span></div>
        </section>""",
    )
    content = _inject_desk_heading(
        content,
        "referral-page",
        """
        <section class="site-desk-heading">
            <div><h1>Партнёрка</h1><span>Рефералы, начисления и заявки на вывод.</span></div>
        </section>""",
    )
    content = _inject_desk_heading(
        content,
        "support-page",
        """
        <section class="site-desk-heading">
            <div><h1>Поддержка</h1><span>Вопросы по подключению и оплате.</span></div>
        </section>""",
    )
    content = _inject_desk_heading(
        content,
        "purchase-page",
        """
        <section class="site-desk-heading">
            <div><p>Покупка</p><h1>Выберите тариф</h1><span>Вариант подключения, устройства и срок.</span></div>
        </section>""",
    )
    content = _inject_desk_heading(
        content,
        "renew-page",
        """
        <section class="site-desk-heading">
            <div><p>Продление</p><h1>Продлите активный ключ</h1><span>Выберите ключ, срок продления и оплатите подписку.</span></div>
        </section>""",
    )
    return content


def _render_banned_page(webapp_settings: dict):
    import html as html_lib

    title = html_lib.escape(str(webapp_settings.get("webapp_title") or get_setting("panel_brand_title") or "Xatab VPN"), quote=True)
    logo = _safe_brand_url(webapp_settings.get("webapp_logo") or "")
    logo = html_lib.escape(logo, quote=True)
    support = html_lib.escape(str(get_setting("support_bot_username") or ""), quote=True)
    icon = webapp_settings.get("webapp_icon") or ""
    
    html = f"""<!DOCTYPE html>
<html lang="ru" class="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
    <title>{title}</title>
    <link rel="stylesheet" href="{APP_CSS_HREF}">
    <style>
        body {{ font-family: 'Inter', sans-serif; -webkit-tap-highlight-color: transparent; }}
        .glass {{ background: rgba(30, 30, 30, 0.7); backdrop-filter: blur(10px); border: 1px solid rgba(255, 255, 255, 0.05); }}
    </style>
</head>
<body class="bg-surface-dark text-white h-screen flex flex-col items-center justify-center p-6 select-none overflow-hidden">
    <div class="fixed inset-0 pointer-events-none">
        <div class="absolute top-[-10%] left-[-10%] w-[40%] h-[40%] bg-primary/10 rounded-full blur-[120px]"></div>
        <div class="absolute bottom-[-10%] right-[-10%] w-[40%] h-[40%] bg-primary/5 rounded-full blur-[120px]"></div>
    </div>

    <div class="relative z-10 flex flex-col items-center text-center max-w-sm w-full">
        {f'<img src="{logo}" class="h-20 mb-8 drop-shadow-[0_0_20px_rgba(16,185,129,0.3)]">' if logo else f'<div class="w-20 h-20 bg-primary/20 rounded-3xl flex items-center justify-center mb-8 border border-primary/30 shadow-[0_0_30px_rgba(16,185,129,0.2)]"><span class="material-symbols-rounded text-primary text-4xl">block</span></div>'}
        
        <h1 class="text-3xl font-black mb-3 tracking-tight">Доступ ограничен</h1>
        <p class="text-gray-400 font-medium leading-relaxed mb-8">
            Ваш аккаунт был заблокирован за нарушение правил сервиса. Использование функций WebApp временно недоступно.
        </p>

        <div class="glass rounded-[2rem] p-6 w-full border border-red-500/20 shadow-2xl">
            <div class="flex items-center gap-4 text-left">
                <div class="w-12 h-12 bg-red-500/10 rounded-2xl flex items-center justify-center shrink-0 border border-red-500/20">
                    <span class="material-symbols-rounded text-red-500">lock_person</span>
                </div>
                <div>
                    <div class="text-[10px] text-gray-500 uppercase font-black tracking-widest mb-1">Статус аккаунта</div>
                    <div class="text-lg font-black text-red-500 leading-none">ЗАБЛОКИРОВАН</div>
                </div>
            </div>
            
            <div class="mt-6 pt-6 border-t border-white/5">
                <p class="text-[11px] text-gray-500 font-semibold mb-4 text-center">Если вы считаете, что это ошибка, обратитесь в нашу поддержку</p>
                <a href="https://t.me/{support}" target="_blank"
                   class="flex items-center justify-center gap-2 w-full bg-white text-black py-4 rounded-2xl font-black text-sm uppercase tracking-wider hover:opacity-90 active:scale-[0.98] transition-all shadow-xl">
                    <span class="material-symbols-rounded text-lg">support_agent</span>
                    <span>Написать в поддержку</span>
                </a>
            </div>
        </div>

        <div class="mt-8 opacity-40 text-[10px] font-black uppercase tracking-widest flex items-center gap-2">
            <span>{title}</span>
            <span class="w-1 h-1 bg-gray-600 rounded-full"></span>
            <span>Security Module</span>
        </div>
    </div>
</body>
</html>"""
    return HTMLResponse(content=html, status_code=403)


async def _render_main_page(user_id: int, *, website: bool = False):
    webapp_settings = get_webapp_settings()
    
    # 1. Check if Webapp is enabled. The public site cabinet stays available
    # when the Telegram Mini App itself is switched off.
    if not website and not webapp_settings.get("webapp_enabled"):
         return HTMLResponse(content="<h1>Webapp is disabled</h1>", status_code=403)
         
    # 2. Check if user is banned
    user = get_user(user_id)
    if user and user.get('is_banned'):
         return _render_banned_page(webapp_settings)
         
    # Можно использовать webapp_domen для проверок или редиректов если нужно
    # current_domain = webapp_settings.get("webapp_domen")

    key_section = _get_no_key_html()
    profile_card = ""
    profile_keys_list = _get_no_key_html()
    setup_keys_list = _get_no_key_html()
    renew_keys_options = ""
    renew_selected_key = "Нет активных ключей"
    renew_plans_html_data = _get_no_key_html()
    keys = []
    
    if user_id:
        keys = get_user_keys(user_id)
        keys_newest_first = _sort_keys_newest_first(list(keys))
        # Home / renew / setup: soonest expiry first. Keys page: newest purchase first.
        keys_by_expiry = list(keys)
        try:
            keys_by_expiry.sort(key=lambda k: datetime.strptime(k['expiry_date'], "%Y-%m-%d %H:%M:%S"))
        except Exception:
            pass
            
        now = get_msk_time().replace(tzinfo=None)
        
        active_keys = []
        for k in keys_by_expiry:
            try:
                exp = datetime.strptime(k['expiry_date'], "%Y-%m-%d %H:%M:%S")
                if exp > now:
                    active_keys.append(k)
            except: pass

        # Живые лимиты/устройства/трафик — для всех ключей, не только активных:
        # карточки истёкших и подарочных ключей показывают те же поля.
        await _enrich_keys_live(keys)

        # --- CALCULATE MIN PRICE ---
        min_price_val = 0.0
        try:
            all_hosts = get_all_hosts()
            prices = []
            for h in all_hosts:
                plans = get_plans_for_host(h['host_name'])
                for p in plans:
                    if p.get('is_active'):
                        try:
                            raw_p = float(p.get('price', 0))
                            final_p = calculate_webapp_price(raw_p, user_id)
                            prices.append(final_p)
                        except: continue
            if prices:
                min_price_val = min(prices)
        except Exception as e:
            logger.error(f"Error calculating min price: {e}")

        # --- GENERATE SECTIONS ---
        if keys:
            # For the main monitoring section, show only the soonest active key
            if active_keys:
                key_section = _get_key_html(active_keys[0])
            
            # Личные и настройка: обычные ключи + уже активированные подарки.
            # Продление включает и неактивированные user_gift — иначе кнопка
            # «Продлить» на вкладке «Подарочные» не находит option в dropdown.
            renew_keys_options, renew_selected_key, renew_plans_html_data = _get_renew_keys_html(keys_by_expiry, user_id)
            renew_selected_display = renew_selected_key
            
            profile_keys_list = _get_profile_keys_html(keys_newest_first)
            setup_keys_list = _get_setup_keys_html(keys_by_expiry)
            
        # Profile Stats
        user = get_user(user_id)
        ref_count = get_referral_count(user_id)
        ref_earned = user.get("referral_balance_all") or 0.0
        profile_card = _get_profile_card_html(user, ref_count, len(keys), ref_earned)
    
    p = os.path.join(os.path.dirname(os.path.dirname(__file__)), "app.html")
    with open(p, "r", encoding="utf-8") as f:
        content = f.read()
    
    context = {
        "profile_card": profile_card,
        "key_section": key_section,
        "profile_keys_list": profile_keys_list,
        "setup_keys_list": setup_keys_list,
        "renew_keys_options": renew_keys_options,
        "renew_plans_html_data": renew_plans_html_data,
        "renew_selected_display": renew_selected_display if 'renew_selected_display' in locals() else renew_selected_key,
        "min_price": f"{int(min_price_val)} ₽" if min_price_val > 0 else "0 ₽",
        "webapp_logo": webapp_settings.get("webapp_logo") or "",
        "webapp_icon": webapp_settings.get("webapp_icon") or ""
    }
    
    content = _process_template_placeholders(content, user_id, webapp_settings, context)
    content = _inject_website_cabinet(content, miniapp=not website)
    return HTMLResponse(content=content)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, user_id: int | None = None, token: str | None = None):
    try:
        # 1. Legacy /?token= must not stay in the URL (access logs, history, Referer).
        # Valid token → existing auth_token cookie, then 303 to a clean URL.
        # Invalid token → strip query, do not create a session.
        # Never trust bare user_id from the query string (CWE-639).
        if "token" in request.query_params:
            return _legacy_auth_token_redirect(request, token)

        resolved = _resolve_user_from_request_token({}, request)
        user_id = int(resolved["telegram_id"]) if resolved else None

        # 2. If no valid token, serve login.html
        if user_id is None:
            from .public_pages import resume_invitation
            resume = resume_invitation(request)
            if resume:
                return resume
            p = os.path.join(os.path.dirname(os.path.dirname(__file__)), "login.html")
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    content = f.read()
                
                # Process placeholders for login page too
                webapp_settings = get_webapp_settings()
                context = {
                    "webapp_logo": webapp_settings.get("webapp_logo") or "",
                    "webapp_icon": webapp_settings.get("webapp_icon") or ""
                }
                content = _process_template_placeholders(content, 0, webapp_settings, context)
                return HTMLResponse(content=content)
            else:
                return HTMLResponse(content="<h1>Login page not found</h1>", status_code=404)

        webapp_settings = get_webapp_settings()
        user = get_user(user_id)
        if user and user.get('is_banned'):
            return _render_banned_page(webapp_settings)

        return await _render_main_page(user_id)

    except Exception as e:
        logger.error("Mini App page failed: %s", e, exc_info=True)
        return HTMLResponse(content="<h1>500 Internal Server Error</h1>", status_code=500)


# __all__ — имена, которые пакет раскладывает по остальным модулям, чтобы
# обращение по имени внутри функций разрешалось как до разделения
# (см. __init__.py). Значение берётся из текущей привязки модуля, поэтому
# затенение импортом воспроизводится само.
__all__ = [
    "_render_banned_page",
    "_render_main_page",
    "index",
]
