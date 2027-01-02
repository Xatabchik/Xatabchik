"""Поддержка кабинета и Mini App: создание, переписка и закрытые вложения."""


# Импорт значением, а не через _link_namespace(): эти имена нужны уже в
# момент импорта — в декораторах маршрутов, аннотациях и значениях по
# умолчанию, то есть раньше, чем пакет успевает связать пространства имён.
# Модули-владельцы маршрутов не регистрируют, поэтому их ранний импорт
# порядок маршрутов не сдвигает.
from shop_bot.webapp.web_router._app import app
from shop_bot.webapp.web_router._core import SUPPORT_RATE_LIMIT, limiter
from shop_bot.webapp.web_router.models import (
    SupportMessageSendRequest,
    SupportOptionsRequest,
    SupportStatusRequest,
    SupportTicketRequest,
)


import asyncio
import sqlite3
from contextlib import closing
from fastapi import File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.datastructures import UploadFile as FormFile
from shop_bot.data_manager.remnawave_repository import get_setting
from shop_bot.support_bot.ticket_media import TICKET_MEDIA_MAX_BYTES
import os
from datetime import datetime
import html
import time
from collections import deque
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton


def _support_request_guard(request: Request) -> JSONResponse | None:
    """До разбора multipart: отклонить чужой origin и ограничить размер тела."""
    headers = request.headers
    origin = headers.get("origin")
    scheme = "https" if _request_is_https(request) else "http"
    if (
        headers.get("sec-fetch-site", "same-origin") != "same-origin"
        or (origin is not None and origin != f"{scheme}://{request.url.netloc}")
        or (not origin and request.cookies.get("auth_token")
            and request.url.path.rsplit("/", 1)[-1] in {"create", "send", "upload", "close"}
            and headers.get("x-requested-with") != "XMLHttpRequest")
    ):
        return JSONResponse({"ok": False, "error": "Недопустимый источник запроса"}, status_code=403)

    # FastAPI буферизует multipart ещё до вызова обработчика. Размер должен
    # быть известен HTTP-серверу; отдельно проверяем каждый файл ниже.
    path = request.url.path
    if path in ("/api/support/create", "/api/support/upload"):
        try:
            length = int(headers.get("content-length", ""))
        except ValueError:
            length = -1
        if length < 0 or "transfer-encoding" in headers:
            return JSONResponse({"ok": False, "error": "Не указан размер запроса"}, status_code=411)
        files = 2 if path.endswith("/create") else 1
        if not headers.get("content-type", "").lower().startswith("multipart/form-data"):
            files = 0
        if length > files * TICKET_MEDIA_MAX_BYTES + 64 * 1024:
            return JSONResponse({"ok": False, "error": "Слишком большой запрос"}, status_code=413)
    return None


def _support_user(request: Request, req: SupportStatusRequest):
    return _require_authenticated_user(
        request, token=req.token, init_data=req.init_data,
        data={"expected_user_id": req.expected_user_id},
    )


async def _read_support_files(files: dict[str, FormFile]) -> dict[str, bytes]:
    # Не загружаем даже первый файл в память, если второй заведомо велик.
    if any(f.size is not None and f.size > TICKET_MEDIA_MAX_BYTES for f in files.values()):
        raise ValueError("Файл больше 10 МБ")
    result = {}
    for name, file in files.items():
        payload = await file.read(TICKET_MEDIA_MAX_BYTES + 1)
        if len(payload) > TICKET_MEDIA_MAX_BYTES:
            raise ValueError("Файл больше 10 МБ")
        result[name] = payload
    return result


def _support_rate_response() -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": "Слишком много запросов. Подождите минуту."},
        status_code=429,
    )


def _support_user_rate_limited(user_id: int, action: str, limit: int, window: float) -> bool:
    key = f"{int(user_id)}:{action}"
    now = time.time()
    with _SUPPORT_HITS_LOCK:
        q = _SUPPORT_HITS.setdefault(key, deque())
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        return False


def _support_too_fast(user_id: int, min_interval: float | None = None) -> bool:
    if min_interval is None:
        min_interval = SUPPORT_MIN_INTERVAL_SECONDS
    key = f"{int(user_id)}:gap"
    now = time.time()
    with _SUPPORT_HITS_LOCK:
        last = _SUPPORT_LAST.get(key, 0.0)
        if now - last < min_interval:
            return True
        _SUPPORT_LAST[key] = now
        return False


def _clip_support_text(value: str | None, max_len: int) -> str:
    return (value or "").strip()[:max_len]


def _tickets_created_today_count(tickets) -> int:
    today = datetime.utcnow().strftime("%Y-%m-%d")
    n = 0
    for t in tickets or []:
        created = str(t.get("created_at") or "")
        if created.startswith(today):
            n += 1
    return n


def _public_ticket_row(ticket: dict) -> dict:
    from shop_bot.smart_support import can_request_refund

    return {
        "ticket_id": ticket.get("ticket_id"),
        "subject": ticket.get("subject") or "Обращение без темы",
        "category": ticket.get("category"),
        "status": ticket.get("status"),
        "can_request_refund": can_request_refund(ticket),
        "updated_at": ticket.get("updated_at"),
    }


def _public_ticket_messages(messages) -> list[dict]:
    from shop_bot.support_bot.ticket_media import public_support_message

    items = []
    for m in messages or []:
        if m.get("sender") == "note":
            continue
        items.append(public_support_message(m))
    return items


def _ticket_owned_by(ticket: dict | None, user_id: int) -> bool:
    if not ticket:
        return False
    try:
        return int(ticket.get("user_id") or 0) == int(user_id)
    except (TypeError, ValueError):
        return False


async def _notify_webapp_support(
    user_id: int,
    ticket: dict,
    *,
    title: str,
    body: str,
    new_ticket: bool = False,
) -> None:
    token = get_setting("support_bot_token")
    if not token:
        return
    bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        try:
            tg_user = await bot.get_chat(user_id)
            username_display = f"@{tg_user.username}" if getattr(tg_user, "username", None) else f"ID {user_id}"
        except Exception:
            username_display = f"ID {user_id}"
        safe_body = html.escape(_clip_support_text(body, 400))
        notification_text = (
            f"{title}\n\n"
            f"👤 <b>USER:</b> (<code>{user_id}</code> - {html.escape(str(username_display))} )\n"
            f"📝 <b>ID тикета:</b> <code>#{ticket.get('ticket_id')}</code>\n"
            f"💬 <b>Тема:</b> <i>{html.escape(str(ticket.get('subject') or 'Без темы')[:64])}</i>\n\n"
            f"💌 Сообщения:\n"
            f"<blockquote>{safe_body}</blockquote>"
        )
        forum_chat_id = ticket.get("forum_chat_id") or (new_ticket and get_setting("support_forum_chat_id"))
        thread_id = ticket.get("message_thread_id")
        if forum_chat_id and (thread_id or new_ticket):
            try:
                from shop_bot.support_bot import forum

                if not thread_id:
                    thread_id = await forum.create_topic(bot, forum_chat_id, ticket, username_display)
                card = await asyncio.to_thread(forum.card_text, notification_text, user_id)
                await bot.send_message(
                    chat_id=int(forum_chat_id),
                    message_thread_id=int(thread_id),
                    text=card,
                    reply_markup=forum.admin_actions(ticket["ticket_id"]),
                )
                return
            except Exception as e:
                logger.warning("Error mirroring webapp support to forum: %s", e)
        admin_ids_str = get_setting("admin_ids") or ""
        admin_ids = [aid.strip() for aid in admin_ids_str.split(",") if aid.strip()]
        for aid in admin_ids:
            try:
                await bot.send_message(
                    chat_id=int(aid),
                    text=notification_text,
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="💬 Ответить", callback_data=f"admin_reply_dm_{ticket.get('ticket_id')}")]
                    ]),
                )
            except Exception:
                pass
    finally:
        await bot.session.close()


@app.post("/api/support/status")
async def api_support_status(req: SupportStatusRequest, request: Request):
    try:
        user = _support_user(request, req)
        if not user:
            return _unauthorized()
        user_id = int(user["telegram_id"])

        from shop_bot.data_manager.remnawave_repository import get_user_tickets, get_ticket_messages

        tickets = get_user_tickets(user_id) or []
        open_tickets = [t for t in tickets if t.get("status") == "open"]
        payload = {
            "ok": True,
            "has_ticket": False,
            "tickets": [_public_ticket_row(t) for t in tickets],
        }
        if not open_tickets:
            return payload

        ticket = max(open_tickets, key=lambda t: int(t["ticket_id"]))
        payload.update({
            "has_ticket": True,
            **_public_ticket_row(ticket),
            "messages": _public_ticket_messages(get_ticket_messages(ticket["ticket_id"])),
        })
        return payload
    except Exception as e:
        logger.error(f"Error in support status: {e}")
        return {"ok": False, "error": "Не удалось выполнить запрос"}


def _support_refund_ticket(ticket_id: int, user_id: int):
    from shop_bot.data_manager.remnawave_repository import get_ticket
    from shop_bot.smart_support import can_request_refund

    ticket = get_ticket(ticket_id)
    if not _ticket_owned_by(ticket, user_id) or not can_request_refund(ticket):
        raise ValueError("Обращение недоступно для запроса возврата")
    return ticket


def _support_options(user_id: int, req: SupportOptionsRequest):
    from shop_bot import smart_support, support_payments
    from shop_bot.data_manager import database

    ticket = _support_refund_ticket(req.existing_ticket_id, user_id) if req.existing_ticket_id else None
    options = smart_support.options(user_id, offset=req.offset)
    if ticket:
        options["reasons"] = smart_support.REASONS.copy()
    if ticket and ticket.get("payment_id"):
        # The linked operation may be older than the last two. Re-check its
        # owner instead of trusting cached metadata or a client-supplied ID.
        with closing(sqlite3.connect(database.DB_FILE)) as conn:
            conn.row_factory = sqlite3.Row
            payment = support_payments.snapshot(conn, user_id, ticket["payment_id"])
        options["selected_payment"] = {
            key: payment[key] for key in (
                "payment_id", "amount", "method", "date", "status", "action", "key_id", "internal", "verified_debit",
            )
        }
        options["selected_payment"]["receipt_on_file"] = smart_support.reusable_receipt(
            user_id, req.existing_ticket_id,
        )
    return options


@app.post("/api/support/options")
@limiter.limit(SUPPORT_RATE_LIMIT)
async def api_support_options(req: SupportOptionsRequest, request: Request):
    user = _support_user(request, req)
    if not user:
        return _unauthorized()
    try:
        options = await asyncio.to_thread(_support_options, int(user["telegram_id"]), req)
        return {"ok": True, **options}
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except Exception:
        logger.exception("Error loading support options")
        return {"ok": False, "error": "Не удалось загрузить данные обращения"}


@app.post("/api/support/create")
@limiter.limit(SUPPORT_RATE_LIMIT)
async def api_support_create(request: Request):
    from shop_bot import smart_support
    from shop_bot.data_manager.remnawave_repository import get_ticket, get_user_tickets

    try:
        async with request.form(max_files=2, max_fields=20) as form:
            if len(form) != len(form.multi_items()):
                return {"ok": False, "error": "Поле указано несколько раз"}
            uploads = {k: v for k, v in form.items() if isinstance(v, FormFile)}
            fields = {k: v for k, v in form.items() if k not in uploads}
            try:
                if request.headers.get("content-type", "").startswith("application/json"):
                    fields = await request.json()
                req = SupportTicketCreateRequest.model_validate(fields)
            except ValueError:
                return {"ok": False, "error": "Проверьте поля обращения"}
            user = _support_user(request, req)
            if not user:
                return _unauthorized()
            user_id = int(user["telegram_id"])
            if req.category not in smart_support.CATEGORIES:
                return {"ok": False, "error": "Выберите категорию обращения"}
            allowed = {"connection": {"ping", "settings"}, "idea": set()}.get(req.category, {"receipt"})
            if uploads.keys() - allowed:
                return {"ok": False, "error": "Проверьте типы вложений"}

            existing = req.existing_ticket_id
            if req.category == "refund" and existing is None:
                return {"ok": False, "error": "Форму возврата открывает поддержка в вашем обращении."}
            if existing is not None:
                if req.category != "refund":
                    return {"ok": False, "error": "Обращение недоступно для запроса возврата"}
                try:
                    _support_refund_ticket(existing, user_id)
                except ValueError as e:
                    return {"ok": False, "error": str(e)}
            elif _tickets_created_today_count(get_user_tickets(user_id)) >= SUPPORT_CREATE_DAILY_MAX:
                return {"ok": False, "error": "Сегодня слишком много обращений. Напишите в открытый тикет или завтра."}
            if _support_user_rate_limited(user_id, "create", SUPPORT_CREATE_PER_HOUR, 3600):
                return _support_rate_response()
            if uploads and _support_user_rate_limited(user_id, "upload", SUPPORT_UPLOAD_PER_MINUTE, 60):
                return _support_rate_response()

            data = req.model_dump(
                exclude_none=True,
                exclude={"token", "init_data", "user_id", "expected_user_id", "existing_ticket_id"},
            )
            try:
                files = await _read_support_files(uploads)
                ticket_id = await asyncio.to_thread(
                    smart_support.submit, user_id, data, files, existing_ticket_id=existing,
                )
            except ValueError as e:
                return {"ok": False, "error": str(e)}

        try:
            ticket = get_ticket(ticket_id) or {"ticket_id": ticket_id}
            body = req.text or smart_support.CATEGORIES[req.category]
            if req.skip_ping:
                body = f"{smart_support.PING_SKIPPED}\n{body}"
            await _notify_webapp_support(
                user_id,
                ticket,
                title="📨 <b>Запрос возврата (WebApp)</b>" if existing else "🆕 <b>Новое обращение (WebApp)!</b>",
                body=body,
                new_ticket=existing is None,
            )
        except Exception as e:
            logger.warning("WebApp support notify failed: %s", e)

        return {"ok": True, "ticket_id": ticket_id}
    except Exception as e:
        logger.error(f"Error in support create: {e}")
        return {"ok": False, "error": "Не удалось выполнить запрос"}


@app.post("/api/support/send")
@limiter.limit(SUPPORT_RATE_LIMIT)
async def api_support_send(req: SupportMessageSendRequest, request: Request):
    try:
        user = _support_user(request, req)
        if not user:
            return _unauthorized()
        user_id = int(user["telegram_id"])
        if _support_too_fast(user_id) or _support_user_rate_limited(
            user_id, "send", SUPPORT_SEND_PER_MINUTE, 60
        ):
            return _support_rate_response()

        from shop_bot.data_manager.remnawave_repository import (
            add_support_message,
            get_ticket,
            get_ticket_messages,
        )
        ticket = get_ticket(req.ticket_id)
        if not ticket or ticket.get('user_id') != user_id or ticket.get('status') != 'open':
            return {"ok": False, "error": "Тикет не найден или закрыт"}
        text = _clip_support_text(req.message, SUPPORT_TEXT_MAX_LEN)
        if not text:
            return {"ok": False, "error": "Сообщение пустое"}
        if len(get_ticket_messages(req.ticket_id) or []) >= SUPPORT_MAX_MESSAGES_PER_TICKET:
            return {"ok": False, "error": "В тикете слишком много сообщений. Откройте новое обращение."}

        if not add_support_message(req.ticket_id, sender="user", content=text):
            return {"ok": False, "error": "Сообщение не сохранено. Проверьте, что обращение открыто."}
        try:
            await _notify_webapp_support(
                user_id,
                ticket,
                title="📨 <b>Новое сообщение (WebApp)!</b>",
                body=text,
            )
        except Exception as e:
            logger.warning("WebApp support notify failed: %s", e)

        return {"ok": True}
    except Exception as e:
        logger.error(f"Error in support send: {e}")
        return {"ok": False, "error": "Не удалось выполнить запрос"}


@app.post("/api/support/ticket")
async def api_support_ticket(req: SupportTicketRequest, request: Request):
    try:
        user = _support_user(request, req)
        if not user:
            return _unauthorized()
        user_id = int(user["telegram_id"])
        from shop_bot.data_manager.remnawave_repository import get_ticket, get_ticket_messages, get_user_tickets

        ticket = get_ticket(int(req.ticket_id))
        if not _ticket_owned_by(ticket, user_id):
            return {"ok": False, "error": "Тикет не найден"}
        tickets = get_user_tickets(user_id) or []
        return {
            "ok": True,
            **_public_ticket_row(ticket),
            "messages": _public_ticket_messages(get_ticket_messages(ticket["ticket_id"])),
            "tickets": [_public_ticket_row(t) for t in tickets],
        }
    except Exception as e:
        logger.error("Error in support ticket: %s", e)
        return {"ok": False, "error": "Не удалось выполнить запрос"}


@app.post("/api/support/close")
@limiter.limit(SUPPORT_RATE_LIMIT)
async def api_support_close(req: SupportTicketRequest, request: Request):
    try:
        user = _support_user(request, req)
        if not user:
            return _unauthorized()
        user_id = int(user["telegram_id"])
        from shop_bot.data_manager.remnawave_repository import get_ticket, set_ticket_status

        ticket = get_ticket(int(req.ticket_id))
        if not _ticket_owned_by(ticket, user_id):
            return {"ok": False, "error": "Тикет не найден"}
        if ticket.get("status") == "closed":
            return {"ok": True, "already": True}
        if not set_ticket_status(int(req.ticket_id), "closed"):
            return {"ok": False, "error": "Не удалось закрыть тикет"}
        try:
            await _notify_webapp_support(
                user_id,
                ticket,
                title="✅ <b>Тикет закрыт (WebApp)</b>",
                body="Пользователь закрыл обращение.",
            )
        except Exception as e:
            logger.warning("WebApp support close notify failed: %s", e)
        return {"ok": True}
    except Exception as e:
        logger.error("Error in support close: %s", e)
        return {"ok": False, "error": "Не удалось выполнить запрос"}


@app.get("/api/support/ticket-file/{message_id}")
async def api_support_ticket_file(message_id: int, request: Request):
    """Вложение только владельцу. Без сессии и при чужом id — тот же 404, что у несуществующего URL."""
    user = _require_authenticated_user(request)
    if not user or not 0 < message_id < 2**63:
        return _hidden_not_found()
    user_id = int(user["telegram_id"])
    from shop_bot.data_manager.database import get_support_message, get_ticket, get_ticket_media_root
    from shop_bot.support_bot.ticket_media import detect_image_kind, expire_ticket_media_if_closed_ttl

    msg = get_support_message(int(message_id))
    if not msg or msg.get("sender") == "note" or not msg.get("media"):
        return _hidden_not_found()
    ticket = get_ticket(int(msg["ticket_id"]))
    if not _ticket_owned_by(ticket, user_id):
        return _hidden_not_found()
    try:
        if expire_ticket_media_if_closed_ttl(int(msg["ticket_id"])):
            return _hidden_not_found()
    except Exception:
        logger.exception("TTL webapp ticket file")
        return _hidden_not_found()

    base = os.path.realpath(get_ticket_media_root())
    ticket_dir = os.path.join(base, str(int(msg["ticket_id"])))
    full = os.path.realpath(os.path.join(base, str(msg["media"])))
    if os.path.dirname(full) != ticket_dir or not os.path.isfile(full):
        return _hidden_not_found()
    kind = detect_image_kind(full)
    if kind is None:
        return _hidden_not_found()
    _ext, mimetype = kind
    return FileResponse(
        full,
        media_type=mimetype,
        filename=f"ticket-{message_id}.pdf" if mimetype == "application/pdf" else None,
        content_disposition_type="attachment",
        headers={
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "private, no-store",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )


@app.post("/api/support/upload")
@limiter.limit(SUPPORT_RATE_LIMIT)
async def api_support_upload(
    request: Request,
    file: UploadFile = File(...),
    ticket_id: int = Form(..., gt=0, lt=2**63),
    token: str | None = Form(None),
    caption: str = Form(""),
    init_data: str | None = Form(None),
    expected_user_id: int | None = Form(None),
):
    try:
        user = _require_authenticated_user(
            request, token=token, init_data=init_data, data={"expected_user_id": expected_user_id},
        )
        if not user:
            return _unauthorized()
        user_id = int(user["telegram_id"])
        from shop_bot.data_manager.remnawave_repository import add_support_message, get_ticket
        from shop_bot.support_bot.ticket_media import save_ticket_media_bytes

        ticket = get_ticket(int(ticket_id))
        if not _ticket_owned_by(ticket, user_id) or ticket.get("status") != "open":
            return {"ok": False, "error": "Тикет не найден или закрыт"}
        if _support_too_fast(user_id) or _support_user_rate_limited(
            user_id, "upload", SUPPORT_UPLOAD_PER_MINUTE, 60
        ):
            return _support_rate_response()
        from shop_bot.data_manager.remnawave_repository import get_ticket_messages

        if len(get_ticket_messages(int(ticket_id)) or []) >= SUPPORT_MAX_MESSAGES_PER_TICKET:
            return {"ok": False, "error": "В тикете слишком много сообщений. Откройте новое обращение."}

        try:
            payload = (await _read_support_files({"file": file}))["file"]
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        rel = save_ticket_media_bytes(payload, int(ticket_id))
        if not rel:
            return {"ok": False, "error": "Можно прикрепить JPEG, PNG или PDF до 10 МБ"}
        text = _clip_support_text(caption, SUPPORT_CAPTION_MAX_LEN)
        if not add_support_message(int(ticket_id), sender="user", content=text, media=rel):
            from shop_bot.data_manager.database import get_ticket_media_root
            from shop_bot.support_bot.ticket_media import remove_empty_ticket_folder

            # Only the fresh, server-generated file, never earlier attachments.
            path = os.path.join(get_ticket_media_root(), rel)
            try:
                os.unlink(path)
                remove_empty_ticket_folder(os.path.dirname(path))
            except FileNotFoundError:
                pass
            return {"ok": False, "error": "Файл не отправлен. Проверьте, что обращение открыто."}
        try:
            await _notify_webapp_support(
                user_id,
                ticket,
                title="📎 <b>Вложение (WebApp)!</b>",
                body=text or "Файл во вложении.",
            )
        except Exception as e:
            logger.warning("WebApp support upload notify failed: %s", e)
        return {"ok": True}
    except Exception as e:
        logger.error("Error in support upload: %s", e)
        return {"ok": False, "error": "Не удалось выполнить запрос"}


# __all__ — имена, которые пакет раскладывает по остальным модулям, чтобы
# обращение по имени внутри функций разрешалось как до разделения
# (см. __init__.py). Значение берётся из текущей привязки модуля, поэтому
# затенение импортом воспроизводится само.
__all__ = [
    "_support_request_guard",
    "_support_rate_response",
    "_support_user_rate_limited",
    "_support_too_fast",
    "_clip_support_text",
    "_tickets_created_today_count",
    "_public_ticket_row",
    "_public_ticket_messages",
    "_ticket_owned_by",
    "_notify_webapp_support",
    "api_support_status",
    "api_support_options",
    "api_support_create",
    "api_support_send",
    "api_support_ticket",
    "api_support_close",
    "api_support_ticket_file",
    "api_support_upload",
]
