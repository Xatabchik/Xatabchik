"""Сессия в HttpOnly cookie, привязка Telegram-входа и ограничение попыток кода."""
from __future__ import annotations

import re
import sqlite3

from fastapi.testclient import TestClient

from conftest import insert_user, issue_auth_token, make_telegram_init_data, temp_db  # noqa: F401


def _cookies(resp) -> dict[str, str]:
    return {c.split("=", 1)[0]: c for c in resp.headers.get_list("set-cookie")}


def test_session_cookie_is_httponly_and_secure_over_https(temp_db, app_client):
    insert_user(temp_db.DB_FILE, 71001)
    resp = app_client.post(
        "/api/auth/token",
        json={"init_data": make_telegram_init_data(71001)},
        headers={"X-Forwarded-Proto": "https"},
    )
    cookies = _cookies(resp)
    assert "HttpOnly" in cookies["auth_token"]
    assert "Secure" in cookies["auth_token"]
    assert "Max-Age=2592000" in cookies["auth_token"]
    assert cookies["auth_present"].startswith("auth_present=1;")
    assert "HttpOnly" not in cookies["auth_present"]


def test_site_cabinet_refreshes_session_cookie(temp_db):
    from shop_bot.webapp.site import app

    insert_user(temp_db.DB_FILE, 71002)
    token = issue_auth_token(71002)
    site = TestClient(app, base_url="https://shop.example")
    site.cookies.set("auth_token", token)
    cookies = _cookies(site.get("/cabinet"))
    assert "HttpOnly" in cookies["auth_token"]
    assert "auth_present" in cookies


def test_logout_revokes_server_token(temp_db, app_client):
    insert_user(temp_db.DB_FILE, 71003)
    token = issue_auth_token(71003)
    app_client.cookies.set("auth_token", token)
    assert app_client.post("/api/auth/logout").json() == {"ok": True}
    assert temp_db.get_user_by_auth_token(token) is None


def test_telegram_login_requires_requesting_browser(temp_db, app_client):
    insert_user(temp_db.DB_FILE, 71004)
    login_token = app_client.get("/api/auth/request-token").json()["token"]
    assert temp_db.confirm_webapp_auth_request(login_token, 71004)

    other = TestClient(app_client.app)
    assert other.get(f"/api/auth/check-token/{login_token}").json()["authorized"] is False

    resp = app_client.get(f"/api/auth/check-token/{login_token}")
    assert resp.json()["authorized"] is True
    assert "HttpOnly" in _cookies(resp)["auth_token"]


def test_email_code_locks_after_five_failures(temp_db):
    insert_user(temp_db.DB_FILE, 71005, auth_email="lock@example.com")
    assert temp_db.set_email_verification_code(71005, "123456")
    for _ in range(5):
        assert temp_db.check_email_verification_code(71005, "000000") is False
    assert temp_db.check_email_verification_code(71005, "123456") is False


def test_reset_code_is_shared_through_database(temp_db, app_client, monkeypatch):
    from shop_bot.webapp import handlers

    email = "shared@example.com"
    insert_user(temp_db.DB_FILE, 71006, auth_email=email, email_verified=1)
    sent = []

    async def _fake_send(user_id, text, reply_markup=None, photo=None):
        sent.append(text)
        return True

    monkeypatch.setattr(handlers, "_send_telegram_message", _fake_send)
    app_client.post("/api/auth/email/reset/request", json={"email": email})
    code = re.search(r"<code>(\d{6})</code>", sent[0]).group(1)

    handlers.PASSWORD_RESET_TOKENS.clear()
    assert app_client.post("/api/auth/email/reset/check", json={"email": email, "code": code}).json()["ok"] is True

    temp_db.delete_password_reset(email)
    assert app_client.post("/api/auth/email/reset/check", json={"email": email, "code": code}).json()["ok"] is False


def test_auth_schema_is_added_without_bot_migration(temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("DROP TABLE webapp_password_resets")
        conn.execute("DROP TABLE webapp_sync_codes")
        conn.execute("ALTER TABLE webapp_auth_requests DROP COLUMN binder_hash")
        conn.execute("ALTER TABLE users DROP COLUMN email_code_attempts")
    insert_user(temp_db.DB_FILE, 71007, auth_email="schema@example.com")
    assert temp_db.create_webapp_auth_request("req", "hash")
    assert temp_db.get_webapp_auth_binder_hash("req") == "hash"
    assert temp_db.set_email_verification_code(71007, "123456")
    temp_db.save_password_reset("schema@example.com", "h", 1.0)
    assert temp_db.load_password_reset("schema@example.com")["code_hash"] == "h"


def test_otp_pepper_is_stable_without_settings(tmp_path, monkeypatch):
    from shop_bot.data_manager import database

    monkeypatch.delenv("SHOPBOT_SECRET_KEY", raising=False)
    monkeypatch.setattr(database, "DB_FILE", tmp_path / "empty.db")
    assert database.otp_pepper() == database.otp_pepper()


def test_device_tiers_requires_session(temp_db, app_client):
    assert app_client.post("/api/device-tiers", json={"host_name": "x"}).status_code == 401
    insert_user(temp_db.DB_FILE, 71008)
    app_client.cookies.set("auth_token", issue_auth_token(71008))
    assert app_client.post("/api/device-tiers", json={"host_name": "x"}).json()["ok"] is True
