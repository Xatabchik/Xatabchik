"""Список ключей в боте: на 3.x UUID 2.x переписывается на числовой id и панель
больше не получает GET /api/users/{uuid} (400 NaN в её логе)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from conftest import insert_user

OLD_UUID = "00000000-0000-4000-8000-0000000000aa"
EMAIL = "100001-1@bot.local"
USERNAME = "100001-1"
V3_NAN = {
    "statusCode": 400,
    "message": "Validation failed",
    "errors": [{"expected": "number", "code": "invalid_type", "received": "NaN", "path": ["userId"]}],
}


class _Resp:
    def __init__(self, payload, status: int = 200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload


def _ms(**delta) -> int:
    return int((datetime.now(timezone.utc) + timedelta(**delta)).timestamp() * 1000)


def _host(database, name: str = "alpha") -> None:
    database.create_host(name, "https://panel.example", "", "", 0)
    database.update_host_remnawave_settings(name, remnawave_base_url="https://panel.example")


def _key(database, *, uuid: str = OLD_UUID, email: str = EMAIL, host: str = "alpha") -> int:
    insert_user(database.DB_FILE, telegram_id=100001, username="u100001")
    return database.add_new_key(100001, host, uuid, email, _ms(days=30), subscription_url="https://sub.example/old")


def _v3_transport(*, panel_email: str = EMAIL, user_id: int = 42):
    calls: list[str] = []

    async def transport(host_name, method, path, **kw):
        calls.append(path)
        if path == f"/api/users/{OLD_UUID}":
            return _Resp(V3_NAN, 400)
        if "/by-email/" in path:
            return _Resp({}, 404)
        if "/by-username/" in path:
            assert USERNAME in path
            return _Resp({"response": {"id": user_id, "username": USERNAME, "email": panel_email}}, 200)
        if path == f"/api/users/{user_id}":
            return _Resp({"response": {"id": user_id, "username": USERNAME, "email": panel_email}}, 200)
        raise AssertionError(path)

    return transport, calls


def _sync():
    from shop_bot.bot.user_router.key_info import sync_user_keys_with_remnawave

    return asyncio.run(sync_user_keys_with_remnawave(100001))


def test_keys_page_rewrites_legacy_uuid_and_stops_hitting_uuid_path(temp_db, monkeypatch):
    from shop_bot.modules import remnawave_api

    database = temp_db
    _host(database)
    key_id = _key(database)
    transport, calls = _v3_transport()
    monkeypatch.setattr(remnawave_api, "_request_for_host", transport)

    assert _sync() == 0
    row = database.get_key_by_id(key_id)
    assert row["remnawave_user_uuid"] == "42"
    assert row["missing_from_server_at"] is None
    assert calls.count(f"/api/users/{OLD_UUID}") == 1

    calls.clear()
    assert _sync() == 0
    assert calls == ["/api/users/42"]


def test_keys_page_does_not_relink_when_panel_email_differs(temp_db, monkeypatch):
    from shop_bot.modules import remnawave_api

    database = temp_db
    _host(database)
    key_id = _key(database)
    transport, _calls = _v3_transport(panel_email="someone-else@bot.local")
    monkeypatch.setattr(remnawave_api, "_request_for_host", transport)

    _sync()
    row = database.get_key_by_id(key_id)
    assert row is not None
    assert row["remnawave_user_uuid"] == OLD_UUID


def test_keys_page_second_visit_skips_uuid_path_even_without_rewrite(temp_db, monkeypatch):
    """Даже если переписать id не удалось, повторный заход не шлёт UUID на хост 3.x."""
    from shop_bot.modules import remnawave_api

    database = temp_db
    _host(database)
    _key(database)
    transport, calls = _v3_transport(panel_email="someone-else@bot.local")
    monkeypatch.setattr(remnawave_api, "_request_for_host", transport)

    _sync()
    assert calls.count(f"/api/users/{OLD_UUID}") == 1
    calls.clear()
    _sync()
    assert f"/api/users/{OLD_UUID}" not in calls
    assert any("/by-username/" in p for p in calls)
