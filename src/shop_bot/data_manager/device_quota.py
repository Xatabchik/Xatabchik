"""Дополнительные места HWID одного ключа. Срок фиксируется при выставлении счёта."""

import json
import logging
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from shop_bot.data_manager import database, key_write_guard

logger = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))


def init_schema(cursor: sqlite3.Cursor) -> None:
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS key_device_addons (
            payment_id TEXT PRIMARY KEY,
            key_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            devices INTEGER NOT NULL CHECK (devices > 0),
            expires_at INTEGER NOT NULL,
            target INTEGER NOT NULL,
            state TEXT NOT NULL,
            metadata TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_device_addons_key ON key_device_addons(key_id, state)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_device_addons_due ON key_device_addons(state, expires_at)")


def _now() -> int:
    return int(time.time())


def _expiry(key: dict) -> int:
    try:
        dt = datetime.fromisoformat(str(key.get("expire_at") or key.get("expiry_date")))
        return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())
    except (ValueError, OverflowError, OSError):
        return 0


def display_expiry(ts: int) -> str:
    return datetime.fromtimestamp(ts, MSK).strftime("%d.%m.%Y %H:%M МСК")


def _active(key_id: int, now: int) -> tuple[int, int | None, int | None]:
    with sqlite3.connect(database.DB_FILE) as conn:
        return conn.execute(
            "SELECT COALESCE(SUM(devices),0), MIN(expires_at), MAX(expires_at) FROM key_device_addons "
            "WHERE key_id=? AND state='active' AND expires_at>?", (key_id, now),
        ).fetchone()


def extra_devices(key_id: int) -> int:
    return _active(key_id, _now())[0]


def _price(monthly, days: int) -> float:
    amount = Decimal(str(monthly)) * days / 30
    return float(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _plan(key: dict) -> dict:
    # Нельзя продавать места по случайному первому тарифу хоста.
    plan = database.resolve_plan_for_key(key, allow_host_fallback=False)
    if not plan or plan.get("host_name") != key.get("host_name"):
        return {}
    return plan


def _eligible(key: dict, plan: dict, now: int) -> bool:
    return bool(
        plan.get("is_active") and _expiry(key) > now and key.get("remnawave_user_uuid")
        and not key.get("missing_from_server_at") and not database.key_is_unbilled_trial_or_gift(key)
    )


def _pending(key_id: int) -> bool:
    with sqlite3.connect(database.DB_FILE) as conn:
        return conn.execute("SELECT 1 FROM key_device_addons WHERE key_id=? AND state='pending'",
                            (key_id,)).fetchone() is not None


def _options(key: dict, now: int, paid_days: int | None = None) -> dict:
    from shop_bot.data_manager import device_catalog

    plan = _plan(key)
    base = max(0, int(plan.get("hwid_device_limit") or 0))
    extra, until, last = _active(int(key["key_id"]), now)
    total = base + extra if base else 0
    result = dict(base=base, extra=extra, total=total, until=display_expiry(until) if until else "", packages=[])
    if until != last:
        result["multiple_expiries"] = True
    if not base or not _eligible(key, plan, now):
        return result
    maximum, packages = device_catalog.offers(plan)
    # Закрываем повторную покупку ещё до списания, пока неясен результат PATCH.
    # apply_payment повторяет эту проверку под блокировкой ключа.
    if not packages or _pending(key["key_id"]):
        return result
    expiry = _expiry(key)
    # Любая неполная часть суток считается за день. Округляем только итог до копеек.
    days = (expiry - now + 86399) // 86400
    if paid_days is not None:
        if paid_days < days:
            raise ValueError("Оплачен меньший срок")
        days = paid_days
    for package in packages:
        devices = int(package["devices"])
        price = _price(package["price"], days)
        if devices > 0 and total + devices <= maximum and price > 0:
            result["packages"].append(dict(
                package_id=package["package_id"], devices=devices, days=days, price=price,
                expires_at=expiry, until=display_expiry(expiry),
            ))
    return result


def card(key: dict) -> dict:
    try:
        return _options(key, _now())
    except (sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError):
        logger.warning("Не удалось получить квоту устройств ключа %s", key.get("key_id"), exc_info=True)
        return dict(base=0, extra=0, total=0, until="", packages=[])


def quote(user_id: int, key_id: int, package_id: int) -> dict:
    key = database.get_key_by_id(key_id)
    return _quote(key, user_id, package_id)


def _quote(key: dict | None, user_id: int, package_id: int, paid_days: int | None = None) -> dict:
    if not key or key["user_id"] != user_id:
        raise ValueError("Ключ не найден.")
    info = _options(key, _now(), paid_days)
    for package in info["packages"]:
        if package["package_id"] == package_id:
            return dict(
                action="device_topup", key_id=key["key_id"], user_id=user_id, host_name=key["host_name"],
                plan_id=database.parse_plan_id_from_key(key), base=info["base"], extra=info["extra"],
                **package,
            )
    raise ValueError("Пакет недоступен или превышает лимит устройств. Обновите карточку ключа.")


@asynccontextmanager
async def _locked_key(key_id: int):
    key = database.get_key_by_id(key_id)
    if not key:
        raise ValueError("Ключ не найден")
    identity = key_write_guard.make_lock_key(key["host_name"], key["key_email"])
    lock = await key_write_guard.acquire_lock(identity, context=f"device_topup key_id={key_id}")
    if not lock.acquired:
        raise RuntimeError("Ключ занят")
    try:
        with key_write_guard.track_inflight():
            current = database.get_key_by_id(key_id)
            if not current or (current["host_name"], current["key_email"]) != (key["host_name"], key["key_email"]):
                raise ValueError("Ключ изменился")
            yield current
    finally:
        key_write_guard.release_lock(lock.lock_key, lock.owner)


async def _panel(key: dict) -> dict:
    from shop_bot.modules import remnawave_api

    user = await remnawave_api.lookup_panel_user(
        key["remnawave_user_uuid"], email=key["key_email"], host_name=key["host_name"],
    )
    if not user or user.get("hwidDeviceLimit") is None:
        raise ValueError("Не удалось подтвердить лимит на панели")
    return user


SYNC_PAGE_SIZE = 30


def _sync_limits(key: dict, host_name: str) -> dict | None:
    """Только ключи, наследующие конечный лимит. Не трогаем индивидуальные тарифы."""
    if key.get("host_name") != host_name:
        return None
    plan = _plan(key)
    now = _now()
    base = int(plan.get("hwid_device_limit") or 0)
    if (not plan.get("inherit_hwid_limit") or base <= 0 or not _eligible(key, plan, now)
            or _pending(key["key_id"])):
        return None
    extra = _active(key["key_id"], now)[0]
    return dict(host=host_name, key_id=key["key_id"], user_id=key["user_id"], email=key["key_email"],
                ref=key["remnawave_user_uuid"], plan_id=plan["plan_id"], plan_name=plan["plan_name"],
                base=base, extra=extra, target=base + extra)


async def preview_host_limits(host_name: str, page: int) -> tuple[list[dict], bool]:
    """Ограничиваем число запросов к панели одной страницей, без записи в ключи."""
    from shop_bot.modules import remnawave_api

    with sqlite3.connect(database.DB_FILE) as conn:
        ids = conn.execute(
            "SELECT key_id FROM vpn_keys WHERE host_name=? ORDER BY key_id DESC LIMIT ? OFFSET ?",
            (host_name, SYNC_PAGE_SIZE + 1, (page - 1) * SYNC_PAGE_SIZE),
        ).fetchall()

    async def inspect(key_id):
        key = database.get_key_by_id(key_id)
        row = _sync_limits(key, host_name) if key else None
        if row:
            row["actual"] = int((await _panel(key))["hwidDeviceLimit"])
        return row

    batch = ids[:SYNC_PAGE_SIZE]
    results = await remnawave_api.gather_limited(inspect(key_id) for key_id, in batch)
    rows = []
    for (key_id,), result in zip(batch, results):
        if isinstance(result, BaseException):
            rows.append(dict(key_id=key_id, error=True))
        elif result:
            rows.append(result)
    return rows, len(ids) > SYNC_PAGE_SIZE


async def sync_host_limits(rows: list[dict]) -> dict[str, list[int]]:
    """Применить только подтверждённые изменения, проверив снимок под замком ключа."""
    from shop_bot.modules import remnawave_api

    async def sync(row):
        async with _locked_key(row["key_id"]) as key:
            panel = await _panel(key)
            actual = int(panel["hwidDeviceLimit"])
            current = _sync_limits(key, row["host"])
            if not current or actual == current["target"] or {**current, "actual": actual} != row:
                return "skipped"
            await remnawave_api.update_user_device_limit(key["host_name"], panel, current["target"])
            return "updated"

    summary = {"updated": [], "skipped": [], "failed": []}
    for row, result in zip(rows, await remnawave_api.gather_limited(sync(row) for row in rows)):
        if isinstance(result, BaseException):
            logger.warning("Ошибка синхронизации квоты ключа %s: %s", row["key_id"], result)
            result = "failed"
        summary[result].append(row["key_id"])
    return summary


def _finish(meta: dict, target: int) -> None:
    """Повторная сверка может повторить запись чека, но не начисление или статистику."""
    user_id, pid = int(meta["user_id"]), meta["payment_id"]
    username = (database.get_user(user_id) or {}).get("username") or f"@{user_id}"
    if not database.log_transaction(
        username, None, pid, user_id, "paid", meta["price"], None, None,
        meta["payment_method"], json.dumps({**meta, "device_limit": target}, ensure_ascii=False),
    ):
        raise RuntimeError("Не записан платёж за устройства")
    with sqlite3.connect(database.DB_FILE) as conn:
        if conn.execute(
            "UPDATE key_device_addons SET state='active' WHERE payment_id=? AND state='pending'", (pid,),
        ).rowcount:
            conn.execute("UPDATE users SET total_spent=COALESCE(total_spent,0)+? WHERE telegram_id=?",
                         (meta["price"], user_id))
    # Не начислять комиссию за отклонённые или возвращённые докупки.
    if meta.get("factory_bot_id"):
        try:
            database.accrue_partner_commission(
                meta["factory_bot_id"], pid, user_id, meta["price"], meta["payment_method"], 35.0,
            )
        except Exception:
            logger.exception("Ошибка комиссии по докупке устройств %s", pid)


class PendingConfirmation(Exception):
    """PATCH мог примениться. До сверки нельзя возвращать деньги или повторять выдачу."""


async def apply_payment(metadata: dict) -> int:
    """Применить серверный счёт один раз под тем же замком, что и продление."""
    from shop_bot.modules import remnawave_api

    key_id = int(metadata["key_id"])
    pid = metadata["payment_id"]
    async with _locked_key(key_id) as key:
        user_id = int(metadata["user_id"])
        # Вебхук может прийти на следующие сутки. Проверяем стоимость оплаченных дней.
        current = _quote(key, user_id, int(metadata["package_id"]), int(metadata["days"]))
        for field in ("plan_id", "host_name", "devices", "base", "expires_at"):
            if str(metadata[field]) != str(current[field]):
                raise ValueError(f"Изменились условия докупки: {field}")
        if float(metadata["price"]) != current["price"]:
            raise ValueError("Изменилась стоимость пакета")
        panel = await _panel(key)
        previous = current["base"] + current["extra"]
        if int(panel["hwidDeviceLimit"]) != previous:
            raise ValueError("Лимит ключа в панели отличается от тарифа")
        target = previous + current["devices"]
        meta = dict(current, payment_id=pid, payment_method=metadata["payment_method"])
        for field in ("factory_bot_id", "yookassa_payment_id", "platega_transaction_id", "cryptobot_invoice_id",
                      "heleket_uuid", "rollypay_payment_id"):
            if metadata.get(field):
                meta[field] = metadata[field]
        with sqlite3.connect(database.DB_FILE) as conn:
            conn.execute(
                "INSERT INTO key_device_addons(payment_id,key_id,user_id,devices,expires_at,target,state,metadata,created_at)"
                " VALUES(?,?,?,?,?,?,'pending',?,?)",
                (pid, key_id, user_id, current["devices"], current["expires_at"], target, json.dumps(meta), _now()),
            )
        try:
            await remnawave_api.update_user_device_limit(key["host_name"], panel, target)
        except remnawave_api.RemnawaveAPIError as exc:
            if exc.ambiguous:
                raise PendingConfirmation(pid) from exc
            with sqlite3.connect(database.DB_FILE) as conn:
                conn.execute("DELETE FROM key_device_addons WHERE payment_id=?", (pid,))
            raise
        except Exception as exc:
            raise PendingConfirmation(pid) from exc
        try:
            _finish(meta, target)
        except Exception as exc:
            raise PendingConfirmation(pid) from exc
        return target


async def reconcile(bot=None) -> None:
    """Проверять только неопределённые платежи и наступившие окончания докупок."""
    now = _now()
    with sqlite3.connect(database.DB_FILE) as conn:
        due = conn.execute(
            "SELECT DISTINCT key_id FROM key_device_addons JOIN vpn_keys USING(key_id) WHERE "
            "(state='active' AND expires_at<=?) OR (state='pending' AND key_device_addons.created_at<=?)",
            (now, now - 60),
        ).fetchall()
    for (key_id,) in due:
        try:
            async with _locked_key(key_id) as key:
                message = await _reconcile_key(key, now)
        except Exception:
            logger.exception("Не удалось сверить докупку устройств ключа %s", key_id)
            key_write_guard.add_ops_alert(
                "device_quota", f"Не удалось сверить лимит устройств ключа #{key_id}. Проверьте панель.",
                dedupe_seconds=6 * 3600,
            )
            continue
        if message and bot:
            try:
                await bot.send_message(key["user_id"], message)
            except Exception:
                logger.warning("Не удалось сообщить результат сверки ключа %s", key_id)


async def _reconcile_key(key: dict, now: int) -> str | None:
    from shop_bot.modules import remnawave_api

    key_id = key["key_id"]
    with sqlite3.connect(database.DB_FILE) as conn:
        pending = conn.execute(
            "SELECT metadata,target,created_at FROM key_device_addons WHERE key_id=? AND state='pending'", (key_id,),
        ).fetchone()
    panel = await _panel(key)
    actual = int(panel["hwidDeviceLimit"])
    if pending:
        raw, target, created = pending
        meta = json.loads(raw)
        if created > now - 60 or meta["user_id"] != key["user_id"]:
            return
        if actual == target:
            _finish(meta, target)
            return f"✅ Лимит устройств увеличен до {target}. Дополнительные места действуют до {meta['until']}."
        elif actual == target - meta["devices"]:
            pid = meta["payment_id"]
            if (database.refund_payment_once(pid, meta["user_id"], meta["price"], meta["payment_method"])
                    or database.payment_fulfillment_claimed(f"refund:{pid}")):
                with sqlite3.connect(database.DB_FILE) as conn:
                    conn.execute("UPDATE key_device_addons SET state='refunded' WHERE payment_id=?", (pid,))
                return "Не удалось увеличить лимит устройств. Деньги возвращены на баланс."
        else:
            raise RuntimeError("Лимит изменён вручную, требуется сверка")
        return
    with sqlite3.connect(database.DB_FILE) as conn:
        expired = conn.execute(
            "SELECT SUM(devices) FROM key_device_addons WHERE key_id=? AND state='active' AND expires_at<=?",
            (key_id, now),
        ).fetchone()[0]
    if not expired:
        return
    plan = _plan(key)
    if not plan:
        raise ValueError("Не найден текущий тариф")
    base = int(plan.get("hwid_device_limit") or 0)
    target = base + _active(key_id, now)[0] if base else 0
    if actual != target:
        if actual != target + expired:
            raise RuntimeError("Лимит изменён вручную, требуется сверка")
        await remnawave_api.update_user_device_limit(key["host_name"], panel, target)
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute("UPDATE key_device_addons SET state='expired' "
                     "WHERE key_id=? AND state='active' AND expires_at<=?", (key_id, now))
