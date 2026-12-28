"""Разрешение пользователя по токену запроса.

Выделено из webapp/handlers.py: определения перенесены побайтово,
порядок регистрации маршрутов сохранён.
"""


from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from shop_bot.data_manager.database import WEBAPP_AUTH_TTL_SECONDS
from shop_bot.data_manager.remnawave_repository import get_setting, get_user
import shop_bot.data_manager.remnawave_repository as rw_repo
from urllib.parse import urlencode

_AUTH_COOKIE_NAME = "auth_token"
_AUTH_PRESENT_COOKIE = "auth_present"
_AUTH_LOGIN_COOKIE = "auth_login"
_AUTH_COOKIE_MAX_AGE = 30 * 24 * 60 * 60
_AUTH_LOGIN_MAX_AGE = WEBAPP_AUTH_TTL_SECONDS


def _resolve_user_from_request_token(data: dict, request: Request) -> dict | None:
    token = data.get("token") or request.headers.get("Authorization")
    if token and token.startswith("Bearer "):
        token = token.split(" ", 1)[1]

    cookie_token = request.cookies.get("auth_token")
    candidates = []
    if token:
        candidates.append(token)
    if cookie_token and cookie_token not in candidates:
        candidates.append(cookie_token)
    if not candidates:
        return None

    for candidate in candidates:
        uid = TEMP_AUTH_TOKENS.get(candidate)
        if uid:
            return get_user(uid)
        try:
            user = rw_repo.get_user_by_auth_token(candidate)
            if user:
                return user
        except Exception:
            pass
    return None


def _resolve_authenticated_user(data: dict, request: Request) -> dict | None:
    """Определить текущего пользователя ИСКЛЮЧИТЕЛЬНО по доверенным источникам:
    существующей persistent auth-сессии (см. _resolve_user_from_request_token —
    тот же токен, что хранится в localStorage/cookie webapp) или по подписанным
    Telegram WebApp `init_data`.

    Специально НЕ принимает и не доверяет `user_id`, присланному клиентом в теле
    запроса — используется там, где подмена пользователя была бы небезопасна
    (например, POST /api/webapp/pending-actions/complete).
    """
    user = _resolve_user_from_request_token(data, request)
    init_data = data.get("init_data")
    if not user and init_data:
        bot_token = get_setting("telegram_bot_token")
        if bot_token:
            tg_user = validate_telegram_data(init_data, bot_token)
            if tg_user and tg_user.get("id"):
                user = get_user(int(tg_user["id"]))
    # В другой вкладке могли сменить аккаунт между загрузкой страницы и повтором.
    # Сравнение только отклоняет запрос, но никогда не выбирает пользователя.
    expected = data.get("expected_user_id")
    if user and expected is not None and int(user["telegram_id"]) != expected:
        return None
    return user


def _unauthorized(detail: str = "Unauthorized") -> JSONResponse:
    return JSONResponse({"ok": False, "error": detail}, status_code=401)


def _require_authenticated_user(
    request: Request,
    *,
    data: dict | None = None,
    token: str | None = None,
    init_data: str | None = None,
) -> dict | None:
    """Resolve caller from auth_token / Bearer / signed init_data only (CWE-862/639).

    Never trusts client-supplied user_id/telegram_id. Returns None if missing
    or banned — callers should respond with ``_unauthorized()``.
    """
    payload = dict(data or {})
    if token is not None:
        payload["token"] = token
    if init_data is not None:
        payload["init_data"] = init_data
    user = _resolve_authenticated_user(payload, request)
    if not user or user.get("is_banned"):
        return None
    return user


def _root_url_without_auth_token(request: Request) -> str:
    """Корень Mini App без persistent token (и без user_id) в query string."""
    pairs = [
        (key, value)
        for key, value in request.query_params.multi_items()
        if key not in {"token", "user_id"}
    ]
    if not pairs:
        return "/"
    return "/?" + urlencode(pairs)


def _request_is_https(request: Request | None) -> bool:
    if request is None:
        return False
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded:
        return forwarded == "https"
    return request.url.scheme == "https"


def _set_webapp_auth_cookie(response, token: str, request: Request | None = None) -> None:
    """Сессия только в HttpOnly cookie. JS видит лишь флаг auth_present."""
    secure = _request_is_https(request)
    if request and request.cookies.get("signup_invitation"):
        response.delete_cookie("signup_invitation", path="/", secure=secure, httponly=True, samesite="lax")
    response.set_cookie(
        key=_AUTH_COOKIE_NAME,
        value=token,
        max_age=_AUTH_COOKIE_MAX_AGE,
        path="/",
        httponly=True,
        secure=secure,
        samesite="lax",
    )
    response.set_cookie(
        key=_AUTH_PRESENT_COOKIE,
        value="1",
        max_age=_AUTH_COOKIE_MAX_AGE,
        path="/",
        httponly=False,
        secure=secure,
        samesite="lax",
    )


def _clear_webapp_auth_cookie(response, request: Request | None = None) -> None:
    secure = _request_is_https(request)
    for name in (_AUTH_COOKIE_NAME, _AUTH_PRESENT_COOKIE, _AUTH_LOGIN_COOKIE):
        response.delete_cookie(name, path="/", secure=secure, samesite="lax", httponly=(name != _AUTH_PRESENT_COOKIE))


def _set_login_binder_cookie(response, binder: str, request: Request | None = None) -> None:
    response.set_cookie(
        key=_AUTH_LOGIN_COOKIE,
        value=binder,
        max_age=_AUTH_LOGIN_MAX_AGE,
        path="/",
        httponly=True,
        secure=_request_is_https(request),
        samesite="lax",
    )


def _auth_json(request: Request, payload: dict, token: str, status_code: int = 200):
    from fastapi.responses import JSONResponse

    response = JSONResponse(payload, status_code=status_code)
    _set_webapp_auth_cookie(response, token, request)
    return response


def _legacy_auth_token_redirect(request: Request, token: str | None):
    """Legacy /?token= и /token=: cookie при валидном токене, 303 на URL без token."""
    response = RedirectResponse(url=_root_url_without_auth_token(request), status_code=303)
    response.headers["Referrer-Policy"] = "no-referrer"
    token = (token or "").strip()
    if not token:
        return response
    try:
        user = rw_repo.get_user_by_auth_token(token)
    except Exception:
        user = None
    if user:
        _set_webapp_auth_cookie(response, token, request)
    return response


# __all__ — имена, которые пакет раскладывает по остальным модулям, чтобы
# обращение по имени внутри функций разрешалось как до разделения
# (см. __init__.py). Значение берётся из текущей привязки модуля, поэтому
# затенение импортом воспроизводится само.
__all__ = [
    "_resolve_user_from_request_token",
    "_resolve_authenticated_user",
    "_unauthorized",
    "_require_authenticated_user",
    "_set_webapp_auth_cookie",
    "_clear_webapp_auth_cookie",
    "_set_login_binder_cookie",
    "_auth_json",
    "_request_is_https",
    "_legacy_auth_token_redirect",
    "_AUTH_LOGIN_COOKIE",
]
