"""Независимый от хостов журнал расходов. В БД — UTC, в отчётах — сутки МСК."""
from __future__ import annotations

import re
import sqlite3
from calendar import monthrange
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction


MSK = timezone(timedelta(hours=3))
DAY = timedelta(days=1)
MICROSECOND = timedelta(microseconds=1)
TEXT_LIMITS = {"server_label": 160, "provider": 160, "location": 160,
               "linked_host_name": 255, "comment": 2000}
FIELDS = (*TEXT_LIMITS, "monthly_cost", "currency", "status")


@contextmanager
def _connection(write=False):
    from . import database

    with closing(sqlite3.connect(database.DB_FILE, timeout=15)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn


def now():
    return datetime.now(MSK)


def _stamp(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None).isoformat(" ", timespec="microseconds")


def _local(value):
    # В старой таблице CURRENT_TIMESTAMP и даты без смещения записаны в UTC.
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(MSK)


def _validate(fields):
    data = {}
    for field, limit in TEXT_LIMITS.items():
        text = (fields.get(field) or "").strip()
        if len(text) > limit or "\x00" in text:
            raise ValueError(f"Проверьте текстовые поля: не более {limit} символов в поле.")
        data[field] = text or None
    if not data["server_label"]:
        raise ValueError("Укажите название сервера.")
    data["currency"] = (fields.get("currency") or "").strip().upper()
    if not re.fullmatch("[A-Z]{3}", data["currency"]):
        raise ValueError("Укажите трёхбуквенный код валюты, например RUB или USD.")
    data["status"] = fields["status"]
    if data["status"] not in ("active", "inactive"):
        raise ValueError("Недопустимое состояние сервера.")
    price = str(fields["monthly_cost"]).strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", price):
        raise ValueError("Укажите цену от 0 до 999 999 999 999,99 с точностью до копеек.")
    data["monthly_cost"] = float(price)
    return data


def _cents(value):
    return int((Decimal(str(value)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _record(conn, entry_id, kind, at, data, actor=None, recorded_at=None):
    """Снимок после операции действует до следующего события, не включая его."""
    conn.execute("""
        INSERT INTO server_cost_events
            (entry_id, occurred_at, kind, server_label, linked_host_name, provider,
             location, monthly_cents, currency, status, comment, actor, recorded_at)
        VALUES (:entry_id, :at, :kind, :server_label, :linked_host_name, :provider,
                :location, :cents, :currency, :status, :comment, :actor, :recorded_at)
    """, dict(data, entry_id=entry_id, kind=kind, at=_stamp(at), cents=_cents(data["monthly_cost"]),
              actor=actor, recorded_at=_stamp(recorded_at or at)))


def migrate(conn):
    """Восстановить известные границы один раз. Не выдумывать затраты до первой известной даты."""
    cursor = conn.execute("""
        SELECT * FROM server_cost_entries e
        WHERE NOT EXISTS (SELECT 1 FROM server_cost_events WHERE entry_id = e.id)
    """)
    columns = [col[0] for col in cursor.description]
    clock = now()
    for row in cursor.fetchall():
        data = dict(zip(columns, row))

        def legacy_date(key):
            try:
                return min(_local(data[key]), clock)
            except (ValueError, OverflowError):
                return None

        start = legacy_date("started_at") or legacy_date("created_at") or clock
        end = legacy_date("ended_at")
        try:
            cents = _cents(data["monthly_cost"])
        except (InvalidOperation, ValueError, OverflowError):
            cents = 0
        data["monthly_cost"] = cents / 100 if 0 <= cents < 10**14 else 0
        data["currency"] = data["currency"].strip().upper() or "RUB"
        status = data["status"].strip().lower()
        if status != "archived":
            status = "active" if status == "active" and end is None else "inactive"
        if end is not None and start < end:
            _record(conn, data["id"], "migrated", start, dict(data, status="active"))
        data["status"] = status
        _record(conn, data["id"], "migrated", end or start, data)
        conn.execute("""
            UPDATE server_cost_entries SET status=:status, monthly_cost=:monthly_cost,
                currency=:currency, started_at=:start, ended_at=:end WHERE id=:id
        """, dict(data, start=_stamp(start), end=_stamp(end) if end else None))


def get_server_cost_entries(*, only_active=False, archived=False):
    with _connection() as conn:
        statuses = ("active",) if only_active else (("archived",) if archived else ("active", "inactive"))
        return [dict(r) for r in conn.execute("""
            SELECT * FROM server_cost_entries WHERE status IN (?, ?) ORDER BY id DESC
        """, (statuses[0], statuses[-1]))]


def create_server_cost_entry(server_label, *, monthly_cost=0, currency="RUB", status="active",
                             linked_host_name=None, provider=None, location=None, comment=None,
                             started_at=None, ended_at=None, actor=None):
    data = _validate(dict(server_label=server_label, monthly_cost=monthly_cost, currency=currency,
                          status=status, linked_host_name=linked_host_name, provider=provider,
                          location=location, comment=comment))
    with _connection(write=True) as conn:
        clock = now()
        start = _local(started_at) if started_at else clock
        end = _local(ended_at) if ended_at else None
        if start > clock or (end and not start <= end <= clock):
            raise ValueError("Проверьте даты работы сервера: они не могут быть в будущем.")
        entry_id = conn.execute("""
            INSERT INTO server_cost_entries
                (server_label, linked_host_name, provider, location, monthly_cost, currency,
                 status, started_at, ended_at, comment, created_at, updated_at)
            VALUES (:server_label, :linked_host_name, :provider, :location, :monthly_cost,
                    :currency, :status, :start, :end, :comment, :clock, :clock)
        """, dict(data, start=_stamp(start), end=_stamp(end) if end else None,
                  status="inactive" if end else status, clock=_stamp(clock))).lastrowid
        _record(conn, entry_id, "created", start, dict(data, status="active") if end else data,
                actor=actor, recorded_at=clock)
        if end:
            _record(conn, entry_id, "updated", end, dict(data, status="inactive"),
                    actor=actor, recorded_at=clock)
        return entry_id


def _change(entry_id, revision, fields, *, actor, archive=False):
    with _connection(write=True) as conn:
        row = conn.execute("SELECT * FROM server_cost_entries WHERE id = ?", (entry_id,)).fetchone()
        if not row or row["status"] == "archived":
            return False
        latest = conn.execute("""
            SELECT id, occurred_at FROM server_cost_events WHERE entry_id = ? ORDER BY id DESC LIMIT 1
        """, (entry_id,)).fetchone()
        if revision is not None and str(revision) != str(latest["id"]):
            raise ValueError("Сервер уже изменён. Обновите страницу и проверьте данные.")
        data = dict(row, status="archived") if archive else _validate(dict(row, **fields))
        if all(data[k] == row[k] for k in FIELDS):
            return True
        clock = max(now(), _local(latest["occurred_at"]))
        conn.execute("""
            UPDATE server_cost_entries SET server_label=:server_label, linked_host_name=:linked_host_name,
                provider=:provider, location=:location, monthly_cost=:monthly_cost, currency=:currency,
                status=:status, comment=:comment, updated_at=:clock,
                ended_at=CASE WHEN :status='active' THEN NULL WHEN status='active' THEN :clock ELSE ended_at END
            WHERE id=:id
        """, dict(data, id=entry_id, clock=_stamp(clock)))
        _record(conn, entry_id, "archived" if archive else "updated", clock, data, actor=actor)
        return True


def update_server_cost_entry(entry_id, *, revision=None, actor=None, **fields):
    if not fields or fields.keys() - set(FIELDS):
        raise ValueError("Изменять прошлые периоды нельзя.")
    return _change(entry_id, revision, fields, actor=actor)


def delete_server_cost_entry(entry_id, *, revision=None, actor=None):
    """Переместить в историю с остановкой начислений."""
    return _change(entry_id, revision, {}, archive=True, actor=actor)


def _events(conn, entry_id=None):
    query = "SELECT * FROM server_cost_events"
    args = ()
    if entry_id is not None:
        query += " WHERE entry_id = ?"
        args = (entry_id,)
    grouped = defaultdict(list)
    for row in conn.execute(query + " ORDER BY entry_id, id", args):
        event = dict(row)
        event["at"] = _local(row["occurred_at"])
        event["logged_at"] = _local(row["recorded_at"] or row["occurred_at"])
        event["monthly_cost"] = Decimal(row["monthly_cents"]) / 100
        history = grouped[row["entry_id"]]
        old = history[-1] if history else None
        event["changes"] = {k: old[k] for k in FIELDS if old and old[k] != event[k]}
        history.append(event)
    return grouped


EVENT_FILTERS = {
    "": "Все события", "created": "Добавленные", "updated": "Изменённые",
    "price": "Изменение цены или валюты", "status": "Изменение активности",
    "archived": "Удалённые", "migrated": "Перенос из старого учёта",
}


def event_feed(entries, *, server_id=None, kind="", start=None, end=None):
    """Фильтруем по времени действия администратора, не по дате начала начислений."""
    events = []
    for entry in entries:
        if server_id is not None and entry["id"] != server_id:
            continue
        for event in entry["events"]:
            day = event["logged_at"].date()
            if (start and day < start) or (end and day > end):
                continue
            types = {event["kind"]}
            if event["kind"] == "updated":
                if event["changes"].keys() & {"monthly_cost", "currency"}:
                    types.add("price")
                if "status" in event["changes"]:
                    types.add("status")
            if not kind or kind in types:
                events.append(event)
    return sorted(events, key=lambda event: (event["logged_at"], event["id"]), reverse=True)


def _active_intervals(events, start, stop):
    for i, event in enumerate(events):
        if event["status"] != "active":
            continue
        left = max(start, event["at"])
        right = min(stop, events[i + 1]["at"]) if i + 1 < len(events) else stop
        if left < right:
            yield event, left, right


def _daily_weights(event, left, right):
    """Не округляем отдельные интервалы: при очистке останется точный числитель за день."""
    while left < right:
        boundary = min(right, datetime.combine(left.date() + DAY, time.min, MSK))
        yield left.date(), event["monthly_cents"] * ((boundary - left) // MICROSECOND)
        left = boundary


def purge_server_cost_entry(entry_id, *, confirmed=False):
    """В одной транзакции заменить архивную запись обезличенными дневными суммами."""
    if confirmed is not True:
        raise ValueError("Подтвердите окончательное удаление сервера из истории.")
    with _connection(write=True) as conn:
        events = _events(conn, entry_id)[entry_id]
        if not events or events[-1]["status"] != "archived":
            return False
        weights = defaultdict(int)
        for event, left, right in _active_intervals(events, events[0]["at"], events[-1]["at"]):
            for day, weight in _daily_weights(event, left, right):
                weights[day.isoformat(), event["currency"]] += weight
        for (day, currency), weight in weights.items():
            if not weight:
                continue
            row = conn.execute("""
                SELECT cents_microseconds FROM server_cost_anonymous_daily WHERE day=? AND currency=?
            """, (day, currency)).fetchone()
            total = weight + (int(row[0]) if row else 0)
            conn.execute("INSERT OR REPLACE INTO server_cost_anonymous_daily VALUES (?, ?, ?)",
                         (day, currency, str(total)))
        # foreign_keys=ON: вместе с карточкой удаляются все снимки, включая старые имена.
        conn.execute("DELETE FROM server_cost_entries WHERE id = ?", (entry_id,))
        return True


def _amount(day, weight):
    """Точная доля тарифа в минимальных единицах валюты."""
    return Fraction(weight, monthrange(day.year, day.month)[1] * (DAY // MICROSECOND))


def _money(cents):
    # Все расходы неотрицательны. Полкопейки округляем вверх только при выводе итога.
    return Decimal(int(cents + Fraction(1, 2))) / 100


def _totals(values):
    return {currency: _money(amount) for currency, amount in sorted(values.items())}


def get_economics_summary(start: date | None = None, end: date | None = None, *, include_income=True):
    """Даты включительно, по Москве. Текущие ставки и затраты за период не смешиваются."""
    with _connection() as conn:
        entries = [dict(row) for row in conn.execute("SELECT * FROM server_cost_entries ORDER BY id DESC")]
        clock = now()
        start = start or clock.date().replace(day=1)
        end = end or clock.date()
        if start > end or end > clock.date():
            raise ValueError("Начало периода должно быть не позже конца, а конец — не позже сегодня.")
        left = datetime.combine(start, time.min, MSK)
        stop = min(datetime.combine(end + DAY, time.min, MSK), clock)
        income = None
        if include_income:
            from .db._core import _INCOME_SQL

            raw = conn.execute(f"""
                SELECT COALESCE(SUM(amount_rub), 0) FROM transactions
                WHERE {_INCOME_SQL} AND julianday(created_date) >= julianday(?)
                  AND julianday(created_date) < julianday(?)
            """, (_stamp(left), _stamp(stop))).fetchone()[0]
            income = Decimal(str(raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        events = _events(conn)
        anonymous = conn.execute("""
            SELECT * FROM server_cost_anonymous_daily WHERE day BETWEEN ? AND ?
        """, (start.isoformat(), end.isoformat())).fetchall()

    monthly, spent, purged = defaultdict(int), defaultdict(int), defaultdict(int)
    providers, locations, daily = (defaultdict(lambda: defaultdict(int)) for _ in range(3))
    current, archived = [], []
    for entry in entries:
        history = events[entry["id"]]
        entry["events"] = history
        entry["revision"] = history[-1]["id"]
        entry["intervals"] = []
        costs = defaultdict(int)
        if entry["status"] == "active":
            monthly[entry["currency"]] += history[-1]["monthly_cents"]
        for event, a, b in _active_intervals(history, left, stop):
            currency = event["currency"]
            amount = 0
            for day, weight in _daily_weights(event, a, b):
                part = _amount(day, weight)
                daily[day][currency] += part
                amount += part
            costs[currency] += amount
            spent[currency] += amount
            providers[event["provider"] or "Не указан"][currency] += amount
            locations[event["location"] or "Не указана"][currency] += amount
            entry["intervals"].append(dict(start=a, end=b, rate=event["monthly_cost"],
                                           currency=currency, amount=_money(amount)))
        entry["costs"] = _totals(costs)
        (archived if entry["status"] == "archived" else current).append(entry)

    for row in anonymous:
        day, currency = date.fromisoformat(row["day"]), row["currency"]
        amount = _amount(day, int(row["cents_microseconds"]))
        daily[day][currency] += amount
        spent[currency] += amount
        purged[currency] += amount

    totals = _totals(spent)
    return dict(
        start=start, end=end, now=clock, entries=current, archived=archived,
        active_count=sum(e["status"] == "active" for e in current),
        total_monthly_cost_by_currency=_totals(monthly), by_currency=totals,
        income_rub=income,
        difference_rub=income - totals["RUB"] if income is not None and totals.get("RUB") else None,
        anonymous=_totals(purged),
        by_provider={k: _totals(v) for k, v in sorted(providers.items())},
        by_location={k: _totals(v) for k, v in sorted(locations.items())},
        daily={day: _totals(v) for day, v in sorted(daily.items(), reverse=True)},
    )
