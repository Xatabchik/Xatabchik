"""Базовые лимиты HWID и пакеты дополнительных устройств (цена в ₽ за 30 дней)."""
import sqlite3
from decimal import Decimal, InvalidOperation

from . import database


def init_schema(cursor: sqlite3.Cursor) -> None:
    for table, column, definition in (
        ("xui_hosts", "hwid_default_limit", "INTEGER"),
        ("xui_hosts", "device_topup_enabled", "INTEGER NOT NULL DEFAULT 0"),
        ("xui_hosts", "device_max_total", "INTEGER NOT NULL DEFAULT 0"),
        ("plans", "device_package_mode", "TEXT NOT NULL DEFAULT 'inherit' "
         "CHECK(device_package_mode IN ('inherit', 'own', 'disabled'))"),
        ("plans", "device_max_total", "INTEGER CHECK(device_max_total > 0)"),
    ):
        database._ensure_table_column(cursor, table, column, definition)
    # В первой версии редактора источник задавался отдельным переключателем.
    # Переносим только явно выбранное наследование, не меняя собственные 0 и числа.
    if any(row[1] == "inherit_hwid_limit" for row in cursor.execute("PRAGMA table_info(plans)")):
        cursor.execute("UPDATE plans SET hwid_device_limit=NULL, inherit_hwid_limit=0 WHERE inherit_hwid_limit=1")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS device_packages (
            package_id INTEGER PRIMARY KEY AUTOINCREMENT,
            host_name TEXT REFERENCES xui_hosts(host_name) ON UPDATE CASCADE ON DELETE CASCADE,
            plan_id INTEGER REFERENCES plans(plan_id) ON DELETE CASCADE,
            devices INTEGER NOT NULL CHECK(devices > 0),
            price REAL NOT NULL CHECK(price > 0),
            is_active INTEGER NOT NULL DEFAULT 1,
            CHECK ((host_name IS NULL) <> (plan_id IS NULL))
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_device_packages_host ON device_packages(host_name)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_device_packages_plan ON device_packages(plan_id)")


def device_count(value, *, minimum: int = 0) -> int:
    try:
        count = int(str(value))
    except ValueError:
        raise ValueError("Укажите целое число устройств.") from None
    if not minimum <= count <= 2_147_483_647:
        raise ValueError(f"Недопустимое число устройств. Минимум: {minimum}.")
    return count


def set_host_settings(host_name: str, *, default_limit: int | None = None,
                      enabled: bool = False, max_total: int = 0) -> bool:
    if default_limit is not None:
        default_limit = device_count(default_limit) or None
    max_total = device_count(max_total, minimum=1 if enabled else 0)
    with sqlite3.connect(database.DB_FILE) as conn:
        return conn.execute(
            "UPDATE xui_hosts SET hwid_default_limit=?, device_topup_enabled=?, device_max_total=? "
            "WHERE TRIM(host_name)=?",
            (default_limit, int(enabled), max_total, database.normalize_host_name(host_name)),
        ).rowcount > 0


def _scope(host_name, plan_id):
    if (host_name is None) == (plan_id is None):
        raise ValueError("Выберите либо хост, либо тариф.")
    if plan_id is not None:
        return None, int(plan_id)
    return database.normalize_host_name(host_name), None


def _price(value) -> float:
    try:
        price = Decimal(str(value))
        if price.is_finite() and 0 < price < 1_000_000_000 and price == round(price, 2):
            return float(price)
    except InvalidOperation:
        pass
    raise ValueError("Укажите положительную цену в рублях с точностью до копеек.")


def create_package(*, devices: int, price: float, host_name: str | None = None,
                   plan_id: int | None = None) -> int:
    host_name, plan_id = _scope(host_name, plan_id)
    with sqlite3.connect(database.DB_FILE) as conn:
        # Не создавать осиротевшей строки, если владелец удалён после открытия формы.
        cursor = conn.execute(
            """INSERT INTO device_packages (host_name, plan_id, devices, price)
               SELECT ?, ?, ?, ?
               WHERE EXISTS (SELECT 1 FROM plans WHERE plan_id=?)
                  OR EXISTS (SELECT 1 FROM xui_hosts WHERE TRIM(host_name)=?)""",
            (host_name, plan_id, device_count(devices, minimum=1), _price(price), plan_id, host_name),
        )
        if not cursor.rowcount:
            raise ValueError("Хост или тариф не найден.")
        return cursor.lastrowid


def list_packages(*, host_name: str | None = None, plan_id: int | None = None) -> list[dict]:
    """Собственные пакеты для администрирования, в том числе отключённые."""
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM device_packages WHERE host_name IS ? AND plan_id IS ? ORDER BY devices, package_id",
            _scope(host_name, plan_id),
        )
        return [dict(row) for row in rows]


def update_package(package_id: int, *, devices: int, price: float, is_active: bool,
                   host_name: str | None = None, plan_id: int | None = None) -> bool:
    with sqlite3.connect(database.DB_FILE) as conn:
        return conn.execute(
            "UPDATE device_packages SET devices=?, price=?, is_active=? "
            "WHERE package_id=? AND host_name IS ? AND plan_id IS ?",
            (device_count(devices, minimum=1), _price(price), int(is_active),
             package_id, *_scope(host_name, plan_id)),
        ).rowcount > 0


def delete_package(package_id: int, *, host_name: str | None = None, plan_id: int | None = None) -> bool:
    with sqlite3.connect(database.DB_FILE) as conn:
        return conn.execute(
            "DELETE FROM device_packages WHERE package_id=? AND host_name IS ? AND plan_id IS ?",
            (package_id, *_scope(host_name, plan_id)),
        ).rowcount > 0


def offers(plan: dict) -> tuple[int, list[dict]]:
    """Актуальный потолок вместе с базой и активные пакеты, без учёта покупок ключа."""
    if not plan or not plan.get("plan_id"):
        return 0, []
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        # Читаем режим, потолок и цены одним запросом: устаревшая карточка тарифа
        # не должна открывать покупку после смены настроек или удаления тарифа.
        rows = conn.execute("""
            SELECT COALESCE(p.device_max_total, h.device_max_total) AS maximum,
                   d.package_id, d.devices, d.price
            FROM plans p JOIN xui_hosts h ON h.host_name = TRIM(p.host_name)
            LEFT JOIN device_packages d ON d.is_active = 1 AND (
                (p.device_package_mode = 'inherit' AND d.host_name = h.host_name) OR
                (p.device_package_mode = 'own' AND d.plan_id = p.plan_id)
            )
            WHERE p.plan_id = ? AND h.device_topup_enabled = 1
              AND p.device_package_mode != 'disabled'
              AND COALESCE(p.hwid_device_limit, h.hwid_default_limit) > 0
            ORDER BY d.devices, d.package_id
        """, (plan["plan_id"],)).fetchall()
    if not rows or not rows[0]["maximum"]:
        return 0, []
    return rows[0]["maximum"], [
        {"package_id": row["package_id"], "devices": row["devices"], "price": row["price"]}
        for row in rows if row["package_id"] is not None
    ]
