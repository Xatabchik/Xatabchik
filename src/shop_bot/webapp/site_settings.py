import os
from hashlib import sha256
from pathlib import Path
from functools import lru_cache


SITE_BRAND = "SuperNet95"
SITE_LOGO = "/static/site/supernet95.png"
SITE_ORIGIN = os.getenv("SHOPBOT_SITE_ORIGIN", "").rstrip("/")


@lru_cache(maxsize=None)
def _asset(filename):
    path = Path(__file__).parent / "site_static" / filename
    revision = sha256(path.read_bytes()).hexdigest()[:12]
    return f"/static/site/{filename}?v={revision}"


def site_template_context():
    return {
        "app_css_href": _asset("cabinet-client.css"),
        "app_js_href": _asset("app.js"),
        "store_js_href": _asset("store.js"),
        "transactions_js_href": _asset("transactions.js"),
        "keys_page_js_href": _asset("keys-page.js"),
        "brand_title": SITE_BRAND,
        "webapp_logo": SITE_LOGO,
        "webapp_icon": SITE_LOGO,
        "website_head": f'<link rel="stylesheet" href="{_asset("site.css")}">',
        "website_login_class": "site-login",
        "website_cabinet_class": "site-cabinet",
        "website_login_header": (
            f'<header class="site-login-bar"><a href="/"><img src="{SITE_LOGO}" alt="">'
            f'<strong>{SITE_BRAND}</strong></a><a href="/">← На главную</a></header>'
        ),
        "website_cabinet_brand": (
            f'<a class="site-sidebar-brand" href="/"><img src="{SITE_LOGO}" alt="">'
            f'<span><strong>{SITE_BRAND}</strong><small>Личный кабинет</small></span></a>'
        ),
        "login_success_path": "/cabinet",
        "webapp_domain": SITE_ORIGIN,
    }


def payment_return_url(fallback, page):
    return f"{SITE_ORIGIN}/cabinet#{page}" if SITE_ORIGIN else fallback
