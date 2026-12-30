"""Сверка финансовых метрик на одном журнале, включая границы дней по Москве."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from conftest import insert_user


@pytest.fixture
def ledger(temp_db, monkeypatch):
    now = datetime(2024, 3, 1, 1, tzinfo=timezone(timedelta(hours=3)))
    monkeypatch.setattr(temp_db, "get_msk_time", lambda: now)
    return temp_db


def _tx(db, created, amount, method="Card", status="paid", user=1, meta="{}"):
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.execute(
            """INSERT INTO transactions
               (payment_id, user_id, amount_rub, payment_method, status, created_date, metadata)
               VALUES (hex(randomblob(12)), ?, ?, ?, ?, ?, ?)""",
            (user, amount, method, status, created, meta),
        )


def test_external_income_agrees_across_reports(ledger):
    when = "2024-02-29 21:00:00"
    for status in ("paid", " success ", "SUCCEEDED", "Completed"):
        _tx(ledger, when, 12.5, status=status, meta='{"action":"top_up"}')
    for method in (
        "Balance", " referralbalance ", "referral_balance", "ReferralTransfer", "referral_transfer",
        "referral_payout", "ReferralPayout", "payout", "transfer", "admin", "promo", "unknown", None,
    ):
        _tx(ledger, when, 100, method, user=2)
    _tx(ledger, when, 0)
    _tx(ledger, when, -10)
    _tx(ledger, when, 100, method=" card ", status="pending")
    _tx(ledger, when, 100, status="cancelled")
    overview = ledger.get_sales_overview()
    admin = ledger.get_admin_stats()
    assert admin["total_payments"] == admin["today_payments"] == 4
    assert admin["total_income"] == admin["today_income"] == ledger.get_total_spent_sum() == 50
    assert overview["all"]["revenue"] == overview["today"]["revenue"] == 50
    assert overview["current"]["unique_payers"] == overview["current"]["repeat_payers"] == 1
    assert overview["failed_or_pending_by_status"] == {"pending": 1, "cancelled": 1}
    assert ledger.get_revenue_series()["revenue"]["2024-03-01"] == 50
    assert ledger.get_revenue_forecast()["revenue_so_far_this_month"] == 50
    buyer, = ledger.get_top_buyers()
    assert (buyer["user_id"], buyer["successful_tx"], buyer["avg_check"]) == (1, 4, 12.5)
    method, = ledger.get_payment_methods_analytics()
    assert method["total_attempts"] == 6
    assert method["pending"] == 1
    assert method["success_rate_pct"] == pytest.approx(100 * 4 / 6)
    assert method["revenue"] == 50


@pytest.mark.parametrize("days", [7, 30, 90])
def test_periods_use_adjacent_moscow_dates_and_fill_gaps(ledger, days):
    midnight_utc = datetime(2024, 2, 29, 21)
    start = midnight_utc - timedelta(days=days - 1)
    previous = start - timedelta(days=days)
    _tx(ledger, str(previous - timedelta(seconds=1)), 100, user=3)
    _tx(ledger, str(previous), 20)
    _tx(ledger, str(start - timedelta(seconds=1)), 10)
    _tx(ledger, str(start), 15)
    _tx(ledger, str(midnight_utc), 25, user=2)
    _tx(ledger, str(midnight_utc + timedelta(days=1)), 200, user=4)
    overview = ledger.get_sales_overview(days)
    assert overview["previous"]["revenue"] == 30
    assert overview["previous"]["repeat_payers"] == 1
    assert overview["current"]["revenue"] == 40
    assert overview["current"]["transactions"] == 2
    assert overview["current"]["avg_check"] == 20
    assert overview["current"]["new_payers"] == 1
    assert overview["current"]["repeat_payers"] == 0
    assert [buyer["user_id"] for buyer in ledger.get_top_buyers(days=days)] == [2, 1]
    assert ledger.get_payment_methods_analytics(days=days)[0]["revenue"] == 40
    series = ledger.get_revenue_series(days)
    assert len(series["revenue"]) == len(series["transactions"]) == days
    assert list(series["revenue"].values()) == [15] + [0] * (days - 2) + [25]
    assert list(series["transactions"].values()) == [1] + [0] * (days - 2) + [1]


def test_forecast_uses_seven_complete_days_with_zeroes_and_month_to_date(ledger):
    _tx(ledger, "2024-02-22 20:59:59", 999)
    _tx(ledger, "2024-02-22 21:00:00", 40)
    _tx(ledger, "2024-02-29 20:59:59", 30)
    _tx(ledger, "2024-02-29 21:00:00", 300)
    _tx(ledger, "2024-03-01 21:00:00", 999)
    forecast = ledger.get_revenue_forecast()
    assert forecast["daily_avg_revenue_7d"] == 10
    assert forecast["daily_avg_transactions_7d"] == pytest.approx(2 / 7)
    assert forecast["revenue_so_far_this_month"] == 300
    assert forecast["days_left_in_month"] == 30
    assert forecast["forecast_revenue_month_end"] == 600
    assert forecast["forecast_transactions_month_end"] == 1 + round(2 / 7 * 30)


def test_only_first_extension_counts_for_trial_estimate(ledger):
    insert_user(ledger.DB_FILE, 1, trial_used=1, registration_date="2024-02-29 21:00:00")
    with sqlite3.connect(ledger.DB_FILE) as conn:
        conn.execute("INSERT INTO vpn_keys (key_id, user_id, created_at) VALUES (7, 1, '2024-02-29 21:00:00')")
    assert ledger.get_admin_stats()["today_new_users"] == 1
    daily = ledger.get_daily_stats_for_charts()
    assert len(daily["users"]) == len(daily["keys"]) == 30
    assert daily["users"]["2024-03-01"] == daily["keys"]["2024-03-01"] == 1
    meta = '{"action":"extend","key_id":"7"}'
    _tx(ledger, "2024-02-29 20:59:59", 30, meta=meta)
    _tx(ledger, "2024-02-29 21:00:00", 30, meta="invalid json")
    _tx(ledger, "2024-02-29 21:01:00", 30, "ReferralBalance", "completed", meta=meta)
    _tx(ledger, "2024-02-29 21:02:00", 30, meta=meta)
    trial = ledger.get_trial_key_stats()
    assert trial["extended_trial_real_money"] == 0
    assert trial["extended_trial_via_referral_balance"] == 1


@pytest.fixture
def panel(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        yield client


def test_reports_use_one_period_for_summary_chart_and_links(ledger, panel):
    _tx(ledger, "2024-02-29 21:00:00", 25, "Bank A", "completed")
    _tx(ledger, "2024-02-20 21:00:00", 20, "Bank B")
    _tx(ledger, "2024-02-29 21:00:00", 100, "ReferralBalance")
    page = panel.get("/analytics?days=7")
    assert page.status_code == 200
    assert "Поступления и оплаты за 7 дней" in page.text
    assert "+25.0%" in page.text
    assert "/analytics/transactions?kind=income&amp;days=7" in page.text
    assert "/analytics/transactions?reconcile=1&amp;days=7" in page.text
    assert "Топ покупателей" in page.text
    methods = panel.get("/analytics/payment-methods?days=7")
    assert methods.status_code == 200
    assert "Bank B" not in methods.text and "ReferralBalance" not in methods.text
    assert "/analytics/transactions?kind=income&amp;days=7&amp;method=Bank+A" in methods.text
    for days, expected in [(7, 7), (90, 90), (0, 30), (1000000, 30)]:
        chart = panel.get(f"/analytics/overview_charts.json?days={days}").json
        assert len(chart["revenue"]) == expected
        assert sum(chart["revenue"].values()) == (25 if expected == 7 else 45)
    stats = panel.get("/statistics")
    assert stats.status_code == 200
    raw = stats.text.split('id="statistics-chart-data" type="application/json">')[1].split("</script>")[0]
    assert sum(json.loads(raw)["payments"].values()) == 25


def test_plan_shares_include_orders_outside_top_five(temp_db, panel):
    for number in range(6):
        metadata = json.dumps({"action": "new", "host_name": f"Pack{number}", "plan_name": "VPN"})
        _tx(temp_db, str(datetime.now(timezone.utc)), 10, "Balance", meta=metadata)
    page = panel.get("/analytics/forecast")
    assert page.status_code == 200
    assert "Pack0" in page.text and "Pack5" not in page.text
    assert "16.7%" in page.text and "20.0%" not in page.text
