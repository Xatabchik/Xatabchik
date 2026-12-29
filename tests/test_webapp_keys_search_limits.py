"""Поиск ключей: лимит длины, частота запросов и key_id в ответе."""
from __future__ import annotations

import sqlite3

from conftest import insert_user, issue_auth_token, temp_db  # noqa: F401

USER_ID = 97101
OTHER_ID = 97102


def _insert_key(db_path, user_id: int, email: str, name: str) -> int:
    with sqlite3.connect(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO vpn_keys (
                user_id, host_name, email, key_email, subscription_url,
                expire_at, created_at, updated_at, user_key_name
            ) VALUES (?, 'SearchHost', ?, ?, 'https://sub.example/ok',
                      datetime('now', '+30 days'), CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?)
            """,
            (user_id, email, email, name),
        )
        key_id = int(cur.lastrowid)
        conn.commit()
    return key_id


def _seed(database):
    insert_user(database.DB_FILE, telegram_id=USER_ID, username="searcher")
    insert_user(database.DB_FILE, telegram_id=OTHER_ID, username="other")
    database.update_setting("webapp_enabled", "true")
    token = issue_auth_token(USER_ID)
    key_id = _insert_key(database.DB_FILE, USER_ID, "alpha-search@bot.local", "AlphaKey")
    _insert_key(database.DB_FILE, OTHER_ID, "bravo-search@bot.local", "BravoKey")
    return token, key_id


def test_search_returns_own_key_id_and_rejects_long_query(temp_db, app_client, monkeypatch):
    from shop_bot.data_manager import database
    from shop_bot.modules import remnawave_api
    from shop_bot.webapp.web_router._core import KEYS_SEARCH_QUERY_MAX_LEN

    token, key_id = _seed(database)

    async def _no_details(_key):
        return None

    monkeypatch.setattr(remnawave_api, "get_key_details_from_host", _no_details)

    found = app_client.post("/api/keys/search", json={"token": token, "query": "alpha"})
    body = found.json()
    assert body.get("ok") is True
    assert body.get("total") == 1
    assert body["items"][0]["key_id"] == key_id
    assert body["items"][0]["is_gift"] is False
    assert "BravoKey" not in str(body)

    too_long = "a" * (KEYS_SEARCH_QUERY_MAX_LEN + 1)
    rejected = app_client.post("/api/keys/search", json={"token": token, "query": too_long})
    rejected_body = rejected.json()
    assert rejected.status_code == 200
    assert rejected_body.get("ok") is False
    assert rejected_body.get("error") == "Запрос поиска слишком длинный"
    assert "html" not in rejected_body
    assert "items" not in rejected_body


def test_search_rate_limit(temp_db, app_client, monkeypatch):
    from shop_bot.data_manager import database
    from shop_bot.modules import remnawave_api

    token, _key_id = _seed(database)

    async def _no_details(_key):
        return None

    monkeypatch.setattr(remnawave_api, "get_key_details_from_host", _no_details)

    statuses = []
    for _ in range(31):
        resp = app_client.post("/api/keys/search", json={"token": token, "query": "alpha"})
        statuses.append(resp.status_code)
    assert statuses[:30] == [200] * 30
    assert statuses[30] == 429
