"""Shared support intake for the private Telegram bot, cabinet and Mini App."""
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from shop_bot import support_payments
from shop_bot.data_manager import database
from shop_bot.support_bot import ticket_media as media

PUBLIC_CATEGORIES = {
    "missing": "Не выдан ключ",
    "renewal": "Ключ не продлён",
    "balance": "Баланс не пополнен",
    "connection": "Проблема с подключением",
    "idea": "Предложить идею",
}
CATEGORIES = {**PUBLIC_CATEGORIES, "refund": "Возврат средств"}
REFUND_INVITATION = (
    "Поддержка открыла форму возврата. Нажмите «Оформить возврат» и укажите данные оплаты. "
    "После этого мы проверим заявку и сообщим решение."
)
REASONS = {
    "no_access": "Доступ не предоставлен",
    "connection": "Проблемы с подключением или качеством связи",
    "mistake": "Ошибочная покупка или продление",
    "auto": "Спорное автопродление",
    "unused": "Услуга больше не нужна",
    "other": "Другая причина",
}
_FIELDS = {"region": "Регион", "operator": "Оператор", "program": "Программа"}
_ATTACHMENTS = {"ping": "Пинг", "settings": "Настройки программы", "receipt": "Подтверждение оплаты"}
_LOG = logging.getLogger(__name__)

PING_SKIPPED = "Пользователь пропустил проверку пинга."
PING_GUIDES = {
    "uxway": "1. На главном экране откройте список серверов своей подписки.\n"
             "2. Над списком нажмите значок спидометра или «Проверить пинг серверов».",
    "dodo app": "1. На главном экране найдите свой ключ и разверните список серверов.\n"
                "2. Нажмите круглую кнопку проверки пинга рядом с кнопкой обновления ключа.",
    "incy": "1. Откройте вкладку «Серверы» или «Сервера».\n"
            "2. На iPhone нажмите молнию вверху, на Android — кнопку проверки, "
            "на компьютере — спидометр рядом с названием подписки.",
    "happ": "1. На главном экране найдите свою подписку.\n"
            "2. Нажмите значок спидометра рядом с её названием, чтобы проверить все серверы.",
    "default": "1. Откройте список серверов в приложении.\n"
               "2. Найдите и нажмите «Пинг», «Ping» или «Проверить задержку».",
}
PING_RESULT = ("3. Дождитесь результата рядом с названиями серверов и сделайте снимок экрана. "
               "Подойдут числа в мс, цветные значки или сообщение об ошибке.")


def _check_access(conn, uid):
    if type(uid) is not int or not 0 < uid < 2**63:
        raise ValueError("Не удалось определить пользователя.")
    if conn.execute("SELECT 1 FROM users WHERE telegram_id=? AND is_banned=1", (uid,)).fetchone():
        raise ValueError("Аккаунт заблокирован.")


def can_invite_refund(ticket):
    return bool(ticket and ticket.get("status") == "open"
                and ticket.get("category") not in ("idea", "refund")
                and not ticket.get("refund_requested_at"))


def can_request_refund(ticket):
    return can_invite_refund(ticket) and bool(ticket.get("refund_invited_at"))


def invite_refund(ticket, actor: str) -> bool:
    """После проверки администратора в панели/форуме. Отметка не является одобрением."""
    with closing(sqlite3.connect(database.DB_FILE, timeout=10)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM support_tickets WHERE ticket_id=?", (ticket["ticket_id"],)).fetchone()
        current = dict(row) if row else {}
        if (not can_invite_refund(current) or current["refund_invited_at"]
                or any(current[key] != ticket.get(key) for key in ("user_id", "forum_chat_id", "message_thread_id"))):
            return False
        conn.execute("""
            UPDATE support_tickets SET refund_invited_at=CURRENT_TIMESTAMP,
                refund_invited_by=?, updated_at=CURRENT_TIMESTAMP WHERE ticket_id=?
        """, (actor, ticket["ticket_id"]))
        conn.execute("INSERT INTO support_messages(ticket_id,sender,content) VALUES(?,'admin',?)",
                     (ticket["ticket_id"], REFUND_INVITATION))
    return True


def options(user_id: int, *, offset: int = 0) -> dict:
    if type(offset) is not int or not 0 <= offset <= 100_000:
        raise ValueError("Некорректная страница платежей.")
    with closing(sqlite3.connect(database.DB_FILE)) as conn:
        conn.row_factory = sqlite3.Row
        _check_access(conn, user_id)
        profile = conn.execute(
            "SELECT region,operator,program FROM support_profiles WHERE user_id=?", (user_id,)
        ).fetchone()
        catalogs = {kind: [] for kind in _FIELDS}
        for row in conn.execute("SELECT kind,name FROM support_catalog WHERE enabled=1 ORDER BY position,id"):
            catalogs[row["kind"]].append(row["name"])
        payments, more = support_payments.choices(conn, user_id, offset)
        keys = [
            {"key_id": row["key_id"], "label": f"#{row['key_id']} · {row['label']}"}
            for row in conn.execute("""
                SELECT key_id, COALESCE(NULLIF(user_key_name,''),host_name,'Подписка') AS label
                FROM vpn_keys WHERE user_id=? ORDER BY key_id DESC
            """, (user_id,))
        ]
        return {
            "categories": PUBLIC_CATEGORIES.copy(),
            "profile": dict(profile) if profile else {}, "catalogs": catalogs,
            "ping_guides": PING_GUIDES.copy(), "ping_result": PING_RESULT,
            "payments": payments, "has_more": more, "keys": keys,
        }


def _text(data, name, limit, *, required=False):
    value = data.get(name)
    if value is None:
        value = ""
    if not isinstance(value, str) or "\x00" in value or len(value) > limit:
        raise ValueError(f"Проверьте текст: допустимо до {limit} символов.")
    value = value.strip()
    if required and not value:
        raise ValueError("Заполните обязательное поле.")
    return value


def _validate_files(files, required, image_only):
    if not isinstance(files, dict) or set(files) != required:
        if "ping" in required:
            raise ValueError("Приложите скриншот настроек и скриншот пинга или пропустите проверку пинга.")
        if "settings" in required:
            raise ValueError("При пропуске пинга приложите только скриншот настроек программы.")
        if "receipt" in required:
            raise ValueError("Приложите чек или другое подтверждение оплаты.")
        raise ValueError("Лишнее вложение.")
    for content in files.values():
        if not isinstance(content, bytes) or not 0 < len(content) <= media.TICKET_MEDIA_MAX_BYTES:
            raise ValueError("Вложение пустое или больше 10 МБ.")
        kind = media.detect_image_kind_bytes(content[:16])
        if not kind or (image_only and kind[0] == ".pdf"):
            raise ValueError("Пришлите изображение JPEG или PNG." if image_only
                             else "Пришлите файл в формате JPEG, PNG или PDF.")


def _existing_receipt(conn, uid, ticket_id, payment_id=None):
    if type(ticket_id) is not int or not 0 < ticket_id < 2**63:
        return False
    row = conn.execute("""
        SELECT t.payment_id, m.media FROM support_tickets t
        JOIN support_messages m ON t.ticket_id=m.ticket_id
        WHERE t.user_id=? AND t.ticket_id=? AND t.status='open'
          AND t.category IN ('missing','renewal','balance') AND t.payment_id IS NOT NULL
          AND m.sender='user' AND m.attachment_kind='receipt' AND m.media IS NOT NULL
        ORDER BY m.message_id DESC LIMIT 1
    """, (uid, ticket_id)).fetchone()
    if not row or (payment_id is not None and row["payment_id"] != payment_id):
        return False
    base = Path(database.get_ticket_media_root()).resolve()
    path = (base / row["media"]).resolve()
    return path.parent == base / str(ticket_id) and path.is_file() and bool(media.detect_image_kind(path))


def reusable_receipt(user_id: int, ticket_id: int) -> bool:
    with closing(sqlite3.connect(database.DB_FILE)) as conn:
        conn.row_factory = sqlite3.Row
        _check_access(conn, user_id)
        return _existing_receipt(conn, user_id, ticket_id)


def _details(conn, uid, data, files, existing_ticket_id):
    category = _text(data, "category", 20)
    if category not in CATEGORIES:
        raise ValueError("Выберите категорию обращения.")
    text = _text(data, "text", 3500, required=category == "idea")
    details = {"uid": uid, "category": category, "subject": CATEGORIES[category],
               "region": None, "operator": None, "program": None, "reason": None,
               "payment_id": None, "provider_id": None, "snapshot": None, "key_id": None}
    lines = []
    required = set()
    image_only = False
    skip_ping = data.get("skip_ping") is True
    if skip_ping and category != "connection":
        raise ValueError("Пропуск пинга доступен только при проблемах с подключением.")
    if category == "connection":
        required = {"settings"} if skip_ping else {"ping", "settings"}
        image_only = True
        for field, label in _FIELDS.items():
            value = " ".join(_text(data, field, 100, required=True).split())
            details[field] = value
            lines.append(f"{label}: {value}")
        if skip_ping:
            lines.append(PING_SKIPPED)
    elif category != "idea":
        pid = _text(data, "payment_id", 256)
        payment = support_payments.snapshot(conn, uid, pid) if pid else {}
        if payment.get("recent") and category != "refund" and data.get("acknowledge_recent") is not True:
            raise ValueError("Обработка оплаты может занять до 5 минут. Подтвердите отправку обращения.")
        if category == "refund" and pid and not files and _existing_receipt(conn, uid, existing_ticket_id, pid):
            lines.append("Подтверждение оплаты уже приложено к обращению.")
        elif not payment.get("verified_debit"):
            required = {"receipt"}
            image_only = payment.get("internal", data.get("internal") is True)
        if payment:
            details.update(payment_id=pid, provider_id=payment["provider_id"],
                           snapshot=json.dumps(payment, ensure_ascii=False), key_id=payment["key_id"])
            lines.append("{action} · {amount} · {method} · {date} · {status}".format(**payment))
            if payment["verified_debit"]:
                lines.append("Приложена запись о списании с баланса.")
        else:
            lines.append("Платёж не привязан. Требуется проверка.")
        if category in ("renewal", "refund") and data.get("key_id") not in (None, "", 0):
            key_id = data["key_id"]
            if (type(key_id) is not int or not 0 < key_id < 2**63
                    or details["key_id"] not in (None, key_id)
                    or not conn.execute("SELECT 1 FROM vpn_keys WHERE user_id=? AND key_id=?",
                                        (uid, key_id)).fetchone()):
                raise ValueError("Выберите свою подписку.")
            details["key_id"] = key_id
        if details["key_id"]:
            lines.append(f"Подписка #{details['key_id']}")
        if category == "refund":
            reason = _text(data, "reason", 24)
            if reason not in REASONS:
                raise ValueError("Выберите причину возврата.")
            details["reason"] = reason
            lines.insert(0, f"Запрос возврата: {REASONS[reason]}")
    _validate_files(files, required, image_only)
    if text:
        lines.append(text)
    return details, "\n".join(lines)


def _save_ticket(conn, params, existing):
    uid = params["uid"]
    opened = conn.execute("""
        SELECT ticket_id,category,payment_id,status,refund_invited_at,refund_requested_at FROM support_tickets
        WHERE user_id=? AND status='open' ORDER BY ticket_id DESC LIMIT 1
    """, (uid,)).fetchone()
    if existing is not None or params["category"] == "refund":
        if (type(existing) is not int or not opened or opened["ticket_id"] != existing
                or params["category"] != "refund" or not can_request_refund(dict(opened))
                or opened["payment_id"] not in (None, params["payment_id"])):
            raise ValueError("Запрос возврата недоступен для этого обращения.")
        conn.execute("""
            UPDATE support_tickets SET category='refund', subject=:subject,
                refund_requested_at=refund_invited_at, refund_reason=:reason,
                payment_id=:payment_id, provider_id=:provider_id, payment_snapshot=:snapshot,
                key_id=:key_id, updated_at=CURRENT_TIMESTAMP WHERE ticket_id=:ticket
        """, {**params, "ticket": existing})
        return existing
    if opened:
        raise ValueError("У вас уже есть открытое обращение. Продолжите переписку в нём.")
    counts = conn.execute("""
        SELECT count(*) FILTER (WHERE created_at>=date('now')) AS today,
               count(*) FILTER (WHERE created_at>=datetime('now','-1 hour')) AS recent
        FROM support_tickets WHERE user_id=? AND created_by_admin=0 AND created_at>=datetime('now','-1 day')
    """, (uid,)).fetchone()
    if counts["today"] >= 8:
        raise ValueError("Слишком много обращений за сегодня. Попробуйте завтра.")
    if counts["recent"] >= 5:
        raise ValueError("Слишком много обращений за час. Попробуйте позже.")
    ticket_id = conn.execute("""
        INSERT INTO support_tickets(user_id,subject,category,region,operator,program,
            payment_id,provider_id,payment_snapshot,key_id)
        VALUES(:uid,:subject,:category,:region,:operator,:program,:payment_id,:provider_id,
            :snapshot,:key_id)
    """, params).lastrowid
    if params["category"] == "connection":
        conn.execute("""
            INSERT INTO support_profiles(user_id,region,operator,program)
            VALUES(:uid,:region,:operator,:program) ON CONFLICT(user_id) DO UPDATE SET
                region=excluded.region,operator=excluded.operator,program=excluded.program,
                updated_at=CURRENT_TIMESTAMP
        """, params)
    return ticket_id


def submit(user_id: int, data: dict, files: dict[str, bytes], *, existing_ticket_id=None) -> int:
    """Only publish a complete ticket; clients never supply a snapshot or a stored path."""
    if not isinstance(data, dict):
        raise ValueError("Проверьте данные обращения.")
    paths = []
    try:
        with closing(sqlite3.connect(database.DB_FILE)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            _check_access(conn, user_id)
            params, content = _details(conn, user_id, data, files, existing_ticket_id)
            tid = _save_ticket(conn, params, existing_ticket_id)
            conn.execute("INSERT INTO support_messages(ticket_id,sender,content) VALUES(?,'user',?)",
                         (tid, content))
            for key, label in _ATTACHMENTS.items():
                if key not in files:
                    continue
                path = media.save_ticket_media_bytes(files[key], tid, purge=False)
                if not path:
                    raise ValueError("Не удалось сохранить вложение. Проверьте формат и размер файла.")
                paths.append(Path(database.get_ticket_media_root()) / path)
                conn.execute("""
                    INSERT INTO support_messages(ticket_id,sender,content,media,attachment_kind)
                    VALUES(?,'user',?,?,?)
                """, (tid, label, path, key))
        return tid
    except Exception:
        # On conversion the directory can contain earlier files. Only remove
        # the UUID paths created by this call, never the entire ticket.
        for path in paths:
            try:
                path.unlink(missing_ok=True)
                media.remove_empty_ticket_folder(str(path.parent))
            except OSError:
                _LOG.exception("Ошибка очистки вложения отменённого обращения")
        raise
