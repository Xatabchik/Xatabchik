"""Temporary SQLite database, with a controlled Moscow clock."""
import sqlite3
from datetime import date, datetime
from decimal import Decimal

import pytest

from shop_bot.data_manager import server_costs as costs


@pytest.fixture
def at(monkeypatch):
    def set_time(value):
        instant = datetime.fromisoformat(value).replace(tzinfo=costs.MSK)
        monkeypatch.setattr(costs, "now", lambda: instant)
    return set_time


def test_leap_month_boundaries_price_changes_pause_resume_and_archive(temp_db, at):
    at("2024-01-31 12:00")
    key = temp_db.create_server_cost_entry("A", monthly_cost="3100", provider="P", location="RU")
    at("2024-02-01 00:00")
    temp_db.update_server_cost_entry(key, monthly_cost=2900, provider="Q")
    at("2024-02-01 12:00")
    temp_db.update_server_cost_entry(key, status="inactive")
    at("2024-02-02 05:00")
    temp_db.update_server_cost_entry(key, monthly_cost=5800, currency="usd", location="US")
    at("2024-02-28 12:00")
    temp_db.update_server_cost_entry(key, status="active")
    at("2024-02-29 06:00")
    temp_db.update_server_cost_entry(key, server_label="Renamed")
    temp_db.update_server_cost_entry(key, server_label="Renamed")  # no-op
    report = costs.get_economics_summary(date(2024, 1, 1))
    assert report["by_currency"] == {"RUB": 100, "USD": 150}
    assert report["by_provider"] == {"P": {"RUB": 50}, "Q": {"RUB": 50, "USD": 150}}
    assert report["by_location"] == {"RU": {"RUB": 100}, "US": {"USD": 150}}
    assert report["total_monthly_cost_by_currency"] == {"USD": 5800}
    assert report["active_count"] == 1
    assert len(report["entries"][0]["events"]) == 6
    at("2024-03-01 00:00")
    assert temp_db.delete_server_cost_entry(key)
    assert not temp_db.delete_server_cost_entry(key)
    assert not temp_db.update_server_cost_entry(key, status="active")
    assert not temp_db.get_server_cost_entries()
    at("2024-03-10 00:00")
    assert not costs.get_economics_summary()["by_currency"]
    archived = costs.get_economics_summary(date(2024, 2, 1), date(2024, 2, 29))
    assert archived["by_currency"] == {"RUB": 50, "USD": 300}
    assert archived["archived"][0]["costs"] == archived["by_currency"]
    assert not archived["total_monthly_cost_by_currency"]
    assert archived["archived"][0]["events"][-1]["kind"] == "archived"
    assert archived["archived"][0]["events"][0]["server_label"] == "A"
    assert temp_db.get_server_cost_entries(archived=True)[0]["status"] == "archived"


def test_purge_combines_only_daily_currency_weights_without_rounding_or_identities(temp_db, at):
    at("2025-03-31 00:00")
    keys = [costs.create_server_cost_entry("private", monthly_cost="0,10", comment="secret")
            for _ in range(2)]
    assert not costs.purge_server_cost_entry(keys[0], confirmed=True)
    at("2025-04-01 00:00")
    costs.update_server_cost_entry(keys[0], currency="EUR", monthly_cost=300)
    at("2025-04-01 06:00")
    for key in keys:
        costs.delete_server_cost_entry(key)
    with pytest.raises(ValueError):
        costs.purge_server_cost_entry(keys[0])
    start = date(2025, 3, 31)
    before = costs.get_economics_summary(start)
    assert before["daily"][start] == {"RUB": Decimal("0.01")}
    assert before["by_currency"] == {"RUB": Decimal("0.01"), "EUR": Decimal("2.5")}
    for key in keys:
        assert costs.purge_server_cost_entry(key, confirmed=True)
        assert not costs.purge_server_cost_entry(key, confirmed=True)
        assert costs.get_economics_summary(start)["daily"] == before["daily"]
    report = costs.get_economics_summary(start)
    assert not report["archived"] and not report["entries"]
    assert report["anonymous"] == before["by_currency"] == report["by_currency"]
    assert not report["by_provider"] and not report["by_location"]
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert not conn.execute("SELECT * FROM server_cost_events").fetchall()
        assert not conn.execute("SELECT * FROM server_cost_entries").fetchall()
        rows = conn.execute("SELECT * FROM server_cost_anonymous_daily").fetchall()
        assert len(rows) == 3
        assert all(len(row) == 3 and row[2].isdecimal() for row in rows)


def test_migration_uses_utc_fallback_and_preserves_known_end_only_once(temp_db, at):
    at("2025-05-02 00:00")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("DROP TABLE server_cost_events")
        conn.executemany("""
            INSERT INTO server_cost_entries
                (server_label, monthly_cost, currency, status, created_at, started_at, ended_at)
            VALUES (?,3100,'rub',?,'2025-04-30 21:00:00',?,?)
        """, [("active", "active", None, None),
              ("ended", "inactive", "2025-05-01T06:00:00+03:00", "2025-05-01 15:00:00"),
              ("stopped", "inactive", None, None)])
    temp_db.initialize_db()
    temp_db.initialize_db()
    report = costs.get_economics_summary()
    assert report["by_currency"] == {"RUB": 150}
    assert report["total_monthly_cost_by_currency"] == {"RUB": 3100}
    assert len(temp_db.get_server_cost_entries(only_active=True)) == 1
    assert [len(e["events"]) for e in report["entries"]] == [1, 2, 1]


def test_same_timestamp_changes_and_stale_edits(temp_db, at):
    at("2024-05-01 00:00")
    key = costs.create_server_cost_entry("B", monthly_cost=3100)
    revision = costs.get_economics_summary()["entries"][0]["revision"]
    costs.update_server_cost_entry(key, revision=revision, monthly_cost=6200)
    with pytest.raises(ValueError):
        costs.update_server_cost_entry(key, revision=revision, status="inactive")
    with pytest.raises(ValueError):
        costs.delete_server_cost_entry(key, revision=revision)
    at("2024-05-01 00:00:02.160000")
    assert costs.get_economics_summary()["by_currency"] == {"RUB": Decimal("0.01")}


@pytest.mark.parametrize("fields", [
    {"monthly_cost": price} for price in ["", -1, "NaN", "inf", "1.001", "1e20"]
] + [{"currency": "xx"}, {"currency": "€"}, {"status": "archived"}, {"server_label": " "}])
def test_reject_invalid_changes_without_partial_writes(temp_db, fields):
    key = costs.create_server_cost_entry("A")
    with pytest.raises(ValueError):
        costs.update_server_cost_entry(key, **fields)
    assert len(costs.get_economics_summary()["entries"][0]["events"]) == 1


def test_rollback_if_archive_deletion_fails(temp_db, at):
    at("2025-01-01")
    key = costs.create_server_cost_entry("A", monthly_cost=3100)
    at("2025-01-02")
    costs.delete_server_cost_entry(key)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("""CREATE TRIGGER simulate_failure BEFORE DELETE ON server_cost_entries
                        BEGIN SELECT RAISE(ABORT,'test'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        costs.purge_server_cost_entry(key, confirmed=True)
    report = costs.get_economics_summary()
    assert report["by_currency"] == {"RUB": 100}
    assert not report["anonymous"]
    assert report["archived"][0]["server_label"] == "A"


def test_external_income_uses_same_moscow_window_and_only_rub_costs(temp_db, at):
    at("2025-01-02 00:00")
    costs.create_server_cost_entry("Foreign", monthly_cost=310, currency="USD")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany("""
            INSERT INTO transactions(payment_id,user_id,status,payment_method,amount_rub,created_date)
            VALUES (?,1,?,?,?,?)
        """, [
            ("before", "success", "Card", 100, "2025-01-01 20:59:59"),
            ("left", "paid", "Card", 200, "2025-01-01 21:00:00"),
            ("middle", "completed", "Card", 10.5, "2025-01-02 08:55:11"),
            ("internal", "success", "Balance", 5, "2025-01-02 08:55:11"),
            ("failed", "failed", "Card", 10, "2025-01-02 08:55:11"),
            ("after", "paid", "Card", 120, "2025-01-02 21:00:00"),
        ])
    at("2025-01-02 10:00")
    today = date(2025, 1, 2)
    report = costs.get_economics_summary(today)
    assert report["income_rub"] == 200 and report["difference_rub"] is None
    key = costs.create_server_cost_entry("Local", monthly_cost=3100, started_at="2025-01-02T00:00+03:00")
    at("2025-01-03 00:00")
    costs.delete_server_cost_entry(key)
    costs.purge_server_cost_entry(key, confirmed=True)
    report = costs.get_economics_summary(today, today)
    assert report["income_rub"] == Decimal("210.50")
    assert report["difference_rub"] == Decimal("110.50")
    assert report["by_currency"] == {"USD": 10, "RUB": 100}


def test_feed_does_not_reconstruct_old_prices_from_filtered_rows(temp_db, at):
    at("2025-01-01 00:00")
    key = costs.create_server_cost_entry("A", monthly_cost=25, actor="editor")
    costs.create_server_cost_entry("B", monthly_cost=50)
    at("2025-01-02 00:00")
    costs.update_server_cost_entry(key, monthly_cost=35, status="inactive", actor="admin")
    at("2025-01-03 00:00")
    costs.delete_server_cost_entry(key, actor="editor")
    report = costs.get_economics_summary()
    entries = report["entries"] + report["archived"]
    feed = costs.event_feed(entries, server_id=key, kind="price", start=date(2025, 1, 2))
    assert feed == costs.event_feed(entries, kind="status")
    assert len(feed) == 1 and feed[0]["actor"] == "admin"
    assert feed[0]["changes"] == {"monthly_cost": 25, "status": "active"}
    assert len(costs.event_feed(entries, server_id=key, end=date(2025, 1, 1))) == 1
    assert costs.event_feed(entries)[0]["kind"] == "archived"
