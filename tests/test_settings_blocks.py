"""Independent admin settings forms, including legacy unscoped submissions."""
import re
import sqlite3
from io import BytesIO
from unittest.mock import Mock

import bcrypt
import pyotp
import pytest


AJAX = {"Accept": "application/json"}


@pytest.fixture
def client(temp_db):
    from shop_bot.webhook_server import app

    bot = Mock()
    bot.get_status.return_value = {"is_running": False}
    bot.get_loop.return_value = None
    server = app.create_webhook_app(bot)
    server.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = server.test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
    return client


def test_block_ignores_foreign_inputs_and_only_resets_its_own_boxes(client, temp_db, monkeypatch):
    from shop_bot.webhook_server import app

    apply_runtime = Mock()
    monkeypatch.setattr(app, "_apply_franchise_runtime", apply_runtime)
    for key in ("panel_totp_enabled", "auto_start_support_bot", "auto_start_main_bot", "franchise_enabled"):
        temp_db.update_setting(key, "true")
    before = temp_db.get_all_settings()
    response = client.post("/settings", headers=AJAX, data={
        "settings_block": "bot", "telegram_bot_username": "NewBot",
        "auto_start_support_bot": "off", "panel_totp_enabled": "off", "panel_password": "ignored",
        "franchise_enabled": "off", "ticket_auto_close_days": "1.5",
        "webapp_logo_file": (BytesIO(b"wrong block"), "test.txt"),
    })
    assert response.status_code == 200
    assert response.json == {"ok": True, "message": "Настройки сохранены."}
    assert temp_db.get_all_settings() == {
        **before, "auto_start_main_bot": "false", "telegram_bot_username": "NewBot",
    }
    apply_runtime.assert_not_called()
    with client.session_transaction() as session:
        assert not session.get("_flashes")

    client.post("/settings", data={"settings_block": "franchise", "franchise_enabled": ["off", "true"]})
    apply_runtime.assert_called_once_with(True)


def test_legacy_partial_form_preserves_missing_checkboxes_and_totp(client, temp_db):
    for key in ("smtp_use_tls", "panel_totp_enabled", "trial_enabled", "webapp_enabled"):
        temp_db.update_setting(key, "true")
    before = temp_db.get_all_settings()
    response = client.post("/settings", data={"smtp_host": "mail.test", "next_hash": "#email"})
    assert response.location == "/settings?tab=email"
    assert temp_db.get_all_settings() == {**before, "smtp_host": "mail.test"}


def test_database_failure_rolls_back_the_entire_block(client, temp_db):
    before = temp_db.get_all_settings()
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("""
            CREATE TRIGGER fail_last_field BEFORE INSERT ON bot_settings
            WHEN NEW.key = 'auto_renew_hours_before'
            BEGIN SELECT RAISE(ABORT, 'test failure'); END
        """)
    response = client.post("/settings", headers=AJAX, data={
        "settings_block": "auto-renew",
        "auto_renew_globally_enabled": "off" if before.get("auto_renew_globally_enabled") == "true" else "on",
        "auto_renew_hours_before": "12",
    })
    assert response.status_code == 500 and not response.json["ok"]
    assert temp_db.get_all_settings() == before


def test_rendered_forms_match_save_scopes(client, temp_db):
    from shop_bot.webhook_server.app import SETTINGS_BLOCKS

    temp_db.update_setting("referral_mode", "legacy")
    temp_db.update_setting("platega_secret", "must-not-appear-in-html")
    html = client.get("/settings").text
    assert "must-not-appear-in-html" not in html
    assert "data-host-catalog" not in html
    assert "Каталог тарифов, устройства, LTE и сквады" not in html
    assert html.count("data-settings-group=") == 6
    assert 'id="settings-picker"' in html and 'id="settings-search"' in html
    forms = re.findall(r'<form [^>]*data-settings-form[^>]*>(.*?)</form>', html, re.S)
    settings_blocks = {name: keys for name, keys in SETTINGS_BLOCKS.items() if name != "buttons"}
    assert len(forms) == len(settings_blocks)
    assert 'id="instructions"' not in html and 'id="buttons"' not in html
    assert "howto_android_text" not in html and "howto_intro_text" not in html and "btn_trial_text" not in html
    for form in forms:
        block = re.search(r'name="settings_block" value="([^"]+)"', form)[1]
        fields = set(re.findall(r'name="([^"]+)"', form))
        assert {"csrf_token", "settings_block"} <= fields
        assert fields & set().union(*SETTINGS_BLOCKS.values()) == set(SETTINGS_BLOCKS[block])

    constructor = client.get("/button-constructor").text
    assert 'name="settings_block" value="buttons"' in constructor
    assert 'name="next_page" value="button-constructor"' in constructor
    assert "key_info_show_connect_device" in constructor and "btn_back_to_menu_text" in constructor
    assert "btn_trial_text" not in constructor and "btn_about_text" not in constructor and "btn_my_keys_text" not in constructor
    assert "key_info_show_howto" not in constructor and "btn_howto_text" not in constructor
    assert 'value="profile_menu"' not in constructor and 'value="support_menu"' not in constructor

    catalog = client.get("/settings?tab=hosts").text
    assert "data-host-catalog" in catalog and "data-settings-form" not in catalog


def test_button_labels_save_on_the_constructor_and_update_the_menu(client, temp_db):
    temp_db.initialize_db()
    response = client.post("/settings", data={
        "settings_block": "buttons",
        "next_page": "button-constructor",
        "btn_back_to_menu_text": "В меню",
        "key_info_show_connect_device": "true",
    })
    assert response.status_code == 302
    assert response.location.endswith("/button-constructor")
    assert temp_db.get_setting("btn_back_to_menu_text") == "В меню"
    about = temp_db.get_button_config("main_menu", "about")
    updated = client.put(f"/api/button-configs/{about['id']}", json={"text": "О сервисе"})
    assert updated.status_code == 200
    assert temp_db.get_button_config("main_menu", "about")["text"] == "О сервисе"
    assert temp_db.get_setting("btn_about_text") == "О сервисе"
    my_keys = temp_db.get_button_config("main_menu", "my_keys")
    client.put(f"/api/button-configs/{my_keys['id']}", json={"text": "Ключи ({len(user_keys)})"})
    assert temp_db.get_setting("btn_my_keys_text") == "Ключи"
    menu = client.get("/api/button-configs/admin_menu").json["data"]
    callbacks = {item["callback_data"] for item in menu}
    assert "admin_system_menu" in callbacks and "admin_settings_menu" in callbacks
    assert callbacks.isdisjoint({"admin_monitor", "admin_backup_db", "admin_plans", "admin_trial"})
    main = client.get("/api/button-configs/main_menu").json["data"]
    assert all(item.get("callback_data") != "howto_vless" for item in main)
    assert temp_db.get_setting("howto_android_text") is None


@pytest.mark.parametrize("block", ["", "missing", ["panel", "email"]])
def test_bad_block_never_falls_back_to_unscoped_write(client, temp_db, block):
    before = temp_db.get_all_settings()
    response = client.post("/settings", headers=AJAX, data={
        "settings_block": block, "panel_login": "ignored", "smtp_use_tls": "on",
    })
    assert response.status_code == 400
    assert not response.json["ok"] and response.json["message"]
    assert temp_db.get_all_settings() == before


def test_blank_secrets_are_preserved_and_panel_password_is_hashed(client, temp_db):
    secrets = {
        "panel": ["panel_password"],
        "bot": ["telegram_bot_token"],
        "support-bot": ["support_bot_token"],
        "email": ["smtp_password"],
        "platega": ["platega_secret"],
        "yoomoney": ["yoomoney_secret", "yoomoney_client_secret", "yoomoney_api_token"],
        "rollypay": ["rollypay_api_key", "rollypay_signing_secret"],
    }
    for block, keys in secrets.items():
        for key in keys:
            temp_db.update_setting(key, "kept")
        response = client.post("/settings", headers=AJAX, data={
            "settings_block": block, **dict.fromkeys(keys, "   "),
        })
        assert response.json["ok"]
        assert all(temp_db.get_setting(key) == "kept" for key in keys)
    response = client.post("/settings", data={
        "settings_block": "panel", "panel_password": "new", "next_hash": "#email",
    })
    assert response.location == "/settings?tab=panel"
    assert bcrypt.checkpw(b"new", temp_db.get_setting("panel_password").encode())


def test_validation_errors_do_not_partially_save_blocks(client, temp_db):
    temp_db.update_setting("auto_start_support_bot", "true")
    temp_db.update_setting("webapp_enabled", "true")
    before = temp_db.get_all_settings()
    for data, phrase in [
        ({"settings_block": "support-bot", "ticket_auto_close_days": "1.5", "support_bot_username": "new"},
         "целое число"),
        ({"settings_block": "webapp", "webapp_logo_file": (BytesIO(b"invalid"), "logo.txt")}, "формат"),
    ]:
        response = client.post("/settings", headers=AJAX, data=data)
        assert response.status_code == 400
        assert not response.json["ok"] and phrase in response.json["message"]
    assert temp_db.get_all_settings() == before


def test_phone_request_switch_saves_on_its_own_block(client, temp_db):
    temp_db.update_setting("phone_request_enabled", "true")
    temp_db.update_setting("site_origin", "https://shop.example")
    html = client.get("/settings").text
    subscriptions = html.split('id="subscriptions"', 1)[1].split('id="payments"', 1)[0]
    site = html.split('id="site"', 1)[1].split('id="partners"', 1)[0]
    assert 'id="phone"' in subscriptions and 'id="phone_request_enabled"' in subscriptions
    assert 'id="phone_request_enabled"' not in site
    assert "checked" in html.split('id="phone_request_enabled"', 1)[1][:180]

    response = client.post("/settings", headers=AJAX, data={
        "settings_block": "phone", "phone_request_enabled": "off", "site_origin": "https://ignored.example",
    })
    assert response.json == {"ok": True, "message": "Настройки сохранены."}
    assert temp_db.get_setting("phone_request_enabled") == "false"
    assert temp_db.phone_request_enabled() is False
    assert temp_db.get_setting("site_origin") == "https://shop.example"

    response = client.post("/settings", headers=AJAX, data={
        "settings_block": "phone", "phone_request_enabled": ["off", "true"],
    })
    assert response.json["ok"]
    assert temp_db.phone_request_enabled() is True


def test_logo_and_domain_settings_are_separate(client, temp_db, tmp_path, monkeypatch):
    from shop_bot.webhook_server import app

    monkeypatch.setattr(app, "__file__", str(tmp_path / "webhook_server" / "app.py"))
    response = client.post("/settings", headers=AJAX, data={
        "settings_block": "webapp", "webapp_logo_file": (BytesIO(b"image"), "test.png"),
        "webapp_title": "Shop", "webapp_enabled": "on",
    })
    assert response.json["ok"]
    assert (tmp_path / "webapp/uploads/webapp_logo.png").read_bytes() == b"image"
    response = client.post("/settings", data={
        "settings_block": "domains", "webapp_ssl_email": "test@example.org",
        "webapp_title": "ignored", "webapp_logo": "ignored", "next_hash": "#webapp",
    })
    assert response.location == "/settings?tab=domains"
    assert temp_db.get_setting("webapp_ssl_email") == "test@example.org"
    assert temp_db.get_setting("webapp_title") == "Shop"
    assert temp_db.get_setting("webapp_enabled") == "true"
    assert temp_db.get_setting("webapp_logo").startswith("/uploads/webapp_logo.png?v=")


def test_totp_setup_verification_after_reload_and_disable(client, temp_db):
    def submit(**fields):
        response = client.post("/settings", headers=AJAX, data={"settings_block": "totp", **fields})
        assert response.json["reload"] is True and response.json["message"]
        return response

    response = submit(panel_totp_enabled=["false", "true"], panel_totp_secret="ignored")
    assert response.json["ok"] and "QR" in response.json["message"]
    secret = temp_db.decrypt_managed_bot_token(temp_db.get_setting("panel_totp_secret"))
    assert secret and secret not in response.text and secret != "ignored"
    assert temp_db.get_setting("panel_totp_enabled") == "false"
    response = submit(panel_totp_confirm="invalid")
    assert response.status_code == 400 and not response.json["ok"]
    assert temp_db.get_setting("panel_totp_enabled") == "false"
    assert submit(panel_totp_enabled="false", panel_totp_confirm=pyotp.TOTP(secret).now()).json["ok"]
    assert temp_db.get_setting("panel_totp_enabled") == "true"
    assert submit().json["ok"]
    assert temp_db.get_setting("panel_totp_enabled") == "false"


def test_referrals_return_revision_for_next_edit_and_reject_stale_changes(client, temp_db):
    temp_db.update_setting("enable_referral_days_bonus", "true")
    revision = int(temp_db.get_setting("referral_revision") or 0)
    data = {"settings_block": "referrals", "referral_revision": revision}
    response = client.post("/settings", headers=AJAX, data=data)
    assert response.json["ok"] and response.json["revision"] == revision + 1
    assert temp_db.get_setting("enable_referral_days_bonus") == "false"
    data["enable_referral_days_bonus"] = ["off", "on"]
    stale = client.post("/settings", headers=AJAX, data=data)
    assert stale.status_code == 409 and not stale.json["ok"] and stale.json["message"]
    assert temp_db.get_setting("enable_referral_days_bonus") == "false"
    data["referral_revision"] = response.json["revision"]
    updated = client.post("/settings", headers=AJAX, data=data)
    assert updated.json["revision"] == revision + 2
    assert temp_db.get_setting("enable_referral_days_bonus") == "true"


def test_overlapping_admin_buttons_are_moved_apart(temp_db):
    import sqlite3
    from shop_bot.bot.keyboards import create_dynamic_admin_menu_keyboard

    temp_db.initialize_db()
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute(
            "UPDATE button_configs SET row_position = 4, column_position = 1 WHERE menu_type = 'admin_menu' AND callback_data = 'start_broadcast'"
        )
        conn.execute(
            "UPDATE button_configs SET row_position = 4, column_position = 0 WHERE menu_type = 'admin_menu' AND callback_data = 'admin_system_menu'"
        )
        conn.execute(
            "UPDATE button_configs SET row_position = 4, column_position = 1 WHERE menu_type = 'admin_menu' AND callback_data = 'admin_settings_menu'"
        )
        conn.commit()
    temp_db.ensure_admin_menu_groups()
    buttons = [cfg for cfg in temp_db.get_button_configs("admin_menu")]
    cells = [(cfg["row_position"], cfg["column_position"]) for cfg in buttons]
    assert len(cells) == len(set(cells))
    assert all(sum(1 for cfg in buttons if cfg["row_position"] == row) <= 2 for row, _ in cells)
    texts = [button.text for row in create_dynamic_admin_menu_keyboard().inline_keyboard for button in row]
    assert any("Настройки" in text for text in texts)
    assert any("Рассылка" in text for text in texts)
    assert any("Система" in text for text in texts)


def test_menu_without_keys_uses_the_constructor_buy_label(temp_db):
    from shop_bot.bot.keyboards import create_dynamic_main_menu_keyboard

    temp_db.initialize_db()
    buy = temp_db.get_button_config("main_menu", "buy_key")
    temp_db.update_button_config(buy["id"], text="🛒 Купить доступ")
    labels = [button.text for row in create_dynamic_main_menu_keyboard([], False, False).inline_keyboard for button in row]
    assert "🛒 Купить доступ" in labels
    assert labels.count("🛒 Купить доступ") == 1


def test_fetch_reports_auth_and_csrf_errors_as_json(client):
    data = {"settings_block": "panel", "panel_login": "ignored"}
    client.application.config["WTF_CSRF_ENABLED"] = True
    response = client.post("/settings", headers=AJAX, data=data)
    assert response.status_code == 400 and not response.json["ok"]
    client.application.config["WTF_CSRF_ENABLED"] = False
    with client.session_transaction() as session:
        session.clear()
    response = client.post("/settings", headers=AJAX, data=data)
    assert response.status_code == 401 and not response.json["ok"]
