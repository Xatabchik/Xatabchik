"""Gift cards, purchase messages and admin issuance must share working activation URLs."""
import asyncio
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import insert_user


@pytest.fixture(autouse=True)
def gift_settings(temp_db, monkeypatch):
    from shop_bot.bot.user_router import share_links

    monkeypatch.delenv("SHOPBOT_SITE_ORIGIN", raising=False)
    monkeypatch.setattr(share_links, "TELEGRAM_BOT_USERNAME", None)
    temp_db.update_setting("domain", "https://panel.example")
    temp_db.update_setting("webapp_enabled", "true")
    temp_db.update_setting("webapp_domain", " app.example/ ")


def test_gift_links_are_absolute_in_bot_and_webapp(temp_db, monkeypatch):
    from shop_bot.bot.user_router.share_links import _build_gift_links
    from shop_bot.webapp import site_settings
    from shop_bot.webapp.web_router.gifts import _gift_activation_links

    tg = "https://t.me/TestVpnBot?start=gift_abc-123"
    expected = ("https://app.example/gift/abc-123", tg)
    assert _build_gift_links("abc-123") == expected
    assert _gift_activation_links("abc-123") == expected
    temp_db.update_setting("site_origin", "site.example/")
    temp_db.update_setting("webapp_domain", "http://app.example:8080/")
    assert _build_gift_links("abc-123")[0] == "http://app.example:8080/gift/abc-123"
    token = site_settings.enter_public_site()
    try:
        assert _gift_activation_links("abc-123")[0] == "https://site.example/gift/abc-123"
        monkeypatch.setenv("SHOPBOT_SITE_ORIGIN", "https://other.example/")
        assert _gift_activation_links("abc-123", absolute=True)[0] == "https://other.example/gift/abc-123"
    finally:
        site_settings.leave_public_site(token)


def test_gift_site_then_telegram_fallback_without_panel_links(temp_db):
    from shop_bot.bot.user_router.share_links import _gift_share_link

    temp_db.update_setting("webapp_enabled", "false")
    temp_db.update_setting("site_origin", "site.example")
    assert _gift_share_link("abc") == "https://site.example/gift/abc"
    temp_db.update_setting("site_origin", "")
    temp_db.update_setting("telegram_bot_username", " @TestVpnBot ")
    assert _gift_share_link("abc") == "https://t.me/TestVpnBot?start=gift_abc"
    temp_db.update_setting("telegram_bot_username", "")
    assert _gift_share_link("abc") is None


@pytest.fixture
def gift_plan(temp_db, monkeypatch):
    from shop_bot.modules import remnawave_api

    async def create(host_name, email, **kwargs):
        return {
            "client_uuid": "gift-uuid", "email": email, "host_name": host_name,
            "connection_string": "https://vpn.example/sub", "expiry_timestamp_ms": 1893456000000,
        }

    monkeypatch.setattr(remnawave_api, "create_or_update_key_on_host", create)
    temp_db.create_plan("Host", "Gift", 1, 100.0)
    return temp_db.get_plans_for_host("Host")[0]["plan_id"]


def test_purchase_messages_and_share_button_use_gift_route(temp_db, gift_plan, monkeypatch):
    from shop_bot.bot.user_router import fulfillment

    insert_user(temp_db.DB_FILE, 123)
    deliver = AsyncMock()
    monkeypatch.setattr(fulfillment, "_deliver_to_user", deliver)
    meta = {
        "user_id": 123, "action": "gift", "host_name": "Host", "plan_id": gift_plan,
        "price": 100, "months": 1, "payment_method": "YooKassa", "payment_id": "gift-test",
    }
    assert asyncio.run(fulfillment.process_successful_payment(AsyncMock(), meta))
    code = temp_db.get_user_inactive_gifts(123)[0]["gift_code"]
    link = f"https://app.example/gift/{code}"
    gift, receipt = deliver.await_args_list
    assert f"<code>{link}</code>" in gift.args[2]
    assert f"<code>{link}</code>" in receipt.args[2]
    button = gift.kwargs["reply_markup"].inline_keyboard[0][0]
    assert parse_qs(urlsplit(button.url).query)["url"] == [link]


@pytest.mark.parametrize("domain, prefix", [
    ("app.example", "https://app.example/gift/"),
    ("", "https://t.me/TestVpnBot?start=gift_"),
])
def test_admin_gift_link(temp_db, gift_plan, domain, prefix):
    # Do not create the production /app/project/backups directory at import time.
    with patch("pathlib.Path.mkdir"):
        from shop_bot.data_manager import backup_manager  # noqa: F401
    from shop_bot.webhook_server.app import create_webhook_app

    temp_db.update_setting("webapp_domain", domain)
    app = create_webhook_app(Mock())
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
    result = client.post("/admin/keys/create-ajax", data={
        "mode": "gift", "host_name": "Host", "plan_id": gift_plan,
    }).get_json()
    assert result["ok"], result
    assert result["gift_link"] == prefix + result["gift_code"]
