"""Стабильная нумерация ключей для пользовательских интерфейсов."""

import re

_NUMBERED_KEY = re.compile(r"([1-9][0-9]{0,18})-([1-9][0-9]{0,11})(?:@[^@\s]+)?")


def parse_numbered_key(name: str | None) -> tuple[int, int] | None:
    """Извлечь (user_id, номер) из имени панели или адреса вида user_id-N@домен."""
    match = _NUMBERED_KEY.fullmatch(str(name or "").strip())
    if not match:
        return None
    uid, number = map(int, match.groups())
    return (uid, number) if uid <= 2**63 - 1 else None


def display_key_number(key: dict) -> int:
    """У подарка после передачи адрес панели может остаться от прежнего владельца."""
    try:
        number = int(key.get("key_number") or 0)
        if number > 0:
            return number
    except (TypeError, ValueError):
        pass

    for field in ("email", "key_email"):
        parsed = parse_numbered_key(key.get(field))
        if parsed:
            return parsed[1]

    return int(key.get("key_id") or 0)
