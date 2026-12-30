"""Coupon dashboard: revenue confidence, status filters and admin actions."""
import re
import sqlite3
from unittest.mock import Mock

from shop_bot.data_manager import remnawave_repository as repo


def test_only_exact_orders_count_and_missing_is_not_zero(temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany("INSERT INTO promo_codes(code) VALUES (?)", [
            ("EXACT",), ("MIXED",), ("UNKNOWN",), ("INTERNAL",), ("UNUSED",),
        ])
        conn.executemany("""
            INSERT INTO transactions(payment_id, user_id, amount_rub, payment_method, status)
            VALUES (?, ?, ?, ?, ?)
        """, [
            ("unrelated", 101, 2000, "Card", "paid"),
            ("a", 101, 100, "Card", "success"),
            ("b", 101, 50, "Card", "completed"),
            ("c", 102, 25, "Card", "paid"),
            ("other", 900, 250, "Card", "paid"),
            ("internal", 101, 120, "Balance", "success"),
            ("pending", 101, 99, "Card", "pending"),
        ])
        conn.executemany("""
            INSERT INTO promo_code_usages(code, user_id, order_id, applied_amount) VALUES (?, ?, ?, 5)
        """, [
            ("EXACT", 101, "a"), ("EXACT", 101, "b"),
            ("MIXED", 102, "c"), ("MIXED", 101, "lost"),
            ("UNKNOWN", 101, None), ("UNKNOWN", 101, "other"), ("UNKNOWN", 101, "pending"),
            ("INTERNAL", 101, "internal"),
        ])
    codes = {c["code"]: c for c in temp_db.get_coupons_analytics()}
    assert codes["EXACT"]["uses"] == 2
    assert codes["EXACT"]["unique_users"] == 1
    assert codes["EXACT"]["discount_sum"] == 10
    assert codes["EXACT"]["revenue"] == 150
    assert codes["MIXED"]["revenue"] == 25
    assert codes["MIXED"]["unmatched_uses"] == 1
    assert codes["UNKNOWN"]["revenue"] is None
    assert codes["UNKNOWN"]["unmatched_uses"] == 3
    assert codes["INTERNAL"]["matched_orders"] == 1
    assert codes["INTERNAL"]["revenue"] == codes["UNUSED"]["revenue"] == 0


def test_ambiguous_legacy_order_is_not_counted_twice(temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("DROP INDEX idx_promo_code_usages_order_id_unique")
        conn.execute("INSERT INTO promo_codes(code) VALUES ('A'), ('B')")
        conn.execute("""
            INSERT INTO transactions(payment_id, user_id, amount_rub, payment_method, status)
            VALUES ('duplicate', 101, 100, 'Card', 'paid')
        """)
        conn.execute("""
            INSERT INTO promo_code_usages(code, user_id, order_id)
            VALUES ('A', 101, 'duplicate'), ('B', 101, 'duplicate')
        """)
    assert [c["revenue"] for c in temp_db.get_coupons_analytics()] == [None, None]


def test_status_uses_utc_and_accounts_for_limited_slots(temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("""
            INSERT INTO promo_codes(code, is_active, valid_from, valid_until, usage_limit_total, used_total)
            VALUES ('ON', 1, NULL, datetime('now', '+1 day'), 2, 1),
                   ('OFF', 0, NULL, NULL, NULL, 0),
                   ('NEXT', 1, strftime('%Y-%m-%dT%H:%M:%S', 'now', '+5 minutes'), NULL, NULL, 0),
                   ('END', 1, NULL, strftime('%Y-%m-%dT%H:%M:%S', 'now', '-5 minutes'), NULL, 0),
                   ('FULL', 0, NULL, NULL, 1, 1),
                   ('HELD', 1, NULL, NULL, 1, 1)
        """)
        conn.execute("INSERT INTO promo_code_usages(code, user_id) VALUES ('ON', 101), ('FULL', 101)")
        conn.execute("INSERT INTO promo_code_reservations(code, user_id, payment_id) VALUES ('HELD', 101, 'hold')")
    codes = {c["code"]: c for c in temp_db.get_coupons_analytics()}
    assert {k: c["status"] for k, c in codes.items()} == {
        "ON": "active", "OFF": "disabled", "NEXT": "scheduled", "END": "expired",
        "FULL": "exhausted", "HELD": "exhausted",
    }
    assert codes["ON"]["days_left"] == 1
    assert codes["ON"]["limit_used_pct"] == 50
    assert codes["HELD"]["uses"] == 0 and codes["HELD"]["reserved"] == 1


def test_admin_create_filter_toggle_and_delete(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    temp_db.create_plan("PromoHost", "1 месяц", 1, 100)
    temp_db.create_plan("PromoHost", "2 месяца", 2, 180)
    plan_ids = [str(p["plan_id"]) for p in temp_db.get_plans_for_host("PromoHost")]
    assert len(plan_ids) == 2
    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get("/analytics/coupons")
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        assert client.post("/promotion/coupons/create", data={"code": "demo"}).status_code == 400
        assert repo.create_promo_code("OTHER", discount_amount=10)
        result = client.post("/analytics/coupons/create", data={
            "csrf_token": token, "code": "demo", "discount_percent": "10",
            "valid_from": "2038-01-03T01:00", "description": "Зимняя акция",
            "segment_type": "min_total_spent", "segment_value": "100",
            "applicable_plan_ids": plan_ids,
        })
        assert result.status_code == 302
        assert result.location == "/promotion/coupons"
        promo = repo.get_promo_code("DEMO")
        assert promo["valid_from"] == "2038-01-02T22:00:00"
        assert promo["segment_value"] == 100
        with sqlite3.connect(temp_db.DB_FILE) as conn:
            conn.execute("INSERT INTO promo_code_usages(code, user_id) VALUES ('DEMO', 101)")
        page = client.get(result.location, query_string={"q": "зим", "status": "scheduled"})
        assert "2038-01-03 01:00" in page.text
        assert "Нет данных" in page.text and "Без подтверждения: 1 из 1" in page.text
        assert "тарифы: " + ", ".join(plan_ids) in page.text
        assert page.text.index('data-code="DEMO"') < page.text.index("Создать промокод")
        assert 'data-code="OTHER"' not in page.text
        assert client.post("/promotion/coupons/DEMO/toggle", data={"csrf_token": token, "is_active": "0"}).status_code == 302
        assert 'data-code="DEMO"' not in client.get("/analytics/coupons?status=scheduled").text
        assert 'data-code="DEMO"' in client.get("/analytics/coupons?status=disabled").text
        assert client.post("/analytics/coupons/DEMO/delete", data={"csrf_token": token}).status_code == 302
        assert repo.get_promo_code("DEMO") is None
