"""QR рядом с кнопкой копирования ссылки в кабинете."""
from __future__ import annotations

from pathlib import Path

from conftest import insert_user, issue_auth_token
from webapp_frontend_src import mini_app_js, mini_app_keys_page_js

PNG_PREFIX = "data:image/png;base64,"
ROOT = Path(__file__).resolve().parents[1]


def _client():
    from fastapi.testclient import TestClient
    from shop_bot.webapp import handlers

    return TestClient(handlers.app)


def test_link_rows_offer_a_qr_button_next_to_copy():
    keys = (ROOT / "src/shop_bot/webapp/web_router/render_keys.py").read_text(encoding="utf-8")
    gifts = (ROOT / "src/shop_bot/webapp/web_router/gifts.py").read_text(encoding="utf-8")
    js = mini_app_js()
    keys_js = mini_app_keys_page_js()
    site_js = (ROOT / "src/shop_bot/webapp/static/js/site-cabinet.js").read_text(encoding="utf-8")

    assert keys.count('data-qr-action="link"') == 2
    assert 'data-qr-action="link"' in gifts
    assert 'data-qr-action="link"' in keys_js
    assert js.count('data-qr-action="link"') == 3
    assert "closest('[data-qr-action=\"link\"]')" in js
    assert "/api/link/qr" in js
    assert "function toggleLinkQr(" in js
    assert "loadGifts" not in site_js
    assert 'id="gifts-page"' not in site_js
    # Копирование по-прежнему читает текст ссылки у предыдущего соседа.
    assert 'data-copy-action="clipboard"' in gifts
    assert gifts.index('data-copy-action="clipboard"') < gifts.index('data-qr-action="link"')
    assert gifts.count("link-action-btn") == 3
    assert keys.count("link-action-btn") == 4
    assert keys_js.count("link-action-btn") == 3
    assert js.count("link-action-btn") == 6


def test_link_qr_requires_login_and_http_url(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=81001, username="qruser")
    token = issue_auth_token(81001)
    client = _client()

    denied = client.post("/api/link/qr", json={"url": "https://example.test/gift/abc"}).json()
    assert denied["ok"] is False

    bad = client.post(
        "/api/link/qr",
        json={"url": "javascript:alert(1)", "token": token},
    ).json()
    assert bad["ok"] is False

    relative = client.post("/api/link/qr", json={"url": "/gift/abc", "token": token}).json()
    assert relative["ok"] is False

    ok = client.post(
        "/api/link/qr",
        json={"url": "https://example.test/gift/abc", "token": token},
    ).json()
    assert ok["ok"] is True
    assert ok["image"].startswith(PNG_PREFIX)
    assert len(ok["image"]) > len(PNG_PREFIX) + 100

    payment = client.post(
        "/api/payment/qr",
        json={"payment_id": "missing", "kind": "key", "token": token, "url": "https://evil.example"},
    ).json()
    assert payment["ok"] is False
