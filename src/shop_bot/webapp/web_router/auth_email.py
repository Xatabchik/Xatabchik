"""Регистрация, подтверждение, вход и сброс пароля по email.

Выделено из webapp/handlers.py: определения перенесены побайтово,
порядок регистрации маршрутов сохранён.
"""


# Импорт значением, а не через _link_namespace(): эти имена нужны уже в
# момент импорта — в декораторах маршрутов, аннотациях и значениях по
# умолчанию, то есть раньше, чем пакет успевает связать пространства имён.
# Модули-владельцы маршрутов не регистрируют, поэтому их ранний импорт
# порядок маршрутов не сдвигает.
from shop_bot.webapp.web_router._app import app
from shop_bot.webapp.web_router._core import AUTH_RATE_LIMIT, limiter
from shop_bot.webapp.web_router.models import (
    EmailAuthRequest,
    EmailResendRequest,
    EmailVerifyRequest,
    PasswordResetCheckRequest,
    PasswordResetRequest,
    PasswordResetVerifyRequest,
)


from fastapi import Request
from datetime import datetime
import uuid
import asyncio


def _password_reset_record(email_lower: str) -> dict | None:
    from shop_bot.data_manager import database

    # Источник истины — база: сайт и Mini App работают в разных процессах.
    stored = database.load_password_reset(email_lower)
    if not stored:
        PASSWORD_RESET_TOKENS.pop(email_lower, None)
        return None
    record = {
        "code_hash": stored.get("code_hash"),
        "expires": float(stored.get("expires_at") or 0),
        "attempts": int(stored.get("attempts") or 0),
    }
    PASSWORD_RESET_TOKENS[email_lower] = record
    return record


def _note_password_reset_failure(email_lower: str, record: dict) -> None:
    from shop_bot.data_manager import database

    record["attempts"] = database.bump_password_reset_attempt(email_lower)
    PASSWORD_RESET_TOKENS[email_lower] = record
    if record["attempts"] >= 5:
        PASSWORD_RESET_TOKENS.pop(email_lower, None)
        database.delete_password_reset(email_lower)


async def _issue_email_verification_code(user_id: int, email: str) -> tuple[bool, str | None]:
    """Сгенерировать, сохранить и отправить новый код подтверждения email.

    Возвращает (ok, error). Не поднимает исключения наружу.

    Отправка письма (блокирующий вызов smtplib, может делать несколько попыток
    с паузами при сетевых сбоях) выполняется в отдельном потоке через
    `asyncio.to_thread`, чтобы не блокировать event loop на время ожидания/повторов.
    """
    from shop_bot.data_manager import database
    from shop_bot.modules.email_sender import send_activation_code, is_smtp_configured

    if not is_smtp_configured():
        logger.error("Попытка отправить код активации email, но SMTP не настроен в админ-панели.")
        return False, "Отправка писем временно недоступна. Попробуйте позже или обратитесь в поддержку."

    import secrets
    code = f"{secrets.randbelow(1000000):06d}"
    if not database.set_email_verification_code(user_id, code, ttl_seconds=EMAIL_CODE_TTL_SECONDS):
        return False, "Ошибка базы данных"

    try:
        sent = await asyncio.to_thread(send_activation_code, email, code)
    except Exception as e:
        logger.error(f"Unexpected error while sending activation code to {email}: {e}")
        sent = False

    if not sent:
        return False, "Не удалось отправить письмо с кодом. Проверьте адрес почты или попробуйте позже."
    return True, None


@app.post("/api/auth/email/register")
@limiter.limit(AUTH_RATE_LIMIT)
async def api_email_register(request: Request, req: EmailAuthRequest):
    from shop_bot.data_manager import database

    email = database.normalize_auth_email(req.email)
    limited = _reject_if_email_auth_rate_limited(email or req.email)
    if limited:
        return limited
    if not email:
        return {"ok": False, "error": "Некорректный формат email"}

    pw_err = _validate_password(req.password)
    if pw_err:
        return {"ok": False, "error": pw_err}

    existing = database.get_user_by_email(email)
    if existing:
        # Тот же ответ, что у новой регистрации — иначе по «Email уже
        # зарегистрирован» можно перебирать занятые адреса.
        return {"ok": True, "requires_verification": True, "email": email}

    user = database.create_user_by_email(email, req.password)
    if not user:
        return {"ok": False, "error": "Ошибка при регистрации"}

    # Запоминаем до отправки письма: подтверждение может прийти без исходной ссылки.
    from shop_bot.data_manager.attribution import remember_signup
    remember_signup(user['telegram_id'], req.pending_token)

    ok, err = await _issue_email_verification_code(user['telegram_id'], email)
    if not ok:
        return {"ok": False, "error": err}

    return {"ok": True, "requires_verification": True, "email": email}


def _finish_email_login(request: Request, user_id: int, pending_token: str | None):
    from shop_bot.data_manager import database
    from shop_bot.data_manager.attribution import complete_after_login

    token = str(uuid.uuid4())
    if not database.update_user_auth_token(user_id, token):
        return {"ok": False, "error": "Ошибка базы данных"}
    complete_after_login(user_id, pending_token)
    return _auth_json(request, {"ok": True, "token": token}, token)


@app.post("/api/auth/email/verify")
@limiter.limit(AUTH_RATE_LIMIT)
async def api_email_verify(request: Request, req: EmailVerifyRequest):
    from shop_bot.data_manager import database
    limited = _reject_if_email_auth_rate_limited(req.email)
    if limited:
        return limited
    user = database.get_user_by_email(req.email)
    code = (req.code or "").strip()
    # Не раскрываем, существует ли email. Код обязателен всегда: раньше при
    # email_verified=1 токен выдавался без кода — достаточно было знать адрес.
    if not user or not code or not database.check_email_verification_code(user['telegram_id'], code):
        return {"ok": False, "error": "Неверный или устаревший код"}

    if user.get('is_banned'):
        return {"ok": False, "error": "Аккаунт заблокирован"}

    if not database.mark_email_verified(user['telegram_id']):
        return {"ok": False, "error": "Ошибка базы данных"}

    return _finish_email_login(request, user['telegram_id'], req.pending_token)


@app.post("/api/auth/email/resend")
@limiter.limit(AUTH_RATE_LIMIT)
async def api_email_resend(request: Request, req: EmailResendRequest):
    from shop_bot.data_manager import database
    limited = _reject_if_email_auth_rate_limited(req.email)
    if limited:
        return limited
    user = database.get_user_by_email(req.email)
    if not user or user.get('email_verified'):
        return {"ok": True}

    info = database.get_email_verification(user['telegram_id']) or {}
    last_sent_raw = info.get('email_code_last_sent_at')
    if last_sent_raw:
        try:
            last_sent = datetime.strptime(str(last_sent_raw), "%Y-%m-%d %H:%M:%S")
            elapsed = (datetime.utcnow() - last_sent).total_seconds()
            if elapsed < EMAIL_RESEND_COOLDOWN_SECONDS:
                return {"ok": True}
        except Exception:
            pass

    ok, err = await _issue_email_verification_code(user['telegram_id'], req.email)
    if not ok:
        return {"ok": False, "error": err}
    return {"ok": True}


@app.post("/api/auth/email/login")
@limiter.limit(AUTH_RATE_LIMIT)
async def api_email_login(request: Request, req: EmailAuthRequest):
    from shop_bot.data_manager import database
    limited = _reject_if_email_auth_rate_limited(req.email)
    if limited:
        return limited
    user = database.get_user_by_email(req.email)
    if not user or not database.verify_password(req.password, user.get('auth_pass')):
        return {"ok": False, "error": "Неверный email или пароль"}
        
    if user.get('is_banned'):
        return {"ok": False, "error": "Аккаунт заблокирован"}

    if not user.get('email_verified'):
        return {"ok": False, "error": "Email не подтверждён", "email_not_verified": True}

    return _finish_email_login(request, user['telegram_id'], req.pending_token)


@app.post("/api/auth/email/reset/request")
@limiter.limit(AUTH_RATE_LIMIT)
async def api_email_reset_request(request: Request, req: PasswordResetRequest):
    from shop_bot.data_manager import database
    limited = _reject_if_email_auth_rate_limited(req.email)
    if limited:
        return limited
    user = database.get_user_by_email(req.email)
    # Всегда один ответ: иначе «Email не найден» / «не синхронизирован»
    # выдают, зарегистрирован ли адрес и привязан ли он к Telegram.
    if not user or database.is_email_only_user(user.get("telegram_id")):
        return {"ok": True}

    import secrets
    import time
    email_lower = req.email.lower().strip()
    code = str(100000 + secrets.randbelow(900000))
    record = {
        "code_hash": _hash_password_reset_code(email_lower, code),
        "expires": time.time() + PASSWORD_RESET_TTL_SECONDS,
        "attempts": 0,
    }
    PASSWORD_RESET_TOKENS[email_lower] = record
    database.save_password_reset(email_lower, record["code_hash"], record["expires"])
    
    try:
        success = await _send_telegram_message(
            user['telegram_id'], 
            f"🔐 <b>Восстановление пароля</b>\n\nВаш код для сброса безопасности:\n<code>{code}</code>\n\n<i>Код действителен 10 минут. Если вы не запрашивали сброс пароля, проигнорируйте это сообщение.</i>"
        )
        if not success:
            PASSWORD_RESET_TOKENS.pop(email_lower, None)
            database.delete_password_reset(email_lower)
            return {"ok": True}
    except Exception as e:
        logger.error(f"Failed to call _send_telegram_message: {e}")
        PASSWORD_RESET_TOKENS.pop(email_lower, None)
        database.delete_password_reset(email_lower)
        return {"ok": True}

    return {"ok": True}


@app.post("/api/auth/email/reset/check")
@limiter.limit(AUTH_RATE_LIMIT)
async def api_email_reset_check(request: Request, req: PasswordResetCheckRequest):
    import time
    limited = _reject_if_email_auth_rate_limited(req.email)
    if limited:
        return limited
    email_lower = req.email.lower().strip()
    token_data = _password_reset_record(email_lower)
    if not token_data or time.time() > token_data["expires"] or int(token_data.get("attempts") or 0) >= 5:
        return {"ok": False, "error": "Неверный или устаревший код"}
    if not _password_reset_code_matches(email_lower, req.code, token_data.get("code_hash")):
        _note_password_reset_failure(email_lower, token_data)
        return {"ok": False, "error": "Неверный или устаревший код"}
    return {"ok": True}


@app.post("/api/auth/email/reset/verify")
@limiter.limit(AUTH_RATE_LIMIT)
async def api_email_reset_verify(request: Request, req: PasswordResetVerifyRequest):
    import time
    limited = _reject_if_email_auth_rate_limited(req.email)
    if limited:
        return limited
    email_lower = req.email.lower().strip()
    token_data = _password_reset_record(email_lower)
    if not token_data or time.time() > token_data["expires"] or int(token_data.get("attempts") or 0) >= 5:
        PASSWORD_RESET_TOKENS.pop(email_lower, None)
        return {"ok": False, "error": "Неверный или устаревший код"}
    if not _password_reset_code_matches(email_lower, req.code, token_data.get("code_hash")):
        _note_password_reset_failure(email_lower, token_data)
        return {"ok": False, "error": "Неверный или устаревший код"}

    from shop_bot.data_manager import database
    pw_err = _validate_password(req.new_password)
    if pw_err:
        return {"ok": False, "error": pw_err}
    if not database.update_user_password(req.email, req.new_password):
        return {"ok": False, "error": "Ошибка базы данных"}

    user = database.get_user_by_email(req.email)
    if user:
        database.update_user_auth_token(user["telegram_id"], str(uuid.uuid4()))
    PASSWORD_RESET_TOKENS.pop(email_lower, None)
    database.delete_password_reset(email_lower)
    from fastapi.responses import JSONResponse
    response = JSONResponse({"ok": True})
    _clear_webapp_auth_cookie(response, request)
    return response


@app.post("/api/auth/logout")
async def api_auth_logout(request: Request):
    from shop_bot.data_manager import database
    from fastapi.responses import JSONResponse
    import uuid as uuid_mod

    user = _resolve_user_from_request_token({}, request)
    if user:
        database.update_user_auth_token(int(user["telegram_id"]), str(uuid_mod.uuid4()))
    response = JSONResponse({"ok": True})
    _clear_webapp_auth_cookie(response, request)
    return response


@app.post("/api/auth/adopt")
async def api_auth_adopt(request: Request):
    try:
        data = await request.json()
    except Exception:
        data = {}
    token = data.get("token") if isinstance(data, dict) else None
    token = token.strip() if isinstance(token, str) else ""
    if not token:
        auth = request.headers.get("Authorization") or ""
        if auth.startswith("Bearer "):
            token = auth.split(" ", 1)[1].strip()
    user = None
    if token:
        from shop_bot.data_manager import database
        user = database.get_user_by_auth_token(token)
    if not user or user.get("is_banned"):
        return {"ok": False, "error": "Unauthorized"}
    return _auth_json(request, {"ok": True}, token)


# __all__ — имена, которые пакет раскладывает по остальным модулям, чтобы
# обращение по имени внутри функций разрешалось как до разделения
# (см. __init__.py). Значение берётся из текущей привязки модуля, поэтому
# затенение импортом воспроизводится само.
__all__ = [
    "_issue_email_verification_code",
    "api_email_register",
    "api_email_verify",
    "api_email_resend",
    "api_email_login",
    "api_email_reset_request",
    "api_email_reset_check",
    "api_email_reset_verify",
    "api_auth_logout",
    "api_auth_adopt",
]
