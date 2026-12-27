import re

from fastapi.testclient import TestClient

from conftest import insert_user, issue_auth_token


def test_standalone_site_and_miniapp_keep_separate_entrypoints(temp_db):
    from shop_bot.webapp.handlers import app as mini_app
    from shop_bot.webapp.site import app

    temp_db.create_host("Host", "https://panel.example", "", "", 0)
    temp_db.create_plan("Host", "Базовый", 1, 150.5)
    site = TestClient(app, base_url="https://dodo.xatabvpn.cc")
    mini = TestClient(mini_app)

    landing = site.get("/")
    assert landing.status_code == 200
    assert "SuperNet95" in landing.text
    assert 'class="x-site-hero landing-section"' in landing.text
    assert "Базовый" in landing.text and "150,5</span>" in landing.text
    assert "mascot" not in landing.text.lower()
    assert "no-store" in landing.headers["cache-control"]
    assert site.get("/static/site/supernet95.png").content.startswith(b"\x89PNG")
    assert 'aria-label="Правовые документы"' in landing.text
    assert '<span title="Соглашение пока не опубликовано">Пользовательское соглашение</span>' in landing.text
    temp_db.update_setting("terms_url", "https://example.net/supernet95/terms")
    assert '<a href="https://example.net/supernet95/terms">Пользовательское соглашение</a>' in site.get("/").text

    browser_login = site.get("/login")
    assert browser_login.status_code == 200
    assert "site-login" in browser_login.text and 'const cabinetPath = "/cabinet"' in browser_login.text
    assert 'class="x-auth-visual-logo"' in browser_login.text
    assert 'id="x-email-signup"' in browser_login.text
    assert "telegram-web-app.js" not in browser_login.text
    mini_login = mini.get("/")
    assert mini_login.status_code == 200
    assert "site-login" not in mini_login.text
    assert "/static/site/" not in mini_login.text
    assert mini.get("/static/site/supernet95.png").status_code == 404


def test_site_cabinet_requires_session_and_reuses_authenticated_api(temp_db):
    from shop_bot.webapp.site import app

    temp_db.update_setting("webapp_enabled", "true")
    insert_user(temp_db.DB_FILE, telegram_id=21435, username="member")
    token = issue_auth_token(21435)
    site = TestClient(app, base_url="https://dodo.xatabvpn.cc")

    denied = site.get("/cabinet", params={"user_id": 21435}, follow_redirects=False)
    assert denied.status_code == 303 and denied.headers["location"] == "/login"
    assert site.get("/api/user-status").status_code == 401
    assert site.get("/api/site/notifications").status_code == 401
    assert site.get("/api/site/gifts").status_code == 401
    site.cookies.set("auth_token", token)
    cabinet = site.get("/cabinet")
    assert cabinet.status_code == 200
    assert 'class="x-brand-card"' in cabinet.text
    assert 'class="x-ref-dashboard"' in cabinet.text
    assert 'data-desktop-target="notifications"' in cabinet.text
    assert 'id="profile-page"' in cabinet.text
    assert "telegram-web-app.js" not in cabinet.text
    assert "/static/site/native-bridge.js" in cabinet.text
    assert "SuperNet95" in cabinet.text
    assert not re.search(r"\{\{\s*\w+\s*\}\}", cabinet.text)
    assert "mascot" not in cabinet.text.lower()
    assert site.get("/static/site/native-cabinet.css").status_code == 200
    assert site.get("/static/site/material-icons-round.otf").status_code == 200
    assert site.get("/api/user-status").status_code == 200
    assert site.get("/api/site/notifications").json() == {"notifications": []}
    assert site.get("/api/site/gifts").json()["gifts"] == []
    assert site.post("/api/site/close-sessions").status_code == 403
    response = site.post("/api/site/close-sessions", headers={"X-Site-Action": "close-sessions"})
    assert response.json() == {"ok": True}
    assert response.cookies.get("auth_token") != token
    assert temp_db.get_user_by_auth_token(token) is None


def test_site_payment_returns_only_to_configured_origin(monkeypatch):
    from shop_bot.webapp import site_settings

    fallback = "https://t.me/ExampleBot"
    monkeypatch.setattr(site_settings, "SITE_ORIGIN", "")
    assert site_settings.payment_return_url(fallback, "finance") == fallback
    monkeypatch.setattr(site_settings, "SITE_ORIGIN", "https://dodo.xatabvpn.cc")
    assert site_settings.payment_return_url(fallback, "finance") == "https://dodo.xatabvpn.cc/cabinet#finance"

