from fastapi.testclient import TestClient

from conftest import insert_user, issue_auth_token


def test_standalone_site_and_miniapp_keep_separate_entrypoints(temp_db):
    from shop_bot.webapp.handlers import app as mini_app
    from shop_bot.webapp.site import app

    temp_db.create_host("Host", "https://panel.example", "", "", 0)
    temp_db.create_plan("Host", "Базовый", 1, 150.5)
    temp_db.update_setting("webapp_title", "Xatab VPN")
    temp_db.update_setting("webapp_logo", "/uploads/webapp_logo.png")
    site = TestClient(app, base_url="https://shop.example")
    mini = TestClient(mini_app)

    landing = site.get("/")
    assert landing.status_code == 200
    assert "Xatab VPN" in landing.text
    assert "SuperNet95" not in landing.text
    assert 'class="site-hero' in landing.text
    assert "Открыть кабинет" in landing.text
    assert "Базовый" in landing.text and "150,5" in landing.text
    assert "/static/css/site.css" in landing.text
    assert "/uploads/webapp_logo.png" in landing.text
    assert "no-store" in landing.headers["cache-control"]
    assert 'aria-label="Правовые документы"' in landing.text
    assert '<span title="Соглашение пока не опубликовано">Пользовательское соглашение</span>' in landing.text
    temp_db.update_setting("terms_url", "https://example.net/terms")
    assert 'href="https://example.net/terms"' in site.get("/").text

    browser_login = site.get("/login")
    assert browser_login.status_code == 200
    assert "site-login" in browser_login.text
    assert "На главную" in browser_login.text
    assert "/cabinet" in browser_login.text
    assert "Xatab VPN" in browser_login.text
    assert "Войти через Telegram" in browser_login.text
    assert "Войти по Email" in browser_login.text
    mini_login = mini.get("/")
    assert mini_login.status_code == 200
    assert "site-login" not in mini_login.text
    site_css = site.get("/static/css/site.css")
    assert site_css.status_code == 200
    assert "@media (min-width: 900px)" in site_css.text
    assert "website-cabinet #bottom-nav" in site_css.text
    assert "site-desk-heading" in site_css.text
    assert "#purchase-page .server-plans-container" in site_css.text
    assert "#renew-plans-grid-container .server-plans-container" in site_css.text
    assert "#site-home-links" in site_css.text
    assert "site-home-tile-subscriptions" in site_css.text
    assert "#profile-keys-list-container" in site_css.text
    assert "#site-gifts-list" not in site_css.text
    assert "#gifts-content:not(.hidden)" in site_css.text
    assert "repeat(2, minmax(0, 1fr))" in site_css.text
    assert "#keys-tabs:not(.hidden)" in site_css.text
    assert "#profile-keys-pagination:not(.hidden) > div" in site_css.text
    assert "width: 48px" in site_css.text
    assert "min-height: 48px" in site_css.text
    assert "--site-fluid:" in site_css.text
    assert "calc(14px + 2px * var(--site-fluid))" in site_css.text
    assert "#server-dropdown-trigger" in site_css.text
    assert ".dropdown-option" in site_css.text
    assert ".server-option" in site_css.text
    assert "#payment-methods-list button" in site_css.text
    assert "#server-dropdown:not(.pointer-events-none)" in site_css.text
    assert "#confirm-promo-input" in site_css.text
    assert "grid-template-columns: minmax(0, 1fr) auto" in site_css.text
    assert "repeat(4, minmax(0, 1fr))" in site_css.text
    assert "#purchase-page footer" in site_css.text
    assert "#finance-summary" in site_css.text
    assert "#finance-spent-card" in site_css.text
    assert "calc(9px + 2px * var(--site-fluid))" in site_css.text
    assert "#support-message-input" in site_css.text
    assert "#profile-keys-pagination button" in site_css.text
    assert "#support-header-title" in site_css.text
    assert 'id="nav-setup"' not in site_css.text
    assert mini.get("/static/css/site.css").status_code == 200


def test_site_cabinet_requires_session_and_reuses_authenticated_api(temp_db):
    from shop_bot.webapp.site import app

    temp_db.update_setting("webapp_enabled", "false")
    temp_db.update_setting("webapp_title", "Xatab VPN")
    insert_user(temp_db.DB_FILE, telegram_id=21435, username="member")
    token = issue_auth_token(21435)
    site = TestClient(app, base_url="https://shop.example")

    denied = site.get("/cabinet", params={"user_id": 21435}, follow_redirects=False)
    assert denied.status_code == 303 and denied.headers["location"] == "/login"
    assert site.get("/api/user-status").status_code == 401
    assert site.get("/api/site/notifications").status_code == 401
    assert site.get("/api/site/gifts").status_code == 401
    assert site.get("/api/site/settings").status_code == 401
    assert site.get("/api/site/contest").status_code == 401
    site.cookies.set("auth_token", token)
    cabinet = site.get("/cabinet")
    assert cabinet.status_code == 200
    assert 'id="profile-page"' in cabinet.text or 'id="home-page"' in cabinet.text
    assert "website-cabinet" in cabinet.text
    assert "На сайт" not in cabinet.text
    assert 'data-site-hash="gifts"' not in cabinet.text
    assert 'class="nav-tab site-desk-nav site-desk-link"' not in cabinet.text
    assert 'id="site-nav-logout"' in cabinet.text
    assert 'id="notifications-page"' in cabinet.text
    assert 'id="settings-page"' in cabinet.text
    assert 'id="contest-page"' in cabinet.text
    assert 'data-site-hash="contest"' in cabinet.text
    assert 'id="site-home-contest-ticket"' in cabinet.text
    assert 'id="gifts-page"' not in cabinet.text
    assert "Выберите тариф" in cabinet.text
    assert "Продлите активный ключ" in cabinet.text
    assert 'class="site-desk-brand"' in cabinet.text
    assert 'class="site-cabinet-top"' in cabinet.text
    assert "Профиль, баланс и ваш ключ." in cabinet.text
    assert "<span>Ваш ключ</span>" in cabinet.text
    assert "Текущая подписка" not in cabinet.text
    assert 'id="site-key-search-input"' in cabinet.text
    assert 'id="user-profile-card-container"' in cabinet.text
    assert 'id="home-balance"' in cabinet.text
    assert 'id="purchase-btn"' in cabinet.text
    assert 'id="renew-btn"' in cabinet.text
    assert 'id="finance-spent"' in cabinet.text
    assert 'id="finance-summary"' in cabinet.text
    assert ">Пополнить<" in cabinet.text
    status = site.get("/api/user-status").json()
    assert status["ok"] is True
    assert "total_spent" in status
    assert "Настройка на устройстве" not in cabinet.text
    assert 'id="nav-setup"' not in cabinet.text
    assert "Установка" not in cabinet.text
    assert 'class="site-desk-heading"' in cabinet.text
    assert "<h1>Ключи</h1>" in cabinet.text
    assert "Личные и подарочные" in cabinet.text
    assert "Подписки" not in cabinet.text
    assert "подарочные подписки" not in cabinet.text
    assert 'id="site-gift-buy"' not in cabinet.text
    assert 'id="site-notifications-read-all"' in cabinet.text
    assert 'id="site-settings-password"' in cabinet.text
    assert 'name="current_password"' in cabinet.text
    assert 'name="new_password"' in cabinet.text
    assert 'name="confirm_password"' in cabinet.text
    assert 'id="site-settings-promo"' in cabinet.text
    assert 'class="site-settings-contacts-grid"' in cabinet.text
    assert 'id="site-settings-logout-card"' in cabinet.text
    assert "Вы вернётесь на страницу входа." in cabinet.text
    assert 'data-site-hash="notifications"' in cabinet.text
    assert 'data-site-hash="settings"' in cabinet.text
    assert 'data-site-hash="subscriptions"' in cabinet.text
    assert 'href="/"' not in cabinet.text
    assert "{{ logo_hidden" not in cabinet.text
    assert "/static/js/site-cabinet.js" in cabinet.text
    assert 'id="site-home-overview"' in cabinet.text
    cabinet_js = site.get("/static/js/site-cabinet.js")
    assert cabinet_js.status_code == 200
    assert "site-contest-ticket" in cabinet_js.text
    assert "/static/img/contest-gift.png" in cabinet_js.text
    assert "Участвует" in cabinet_js.text
    assert "site-contest-tabs" in cabinet_js.text
    assert "site-contest-pager" in cabinet_js.text
    assert "Следующие билеты" in cabinet_js.text
    assert "contest-ui-hidden" in cabinet_js.text
    assert cabinet_js.text.index("hash === 'contest' && document.body.classList.contains('contest-ui-hidden')") < cabinet_js.text.index("if (SITE_HASHES.includes(hash))")
    assert "Как получить билеты" in cabinet_js.text
    assert "contestTabButton('conditions', 'Условия')" in cabinet_js.text
    assert "Не участвует" in cabinet_js.text
    assert "Выиграл" in cabinet_js.text
    assert "stub.textContent = stubText || 'Билет'" not in cabinet_js.text
    assert "renderHomeOverview" in cabinet_js.text
    assert "function pickHomeKey(" in cabinet_js.text
    assert "function homeKeyCard(" in cabinet_js.text
    assert "site-home-key-card" in cabinet_js.text
    assert "profile-keys-list-container .glass-card" in cabinet_js.text
    assert "key.is_personal" in cabinet_js.text
    assert "rows.length === 1" in cabinet_js.text
    assert "site-key-search-input" in cabinet_js.text
    assert "data.items" in cabinet_js.text
    assert "openFoundKey" in cabinet_js.text
    assert "_pendingKeysPageFocus" in cabinet_js.text
    assert 'class="site-home-overview-head"' in cabinet.text
    assert 'data-site-hash="subscriptions">Все</button>' in cabinet.text
    assert "bindDesktopBrand" in cabinet_js.text
    assert "Подписки" not in cabinet_js.text
    assert "keysLabel.textContent = 'Ключи'" in cabinet_js.text
    cabinet_css = site.get("/static/css/site.css")
    assert cabinet_css.status_code == 200
    assert "--site-shell-left" in cabinet_css.text
    assert "top: var(--site-chrome-h)" in cabinet_css.text
    assert "grid-template-columns: var(--site-nav-w) minmax(0, 1fr)" in cabinet_css.text
    assert "border-radius: 28px" in cabinet_css.text
    assert "body.website-cabinet #site-nav-logout:hover" in cabinet_css.text
    assert "placeDesktopLogout" in cabinet_js.text
    assert "loadGifts" not in cabinet_js.text
    assert 'id="gifts-page"' not in cabinet.text
    assert "--site-logout-h" in cabinet_css.text
    assert "max-height: calc(100dvh - var(--site-chrome-h) - 16px - var(--site-logout-h));" in cabinet_css.text
    assert "\n        height: calc(100dvh - var(--site-chrome-h) - 16px - var(--site-logout-h));" not in cabinet_css.text
    assert "height: auto;" in cabinet_css.text
    assert "padding: 92px 0 56px 20px;" in cabinet_css.text
    assert "body.website-cabinet #notifications-page::-webkit-scrollbar" in cabinet_css.text
    assert "body.website-cabinet #site-key-search-panel::-webkit-scrollbar" in cabinet_css.text
    assert "body.website-cabinet .site-key-search > .material-symbols-rounded" in cabinet_css.text
    assert "body.website-cabinet #site-key-search-input:focus" in cabinet_css.text
    assert "body.website-cabinet #site-home-notification-badge" in cabinet_css.text
    assert "body.website-cabinet #logout-btn" in cabinet_css.text
    assert "body.website-cabinet #action-modal-content::-webkit-scrollbar" in cabinet_css.text
    assert "left: calc(50% + 6px);" in cabinet_css.text
    assert "box-shadow: none;" in cabinet_css.text
    assert "scrollbar-width: none;" in cabinet_css.text
    assert "body.website-cabinet #referral-page > .absolute" in cabinet_css.text
    assert "body.website-cabinet #gifts-content .font-mono.truncate" in cabinet_css.text
    assert 'body.website-cabinet .key-content button[data-key-action]:not([data-key-action="copy-key"]):not([data-key-action="open-key"])' in cabinet_css.text
    assert "span:not(.material-symbols-rounded)" in cabinet_css.text
    assert "font-size: 10px !important;" in cabinet_css.text
    assert "@media (min-width: 900px) and (max-width: 979px)" in cabinet_css.text
    assert "@media (max-width: 359px)" in cabinet_css.text
    assert "#profile-keys-list-container .grid-cols-3" not in cabinet_css.text
    assert "#keys-search-results .grid-cols-3" not in cabinet_css.text
    assert "#gifts-content .grid-cols-3" not in cabinet_css.text
    assert "body.website-cabinet .link-action-btn" in cabinet_css.text
    assert "min-height: 36px !important;" in cabinet_css.text
    assert "site-gift-link-actions" not in cabinet_css.text
    assert "#gifts-page" not in cabinet_css.text
    assert "pay_balance" not in cabinet_js.text
    assert "/api/user/profile/change-password" in cabinet_js.text
    assert "Отметить прочитанными" not in cabinet_js.text
    assert "xatab-notifications-read-" in cabinet_js.text
    from shop_bot.webapp.handlers import app as mini_app

    temp_db.update_setting("webapp_enabled", "true")
    mini_cabinet = TestClient(mini_app)
    mini_cabinet.cookies.set("auth_token", token)
    mini_page = mini_cabinet.get("/")
    assert mini_page.status_code == 200
    assert 'id="home-page"' in mini_page.text
    assert 'id="notifications-page"' in mini_page.text
    assert "site-desk-heading" in mini_page.text
    assert 'id="settings-page"' in mini_page.text
    assert 'id="contest-page"' in mini_page.text
    assert "/static/js/site-cabinet.js" in mini_page.text
    assert "miniapp-cabinet" in mini_page.text
    assert "<span>Ваш ключ</span>" in mini_page.text
    assert "Текущая подписка" not in mini_page.text
    assert mini_cabinet.get("/api/site/notifications").status_code == 200
    assert mini_cabinet.get("/api/site/settings").status_code == 200
    assert mini_cabinet.get("/api/site/contest").status_code == 200
    assert "Xatab VPN" in cabinet.text
    assert "SuperNet95" not in cabinet.text
    assert "{{ panel_brand_title }}" not in cabinet.text
    assert "{{ webapp_logo }}" not in cabinet.text
    assert site.get("/api/user-status").status_code == 200
    assert site.get("/api/site/notifications").json() == {"notifications": []}
    assert site.get("/api/site/gifts").json()["gifts"] == []
    assert site.get("/api/site/settings").status_code == 200
    assert site.get("/api/site/settings").json() == {
        "expiry_notifications": True,
        "phone_request_enabled": True,
    }
    disabled = site.post("/api/site/settings", json={"expiry_notifications": False})
    assert disabled.json() == {"expiry_notifications": False}
    assert temp_db.is_subscription_expiry_notifications_enabled(21435) is False
    assert site.post("/api/site/close-sessions").status_code == 403
    response = site.post("/api/site/close-sessions", headers={"X-Site-Action": "close-sessions"})
    assert response.json() == {"ok": True}
    assert response.cookies.get("auth_token") != token
    assert temp_db.get_user_by_auth_token(token) is None


def test_site_payment_returns_only_to_configured_origin(temp_db, monkeypatch):
    from shop_bot.webapp import site_settings

    fallback = "https://t.me/ExampleBot"
    monkeypatch.delenv("SHOPBOT_SITE_ORIGIN", raising=False)
    temp_db.update_setting("site_origin", "https://shop.example")
    assert site_settings.payment_return_url(fallback, "finance") == fallback
    token = site_settings.enter_public_site()
    try:
        assert site_settings.payment_return_url(fallback, "finance") == "https://shop.example/cabinet#finance"
    finally:
        site_settings.leave_public_site(token)
    monkeypatch.setenv("SHOPBOT_SITE_ORIGIN", "https://dodo.example")
    token = site_settings.enter_public_site()
    try:
        assert site_settings.payment_return_url(fallback, "keys") == "https://dodo.example/cabinet#keys"
    finally:
        site_settings.leave_public_site(token)
