"""Ссылки между магазином и ботом поддержки из текущих настроек."""
import re
from urllib.parse import parse_qs, urlsplit


def telegram_link(value: str | None, *, start: str = "") -> str | None:
    name = (value or "").strip()
    if name.startswith("tg://resolve?"):
        name = parse_qs(urlsplit(name).query).get("domain", [""])[0]
    else:
        name = re.sub(r"^(?:https?://)?(?:t\.me|telegram\.me)/", "", name)
        name = name.split("?", 1)[0].rstrip("/").lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", name):
        return None
    return f"https://t.me/{name}" + (f"?start={start}" if start else "")
