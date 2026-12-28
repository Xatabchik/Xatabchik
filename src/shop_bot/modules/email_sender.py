"""
Отправка писем с кодом активации email (подтверждение адреса при веб-регистрации).

Настройки SMTP берутся из общей таблицы bot_settings (см. панель администратора,
раздел «Настройки» → «Email / SMTP»): smtp_host, smtp_port, smtp_user, smtp_password,
smtp_from_email, smtp_use_tls.

Имя отправителя и тема письма берутся из названия сервиса (webapp_title /
panel_brand_title), а не из хардкода репозитория.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import time
from email.mime.text import MIMEText
from email.utils import formataddr

from shop_bot.data_manager.database import get_setting

logger = logging.getLogger(__name__)

# Известные провайдеры, у которых обычная учётная запись почты недостаточна для
# SMTP-авторизации — им требуется отдельный «пароль для внешних приложений».
_APP_PASSWORD_HINTS = {
    "mail.ru": "Mail.ru требует отдельный «пароль для внешних приложений» "
                "(Настройки почты → Пароль для внешних приложений), обычный пароль от аккаунта не подойдёт.",
    "yandex.ru": "Yandex почта требует «пароль приложения» при включённой двухфакторной аутентификации.",
    "gmail.com": "Gmail требует «пароль приложения» (App Password) — обычный пароль аккаунта Google не подходит, "
                 "также нужно включить двухфакторную аутентификацию.",
}


def _get_service_name() -> str:
    """Название сервиса для From/Subject писем (не хардкод репозитория)."""
    for key in ("webapp_title", "panel_brand_title"):
        value = (get_setting(key) or "").strip()
        if value:
            return value
    return "Сервис"


def _get_smtp_settings() -> dict:
    host = (get_setting("smtp_host") or "").strip()
    port_raw = (get_setting("smtp_port") or "587").strip()
    try:
        port = int(port_raw)
    except ValueError:
        port = 587
    user = (get_setting("smtp_user") or "").strip()
    password = get_setting("smtp_password") or ""
    from_email = (get_setting("smtp_from_email") or user).strip()
    use_tls_raw = (get_setting("smtp_use_tls") or "true").strip().lower()
    use_tls = use_tls_raw in ("1", "true", "yes", "on")
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "from_email": from_email,
        "use_tls": use_tls,
    }


def _auth_hint_for_host(host: str) -> str:
    host_lower = (host or "").lower()
    for domain, hint in _APP_PASSWORD_HINTS.items():
        if domain in host_lower:
            return hint
    return "Проверьте логин/пароль в настройках SMTP и убедитесь, что для аккаунта разрешён доступ по SMTP."


def is_smtp_configured() -> bool:
    """Проверить, заполнены ли минимально необходимые настройки SMTP."""
    settings = _get_smtp_settings()
    return bool(settings["host"] and settings["user"] and settings["password"])


def _send_once(host: str, port: int, settings: dict, to_email: str, message: MIMEText, connect_timeout: float) -> None:
    if port == 465:
        # Порт 465 — implicit TLS (SMTPS), STARTTLS здесь не нужен/не поддерживается.
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(host, port, timeout=connect_timeout, context=context) as server:
            server.login(settings["user"], settings["password"])
            server.sendmail(settings["user"], [to_email], message.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=connect_timeout) as server:
            server.ehlo()
            if settings["use_tls"]:
                context = ssl.create_default_context()
                server.starttls(context=context)
                server.ehlo()
            server.login(settings["user"], settings["password"])
            server.sendmail(settings["user"], [to_email], message.as_string())


def send_plain_email(to_email: str, subject: str, body: str) -> bool:
    """Отправить обычное письмо. False, если SMTP не настроен или отправка не удалась."""
    settings = _get_smtp_settings()
    address = str(to_email or "").strip()
    if not address or not settings["host"] or not settings["user"] or not settings["password"]:
        logger.error("SMTP не настроен или адрес пустой — письмо на %s не отправлено.", address or "—")
        return False
    service_name = _get_service_name()
    message = MIMEText(str(body or ""), "plain", "utf-8")
    message["Subject"] = str(subject or service_name)
    message["From"] = formataddr((service_name, settings["from_email"] or settings["user"]))
    message["To"] = address
    try:
        _send_once(settings["host"], settings["port"], settings, address, message, connect_timeout=10)
        return True
    except Exception as exc:
        logger.error("Не удалось отправить письмо на %s: %s", address, exc)
        return False


def send_activation_code(to_email: str, code: str, max_attempts: int = 2, retry_delay_seconds: float = 1.5) -> bool:
    """Отправить письмо с одноразовым кодом активации email.

    При кратковременных сетевых сбоях (обрыв соединения/таймаут) делает до
    `max_attempts` попыток с небольшой паузой между ними — SMTP-серверы shared
    хостинга нередко отвечают не сразу или временно недоступны на пару секунд.
    Ошибки авторизации (неверный логин/пароль) не повторяются — повтор здесь
    не поможет и может привести к временной блокировке аккаунта на стороне провайдера.

    Возвращает True при успешной отправке, False в случае любой ошибки
    (ошибка подробно логируется, но не поднимается наружу, чтобы не ронять запрос).
    """
    settings = _get_smtp_settings()

    if not settings["host"] or not settings["user"] or not settings["password"]:
        logger.error(
            "SMTP не настроен (host/user/password пустые) — не удалось отправить код активации на %s. "
            "Заполните настройки Email/SMTP в админ-панели.",
            to_email,
        )
        return False

    service_name = _get_service_name()
    subject = f"{service_name}: код подтверждения email"
    body = (
        f"Ваш код подтверждения для {service_name}: {code}\n\n"
        f"Код действителен 10 минут. Если вы не запрашивали регистрацию — просто игнорируйте это письмо."
    )

    message = MIMEText(body, "plain", "utf-8")
    message["Subject"] = subject
    message["From"] = formataddr((service_name, settings["from_email"] or settings["user"]))
    message["To"] = to_email

    host = settings["host"]
    port = settings["port"]

    for attempt in range(1, max_attempts + 1):
        try:
            _send_once(host, port, settings, to_email, message, connect_timeout=10)
            return True
        except smtplib.SMTPAuthenticationError as e:
            hint = _auth_hint_for_host(host)
            logger.error(
                "Не удалось отправить письмо активации на %s: SMTP-сервер отклонил логин/пароль (%s). %s",
                to_email, e, hint,
            )
            return False
        except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected, ConnectionError, TimeoutError, OSError) as e:
            if attempt < max_attempts:
                logger.warning(
                    "Попытка %s/%s подключиться к SMTP-серверу %s:%s для отправки письма на %s не удалась (%s). "
                    "Повтор через %.1fс...",
                    attempt, max_attempts, host, port, to_email, e, retry_delay_seconds,
                )
                time.sleep(retry_delay_seconds)
                continue
            logger.error(
                "Не удалось отправить письмо активации на %s: не удалось подключиться к SMTP-серверу %s:%s (%s) "
                "после %s попыток. Проверьте адрес/порт сервера и доступность сети из контейнера.",
                to_email, host, port, e, max_attempts,
            )
            return False
        except Exception as e:
            logger.error("Не удалось отправить письмо активации на %s: %s", to_email, e)
            return False
    return False
