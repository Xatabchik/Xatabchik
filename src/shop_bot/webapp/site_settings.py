"""Public-site branding and origin, taken from WebApp settings."""

import os
from contextvars import ContextVar
from urllib.parse import urlsplit

from shop_bot.data_manager.remnawave_repository import get_setting, get_webapp_settings

_public_site = ContextVar("shopbot_public_site", default=False)
_RETURN_PAGES = {"keys", "finance", "home", "referral", "support"}


def enter_public_site():
    return _public_site.set(True)


def leave_public_site(token):
    _public_site.reset(token)


def is_public_site():
    return _public_site.get()


def _safe_public_url(raw: str) -> str:
    if not raw or any(ch in raw for ch in ('"', "'", "<", ">", " ", "\n", "\r")):
        return ""
    if raw.startswith("/uploads/") or raw.startswith("/static/"):
        return raw
    if raw.startswith("https://") or raw.startswith("http://"):
        return raw
    return ""


def brand_settings():
    settings = get_webapp_settings()
    title = (
        (settings.get("webapp_title") or "").strip()
        or (get_setting("panel_brand_title") or "").strip()
        or "Xatab VPN"
    )
    logo = _safe_public_url((settings.get("webapp_logo") or "").strip())
    icon = _safe_public_url((settings.get("webapp_icon") or logo).strip())
    return {"title": title, "logo": logo, "icon": icon}


def normalize_origin(value):
    raw = (value or "").strip().rstrip("/")
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if (
        parts.scheme not in {"https", "http"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        return ""
    return f"{parts.scheme}://{parts.netloc}"


def site_origin():
    return normalize_origin(os.getenv("SHOPBOT_SITE_ORIGIN")) or normalize_origin(
        get_setting("site_origin")
    )


def payment_return_url(fallback, page):
    if not is_public_site():
        return fallback
    origin = site_origin()
    if not origin:
        return fallback
    anchor = page if page in _RETURN_PAGES else "keys"
    return f"{origin}/cabinet#{anchor}"


def public_base_url(webapp_domain):
    if is_public_site():
        origin = site_origin()
        if origin:
            return origin
    return webapp_domain
