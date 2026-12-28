"""Real Flask session, CSRF protection, tier service and temporary SQLite database."""
import re
import sqlite3
from unittest.mock import Mock

import pytest

from conftest import insert_user


ROOT = "/referral-program"


@pytest.fixture
def client(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as web:
        yield web


def _admin(client):
    with client.session_transaction() as session:
        session["logged_in"] = True
    page = client.get(f"{ROOT}/tiers")
    assert page.status_code == 200
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def _form(token, config):
    return {
        "csrf_token": token, "enabled": "on", "notifications": "on", "mode": "tiered",
        "revision": config["revision"], "grace_days": "5", "percentage": "11.25",
        "level_id": [str(config["levels"][0]["id"]), ""],
        "level_threshold": ["0", "1"], "level_percentage": ["9.5", "14"],
        "level_name": ["Начало", "Эксперт"], "level_emoji": ["", "🌟"], "action": "save",
    }


def _seed(db):
    insert_user(db.DB_FILE, 101, "partner")
    insert_user(db.DB_FILE, 102, "buyer", referred_by=101)
    insert_user(db.DB_FILE, 103, "other")
    with sqlite3.connect(db.DB_FILE) as conn:
        key = conn.execute("""
            INSERT INTO vpn_keys(user_id, host_name, key_email, expire_at)
            VALUES (102, 'test', 'test@example.org', datetime('now', '+7 days'))
        """).lastrowid
        for pid in ["paid-1", "paid-2"]:
            conn.execute("""
                INSERT INTO referral_paid_periods(payment_id,user_id,key_id,starts_at,ends_at)
                VALUES (?,102,?,datetime('now','-1 day'),datetime('now','+7 days'))
            """, (pid, key))
        conn.execute("UPDATE referral_period_migration SET unverified = 42 WHERE version = 1")


def test_all_admin_views_require_panel_session_and_posts_require_csrf(client, temp_db):
    for page in ("partners", "partners/101", "tiers", "rewards", "analytics", "settings"):
        response = client.get(f"{ROOT}/{page}")
        assert response.status_code == 302 and response.location.endswith("/login")
    token = _admin(client)
    for path in ("tiers", "partners/101/override", "settings"):
        assert client.post(f"{ROOT}/{path}").status_code == 400
    with client.session_transaction() as session:
        session["logged_in"] = False
    for path in ("tiers", "partners/101/override"):
        response = client.post(f"{ROOT}/{path}", data={"csrf_token": token})
        assert response.status_code == 302 and response.location.endswith("/login")


def test_preview_then_publish_ladder_and_reject_stale_or_invalid_edits(client, temp_db):
    from shop_bot.data_manager import referral_tiers as tiers

    _seed(temp_db)
    token = _admin(client)
    before = tiers.config()
    form = _form(token, before)
    preview = client.post(f"{ROOT}/tiers", data={**form, "action": "preview"})
    assert preview.status_code == 200
    assert "Новый → Эксперт" in preview.text and "0 → 1" in preview.text
    assert "<strong>42</strong>" in preview.text
    assert tiers.config() == before
    response = client.post(f"{ROOT}/tiers", data=form)
    assert response.status_code == 303
    after = tiers.config()
    assert after["mode"] == "tiered" and after["enabled"] and after["notifications"]
    assert after["percentage"] == 11.25 and after["grace_days"] == 5
    assert [row["name"] for row in after["levels"]] == ["Начало", "Эксперт"]
    assert after["levels"][0]["id"] == before["levels"][0]["id"]
    assert tiers.summary(101)["percentage"] == 14
    assert client.post(f"{ROOT}/tiers", data=form).status_code == 400
    form["revision"] = after["revision"]
    for change in ({"level_threshold": ["0", "0"]}, {"level_id": [""]}, {"percentage": "NaN"}):
        assert client.post(f"{ROOT}/tiers", data={**form, **change}).status_code == 400
    assert tiers.config() == after


def test_partners_filter_paging_grace_history_and_override(client, temp_db, monkeypatch):
    from shop_bot.data_manager import referral_tiers as tiers
    from shop_bot.webhook_server import referral_reports

    _seed(temp_db)
    token = _admin(client)
    assert "Предпросмотр" in client.get(f"{ROOT}/partners").text
    assert "@other" in client.get(f"{ROOT}/partners?q=@Other").text
    client.post(f"{ROOT}/tiers", data=_form(token, tiers.config()))
    for value in ("19.75", "0"):
        client.post(f"{ROOT}/partners/101/override", data={
            "csrf_token": token, "action": "set", "percentage": value,
        })
        assert tiers.summary(101)["override"] == float(value)
    client.post(f"{ROOT}/partners/101/override", data={
        "csrf_token": token, "action": "set", "percentage": "101",
    })
    assert tiers.summary(101)["override"] == 0
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("DELETE FROM referral_paid_periods")
    tiers.refresh()
    level = tiers.config()["levels"][1]["id"]
    listing = client.get(f"{ROOT}/partners?status=grace&level={level}").text
    assert "@partner" in listing and "Эксперт" in listing and "0 / 1" in listing
    assert "@partner" not in client.get(f"{ROOT}/partners?status=active").text
    monkeypatch.setattr(referral_reports, "PAGE_SIZE", 1)
    assert "Риск понижения" in client.get(f"{ROOT}/partners/101").text
    assert "0%" in client.get(f"{ROOT}/partners/101?page=2").text
    assert "@partner" in client.get(f"{ROOT}/partners?status=override").text
    response = client.post(f"{ROOT}/partners/101/override", data={"csrf_token": token, "action": "clear"})
    assert response.status_code == 303 and tiers.summary(101)["override"] is None
    assert "@partner" not in client.get(f"{ROOT}/partners?status=override").text
    assert client.get(f"{ROOT}/partners/{2**65}").status_code == 404


def test_ledger_and_analytics_use_moscow_days_and_handle_legacy_rewards(client, temp_db):
    _seed(temp_db)
    _admin(client)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executescript("""
            INSERT INTO referral_rewards(payment_id,kind,referrer_id,amount,created_at)
              VALUES ('old','topup',101,5,'2025-12-31 20:59:59');
            INSERT INTO referral_rewards(payment_id,kind,referrer_id,amount,created_at,
                                         invitee_id,base_amount,percentage,level_name)
              VALUES ('p<123>','purchase',101,12.50,'2025-12-31 21:00:00',102,100,12.5,'Первый');
            INSERT INTO transactions(payment_id,user_id,status,amount_rub,payment_method,created_date)
              VALUES ('p<123>',102,'paid',100,'YooKassa','2025-12-31 21:00:00'),
                     ('internal',102,'paid',300,'Balance','2026-01-01 01:00:00'),
                     ('transfer',102,'paid',200,'ReferralTransfer','2026-01-01 01:00:00'),
                     ('old-transfer',102,'paid',200,'referral_transfer','2026-01-01 01:00:00'),
                     ('later',102,'paid',500,'YooKassa','2026-01-01 21:00:00');
        """)
    period = "start=2026-01-01&end=2026-01-01"
    ledger = client.get(f"{ROOT}/rewards?{period}&partner=101&invitee=102").text
    assert "01.01.2026 00:00" in ledger and "p&lt;123&gt;" in ledger and "Первый" in ledger
    assert ">old<" not in ledger
    assert ">old<" in client.get(f"{ROOT}/rewards?kind=topup").text
    page = client.get(f"{ROOT}/analytics?{period}")
    assert page.status_code == 200
    assert "100.00 ₽" in page.text and "87.50 ₽" in page.text and "@partner" in page.text


def test_legacy_panel_and_telegram_reject_each_others_stale_edits(client, temp_db):
    from shop_bot.data_manager import referral_tiers as tiers

    token = _admin(client)
    revision = tiers.config()["revision"]
    for path in ("/settings", f"{ROOT}/settings"):
        assert f'name="referral_revision" value="{revision}"' in client.get(path).text
    payload = {"csrf_token": token, "referral_revision": revision, "fixed_referral_bonus_amount": "23"}
    assert client.post(f"{ROOT}/settings", data=payload).status_code == 302
    assert temp_db.get_setting("fixed_referral_bonus_amount") == "23"
    assert not tiers.update_legacy({"fixed_referral_bonus_amount": "55"}, revision)
    assert tiers.update_legacy({"fixed_referral_bonus_amount": "45"}, revision + 1)
    client.post(f"{ROOT}/settings", data={**payload, "minimum_withdrawal": "1"})
    assert temp_db.get_setting("fixed_referral_bonus_amount") == "45"
    assert temp_db.get_setting("minimum_withdrawal") != "1"
    current = tiers.config()["revision"]
    temp_db.update_setting("enable_referral_days_bonus", "true")
    client.post("/settings", data={"csrf_token": token, "referral_revision": current,
                                  "enable_referral_days_bonus": "off"})
    assert temp_db.get_setting("enable_referral_days_bonus") == "false"
    assert not tiers.update_legacy({"enable_referral_days_bonus": "true"}, current)


def test_old_pages_and_settings_do_not_overwrite_tiered_mode(client, temp_db):
    from shop_bot.data_manager import referral_tiers as tiers

    temp_db.update_setting("referral_withdraw_card_enabled", "true")
    token = _admin(client)
    for page in ("requests", "top", "settings", "analytics", "rewards", "partners"):
        assert client.get(f"{ROOT}/{page}").status_code == 200
    assert f'href="{ROOT}/analytics"' in client.get("/analytics/referrals").text
    assert 'name="referral_reward_type"' in client.get(f"{ROOT}/settings").text
    client.post(f"{ROOT}/tiers", data=_form(token, tiers.config()))
    before = tiers.config()
    assert 'name="referral_reward_type"' not in client.get(f"{ROOT}/settings").text
    settings = client.get("/settings").text
    assert 'name="enable_referral_days_bonus"' not in settings
    assert 'name="enable_referrals"' not in settings
    payload = {
        "csrf_token": token, "referral_percentage": "80", "referral_reward_type": "fixed_purchase",
        "enable_referrals": "off", "referral_withdraw_enabled": "true", "minimum_withdrawal": "125",
    }
    assert client.post(f"{ROOT}/settings", data=payload).status_code == 302
    assert temp_db.get_setting("referral_withdraw_enabled") == "true"
    assert temp_db.get_setting("referral_withdraw_card_enabled") == "true"
    assert temp_db.get_setting("minimum_withdrawal") == "125"
    assert client.post("/settings", data=payload).status_code == 302
    assert temp_db.get_setting("referral_reward_type") != "fixed_purchase"
    assert tiers.config() == before
