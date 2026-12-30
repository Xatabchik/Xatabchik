"""Only proven signups and external income since signup count for UTM."""
import re
import sqlite3
from unittest.mock import Mock

import pytest


def test_cohort_counts_users_and_orders_separately(temp_db):
    assert temp_db.create_utm_link("promo", budget=100)
    temp_db.register_user_if_not_exists(11, "old", None)
    for uid in (11, 12, 13):
        temp_db.log_utm_visit("promo", uid, "start")
        temp_db.register_user_if_not_exists(uid, "guest", None)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        # An existing user could previously be assigned the slug by any later /start.
        conn.execute("UPDATE users SET utm_slug = 'promo' WHERE telegram_id = 11")
        conn.executemany("""
            INSERT INTO transactions (payment_id, user_id, amount_rub, payment_method, status, created_date)
            VALUES (?, ?, ?, ?, ?, datetime('now', ?))
        """, [
            ("old", 11, 30, "Card", "paid", "+0 seconds"),
            ("before", 12, 40, "Card", "paid", "-1 day"),
            ("one", 12, 100, "Card", "paid", "+0 seconds"),
            ("two", 12, 25, "Card", "completed", "+0 seconds"),
            ("internal", 13, 50, "ReferralBalance", "success", "+0 seconds"),
            ("balance", 13, 50, "Balance", "success", "+0 seconds"),
            ("failed", 13, 75, "Card", "failed", "+0 seconds"),
        ])
    link, = temp_db.get_utm_analytics()
    assert link["starts"] == link["unique_users"] == 3
    assert link["registrations"] == 2
    assert link["paid_users"] == 1
    assert link["payments"] == 2
    assert link["revenue"] == 125
    assert link["roas_pct"] == 125

    assert temp_db.delete_utm_link("promo")
    assert temp_db.create_utm_link("promo")
    temp_db.log_utm_visit("promo", 12, "start")
    temp_db.register_user_if_not_exists(12, "guest", None)
    new, = temp_db.get_utm_analytics()
    assert new["registrations"] == new["payments"] == new["revenue"] == 0
    assert new["roas_pct"] is None


def test_utm_inactive_and_stale_visits_not_attributed(temp_db):
    assert temp_db.create_utm_link("paused")
    assert temp_db.create_utm_link("old")
    temp_db.log_utm_visit("old", 123, "start")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("UPDATE utm_links SET is_active = 0 WHERE slug = 'paused'")
        conn.execute("UPDATE utm_links SET created_at = datetime('now', '-3 days') WHERE slug = 'old'")
        conn.execute("UPDATE utm_visits SET created_at = datetime('now', '-2 days')")
    temp_db.log_utm_visit("paused", 123, "start")
    temp_db.register_user_if_not_exists(123, "guest", None)
    assert temp_db.get_user(123)["utm_slug"] is None
    links = {link["slug"]: link for link in temp_db.get_utm_analytics()}
    assert links["paused"]["starts"] == 0
    assert links["old"]["starts"] == 1


@pytest.mark.parametrize("slug,budget", [("a b", None), ("x" * 61, None), ("a", "bad"), ("a", -1), ("a", "inf")])
def test_invalid_link_or_budget_rejected(temp_db, slug, budget):
    assert not temp_db.create_utm_link(slug, budget=budget)


def test_utm_admin_create_filter_and_delete(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get("/analytics/utm")
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        assert client.post("/promotion/utm/create", data={"slug": "sample"}).status_code == 400
        assert temp_db.create_utm_link("other")
        result = client.post("/analytics/utm/create", data={
            "csrf_token": token, "slug": "sample", "source": "VK", "budget": "50.00",
        })
        assert result.status_code == 302
        assert result.location == "/promotion/utm"
        page = client.get("/promotion/utm?q=vk")
        assert "https://t.me/TestVpnBot?start=utm_sample" in page.text
        assert "utm_other" not in page.text
        assert page.text.index("utm_sample") < page.text.index("Добавить UTM-метку")
        assert client.post("/promotion/utm/sample/delete", data={"csrf_token": token}).status_code == 302
        assert [link["slug"] for link in temp_db.get_utm_analytics()] == ["other"]
