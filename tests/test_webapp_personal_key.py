"""Личная отметка ключа и выбор ключа для блока текущей подписки."""
from __future__ import annotations

import sqlite3

from conftest import insert_gift_key, insert_user, issue_auth_token
from shop_bot.data_manager import database
from shop_bot.webapp.web_router.render_keys import _get_key_card_html, _get_profile_keys_html


def _client():
    from fastapi.testclient import TestClient
    from shop_bot.webapp import handlers

    return TestClient(handlers.app)


def _insert_key(db_path, user_id: int, email: str, created_at: str) -> int:
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO vpn_keys (user_id, host_name, email, key_email, subscription_url, expire_at, created_at)
            VALUES (?, 'TestHost', ?, ?, 'https://example.test/sub', datetime('now', '+10 days'), ?)
            """,
            (user_id, email, email, created_at),
        )
        conn.commit()
        return int(cur.lastrowid)


def test_personal_mark_is_unique_and_rejects_gifts(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=82001, username="personal")
    first = _insert_key(temp_db.DB_FILE, 82001, "one@bot.local", "2026-01-01 00:00:00")
    second = _insert_key(temp_db.DB_FILE, 82001, "two@bot.local", "2026-02-01 00:00:00")
    _gift_id, gift_key = insert_gift_key(temp_db.DB_FILE, from_user_id=82001, gift_code="GIFTCODE1")
    token = issue_auth_token(82001)
    client = _client()

    denied = client.post("/api/key/personal", json={"key_id": first, "personal": True}).json()
    assert denied["ok"] is False

    marked = client.post(
        "/api/key/personal",
        json={"key_id": first, "personal": True, "token": token},
    ).json()
    assert marked["ok"] is True

    again = client.post(
        "/api/key/personal",
        json={"key_id": second, "personal": True, "token": token},
    ).json()
    assert again["ok"] is False

    gift = client.post(
        "/api/key/personal",
        json={"key_id": gift_key, "personal": True, "token": token},
    ).json()
    assert gift["ok"] is False

    status = client.get("/api/user-status", headers={"Authorization": f"Bearer {token}"}).json()
    personal = [key for key in status["keys"] if key.get("is_personal")]
    assert [key["key_id"] for key in personal] == [first]
    assert all(not key.get("is_gift") for key in status["keys"])
    assert gift_key not in [key["key_id"] for key in status["keys"]]

    cleared = client.post(
        "/api/key/personal",
        json={"key_id": first, "personal": False, "token": token},
    ).json()
    assert cleared["ok"] is True
    remarked = client.post(
        "/api/key/personal",
        json={"key_id": second, "personal": True, "token": token},
    ).json()
    assert remarked["ok"] is True

    assert database.delete_key_by_id(second) is True
    status = client.get("/api/user-status", headers={"Authorization": f"Bearer {token}"}).json()
    assert all(not key.get("is_personal") for key in status["keys"])
    after_delete = client.post(
        "/api/key/personal",
        json={"key_id": first, "personal": True, "token": token},
    ).json()
    assert after_delete["ok"] is True


def test_personal_buttons_hide_on_other_keys_and_gifts():
    plain = {
        "key_id": 1,
        "expiry_date": "2027-01-01 00:00:00",
        "created_at": "2026-01-01 00:00:00",
        "email": "one@bot.local",
        "is_personal": 0,
    }
    marked = dict(plain, key_id=2, email="two@bot.local", is_personal=1)
    gift = dict(plain, key_id=3, email="gift@bot.local", tag="user_gift")

    open_html = _get_profile_keys_html([plain, dict(marked, is_personal=0)])
    assert open_html.count("Отметить как личный") == 2
    assert "Убрать отметку как личный" not in open_html

    chosen_html = _get_profile_keys_html([plain, marked])
    assert "Отметить как личный" not in chosen_html
    assert chosen_html.count("Убрать отметку как личный") == 1
    assert "Личный" in chosen_html

    gift_html = _get_key_card_html(gift)
    assert "Отметить как личный" not in gift_html
    assert "Убрать отметку как личный" not in gift_html
