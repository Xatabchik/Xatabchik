"""Жалобы на подключение за 30 календарных дней. Отдельного архива нет."""
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone

from shop_bot.data_manager import database
from shop_bot.data_manager.db.support_catalog import LEGACY_REGIONS, OPERATORS, PROGRAMS, REGIONS


MSK = timezone(timedelta(hours=3))
WINDOW = 30


def _fold(value):
    return value.casefold().replace("ё", "е")


# Код контура — прежняя подпись на схеме. На самой карте показываем
# название из активного справочника, в том числе при добавлении под синонимом.
_OPTIONAL = {_fold(name): name for name in LEGACY_REGIONS}
_OPTIONAL.update({
    "донецкая область": "Донецкая Народная Республика", "днр": "Донецкая Народная Республика",
    "луганская область": "Луганская Народная Республика", "лнр": "Луганская Народная Республика",
    "крым": "Республика Крым", "автономная республика крым": "Республика Крым", "ар крым": "Республика Крым",
})


def optional_regions(conn=None):
    if conn is None:
        with closing(sqlite3.connect(database.DB_FILE)) as db:
            return optional_regions(db)
    result = {}
    for (name,) in conn.execute("""
        SELECT name FROM support_catalog WHERE kind='region' AND enabled=1 ORDER BY position, id
    """):
        label = " ".join(name.split())
        contour = _OPTIONAL.get(_fold(label))
        if contour:
            result.setdefault(contour, label)
    return result


def report(start=None, end=None, *, days=7, now=None):
    """Возвращаем только агрегаты. Диапазон включительный, часы и дни — московские."""
    now = (now or datetime.now(MSK)).astimezone(MSK)
    today = now.date()
    earliest = today - timedelta(days=WINDOW - 1)
    if start is not None or end is not None:
        if not start or not end:
            raise ValueError("Нужны обе даты")
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    else:
        if days not in (1, 7, WINDOW):
            raise ValueError("Неизвестный период")
        first, last = today - timedelta(days=days - 1), today
    if not earliest <= first <= last <= today:
        raise ValueError("Период вне окна статистики")

    begin = datetime.combine(first, time.min, MSK)
    until = datetime.combine(last + timedelta(days=1), time.min, MSK)
    hourly = first == last
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    length = (now.hour + 1 if last == today else 24) if hourly else (last - first).days + 1
    labels = [(begin + i * step).strftime("%H:00" if hourly else "%d.%m") for i in range(length)]
    names = {kind: {_fold(name): name for name in choices}
             for kind, choices in zip(("region", "operator", "program"), (REGIONS, OPERATORS, PROGRAMS))}

    def canonical(kind, raw):
        text = " ".join((raw or "").split()) or "Не указано"
        return names[kind].setdefault(_fold(text), text)

    counts, opened = Counter(), Counter()
    with closing(sqlite3.connect(database.DB_FILE)) as conn:
        conn.execute("BEGIN")
        optional = optional_regions(conn)
        # Не теряем жалобы из истории, но не возвращаем выключенные регионы
        # на карту или в её список через введённое пользователем название.
        for alias, contour in _OPTIONAL.items():
            names["region"][alias] = optional.get(contour, "Другие регионы")
        # При переводе диагностики в возврат исходные поля и дата сохраняются.
        # Закрытие или новые сообщения не создают дополнительных жалоб.
        rows = conn.execute("""
            SELECT strftime('%Y-%m-%d %H', created_at, '+3 hours'), region, operator, program,
                   count(*), sum(status = 'open')
              FROM support_tickets
             WHERE (category = 'connection' OR
                   (category = 'refund' AND region IS NOT NULL AND operator IS NOT NULL AND program IS NOT NULL))
               AND datetime(created_at) >= datetime(?) AND datetime(created_at) < datetime(?)
               AND datetime(created_at) <= datetime(?)
             GROUP BY 1, region, operator, program
        """, (begin.isoformat(), until.isoformat(), now.isoformat()))
        for stamp, region, operator, program, total, active in rows:
            index = int(stamp[11:]) if hourly else (date.fromisoformat(stamp[:10]) - first).days
            key = (index, canonical("region", region), canonical("operator", operator), canonical("program", program))
            counts[key] += total
            opened[key] += active
    return {
        "start": first.isoformat(), "end": last.isoformat(), "earliest": earliest.isoformat(),
        "today": today.isoformat(), "updated": now.strftime("%H:%M МСК"), "labels": labels,
        "rows": [dict(bucket=i, region=r, operator=o, program=p, count=n, open=opened[i, r, o, p])
                 for (i, r, o, p), n in counts.items()],
    }
