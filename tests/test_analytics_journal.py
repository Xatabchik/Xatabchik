"""Journal and CSV use the same local ledger snapshot and MSK calendar."""
import csv
import io
import json
import re
import sqlite3
from html import unescape
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest


PATH = "/analytics/transactions"


@pytest.fixture
def client(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as web:
        with web.session_transaction() as session:
            session["logged_in"] = True
        yield web


def ledger(conn, pid, method="Platega", status="paid", amount=100, meta=None, created=None):
    conn.execute("""
        INSERT INTO transactions (payment_id, user_id, username, amount_rub, status, payment_method, metadata, created_date)
        VALUES (?, 123, 'buyer', ?, ?, ?, ?, coalesce(?, CURRENT_TIMESTAMP))
    """, (pid, amount, status, method, json.dumps(meta) if isinstance(meta, dict) else meta, created))


def export(client, **args):
    response = client.get(PATH + ".csv", query_string=args)
    assert response.status_code == 200
    assert response.data.startswith(b"\xef\xbb\xbf")
    return list(csv.DictReader(io.StringIO(response.data.decode("utf-8-sig")), delimiter=";"))


def test_income_and_exact_filters_are_not_metadata_search(temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        ledger(conn, "incoming", " Platega ", " COMPLETED ", meta={"action": "top_up"})
        ledger(conn, "pending", status="pending", meta={"action": "top_up"})
        ledger(conn, "other", "Platega QR", meta={"action": "new", "note": "pending top_up"})
        ledger(conn, "balance", "Balance")
        ledger(conn, "ref", "ReferralBalance")
        ledger(conn, "transfer", "ReferralTransfer")
        ledger(conn, "payout", "referral_payout", amount=-10)
        ledger(conn, "invalid", None, meta="invalid json")
        ledger(conn, "zero", amount=0, meta={"action": []})

    def ids(**filters):
        rows, total = temp_db.get_transactions_paginated(**filters)
        assert total == len(rows)
        return {t["payment_id"] for t in rows}

    assert ids(kind="income") == {"incoming", "other"}
    assert ids(kind="income", method="platega", purpose="top_up", status="completed") == {"incoming"}
    assert ids(method="Platega", status="pending") == {"pending"}
    assert ids(kind="income", status="pending") == set()
    assert ids(kind="balance") == {"balance", "ref"}
    assert ids(kind="transfer") == {"transfer"}
    assert ids(kind="payout") == {"payout"}
    assert ids(purpose="top_up") == {"incoming", "pending"}
    assert "invalid" in ids(purpose="legacy")
    assert ids(method="%' OR 1=1 --") == set()


@pytest.mark.parametrize("days", [7, 30, 90])
def test_calendar_includes_first_msk_midnight_not_previous_second(temp_db, days):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        start, previous = conn.execute("""
            SELECT datetime(date('now', '+3 hours'), ?, '-3 hours'),
                   datetime(date('now', '+3 hours'), ?, '-3 hours', '-1 second')
        """, (f"-{days - 1} days",) * 2).fetchone()
        ledger(conn, "before", created=previous)
        ledger(conn, "at", created=start)
    rows, total = temp_db.get_transactions_paginated(days=days)
    assert total == 1 and rows[0]["payment_id"] == "at"
    assert rows[0]["created_msk"].endswith("00:00:00")
    assert temp_db.get_transactions_paginated()[1] == 2


def test_reconcile_reports_both_missing_sides_and_conflicts_read_only(client, temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        ledger(conn, "conflict", status="pending")
        ledger(conn, "no-invoice")
        ledger(conn, "paid-alias", status="succeeded")
        ledger(conn, "cancel-alias", status="canceled")
        ledger(conn, "matching", status="pending")
        ledger(conn, "balance", "ReferralBalance")
        ledger(conn, "transfer", "ReferralTransfer")
        ledger(conn, "payout", "referral_payout", amount=-100)
        conn.executemany("""
            INSERT INTO pending_transactions(payment_id, user_id, amount_rub, status, metadata)
            VALUES (?, ?, ?, ?, '{"payment_method":"Platega","platega_transaction_id":"prov-77"}')
        """, [
            ("conflict", 456, 50, "paid"),
            ("no-ledger", 123, 100, "paid"),
            ("paid-alias", 123, 100, "paid"),
            ("cancel-alias", 123, 100, "cancelled"),
            ("matching", 123, 100, "pending"),
        ])

    def snapshot():
        with sqlite3.connect(temp_db.DB_FILE) as conn:
            return [conn.execute(f"SELECT * FROM {table} ORDER BY payment_id").fetchall()
                    for table in ("transactions", "pending_transactions")]

    before = snapshot()
    html = client.get(PATH, query_string={"reconcile": 1}).text
    assert "Нет записи в журнале" in html and "Нет счёта" in html
    assert "Не совпадают: статус, сумма, пользователь" in html
    assert "Журнал: Ожидает оплаты" in html and "Счёт: Оплачено" in html
    assert '<option value="pending">Ожидает оплаты</option>' in html
    rows = {tx["payment_id"]: tx for tx in export(client, reconcile=1)}
    assert set(rows) == {"conflict", "no-invoice", "no-ledger"}
    assert rows["conflict"]["Статус в журнале"] == "pending"
    assert rows["conflict"]["Статус счёта"] == "paid"
    assert rows["no-ledger"]["Статус в журнале"] == ""
    assert rows["no-invoice"]["Статус счёта"] == ""
    assert [r["payment_id"] for r in export(client, reconcile=1, kind="income")] == ["no-invoice"]
    assert [r["payment_id"] for r in export(client, reconcile=1, q="prov-77", status="paid")] == ["no-ledger"]
    assert {r["payment_id"] for r in export(client, status="pending")} == {"matching", "conflict"}
    assert snapshot() == before


def test_links_csv_sort_pagination_and_local_key_details(client, temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("INSERT INTO users(telegram_id, username) VALUES (123, 'key_owner')")
        conn.execute("""
            INSERT INTO vpn_keys(key_id, user_id, host_name, email, subscription_url)
            VALUES (17, 123, 'host', 'my-key@example.org', 'private-url')
        """)
        for i in range(21):
            ledger(conn, f"a&b+%_{i}", meta={
                "action": "lte_gb_topup", "key_id": 17, "package_id": 2, "size_gb": 1.5,
                "platega_transaction_id": "provider;id", "plan_name": "=untrusted", "host_name": "original",
            }, created="2024-12-31 21:01:00")
        ledger(conn, "a&b+%_hidden", status="pending", meta={"action": "lte_gb_topup"})
    args = dict(q="a&b+%_", status="paid", purpose="lte_gb_topup", method="Platega",
                kind="income", sort_by="amount", sort_dir="asc")
    html = client.get(PATH, query_string=args).text
    assert "2025-01-01" in html and "00:01:00" in html
    assert 'data-journal-key="17"' in html and "my-key@example.org" in html
    assert "@key_owner · 123" in html and "Пакет: original" in html
    assert '<option value="paid" selected>Оплачено</option>' in html
    assert '<dt>Пакет</dt><dd>host</dd>' in html
    assert 'href="/admin/keys?open=17"' in html and "Управление ключом #17" in html
    assert "private-url" not in html and "/admin/keys/0/details" not in html
    assert "№2 · 1.5 ГБ" in html and "provider;id" in html
    links = [unescape(link) for link in re.findall('href="([^"]+)"', html)]
    next_page = next(link for link in links if link.startswith(PATH) and "page=2" in link)
    download = next(link for link in links if link.startswith(PATH + ".csv"))
    assert parse_qs(urlsplit(download).query) == {k: [v] for k, v in args.items()}
    assert parse_qs(urlsplit(next_page).query) == {k: [v] for k, v in {**args, "page": "2"}.items()}
    ids = [unescape(pid) for page in (html, client.get(next_page).text)
           for pid in re.findall('data-copy-payment="(a[^"]+)"', page)]
    assert ids == [f"a&b+%_{i}" for i in reversed(range(21))]
    rows = export(client, **args)
    assert [row["payment_id"] for row in rows] == ids
    assert rows[0]["Дата (МСК)"] == "2025-01-01 00:01:00"
    assert rows[0]["Пакет"] == "original"
    assert rows[0]["Докупка"] == "№2 · 1.5 ГБ"
    assert rows[0]["Статус"] == "paid"
    assert rows[0]["Тариф"] == "'=untrusted"
    assert rows[0]["ID провайдера"] == "provider;id"
    assert client.get(PATH, query_string={**args, "page": 10**30}).location == next_page


def test_admin_key_dates_use_msk_without_changing_raw_timestamps(client, temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("""
            INSERT INTO vpn_keys(key_id, user_id, email, host_name, created_at, expire_at)
            VALUES (17, 123, 'my-key@example.org', 'test', '2025-12-31 21:01:02', '2026-01-31T23:59:59+03:00')
        """)
    page = client.get("/admin/keys?open=17").text
    assert "Истекает (МСК)" in page and "Создан (МСК)" in page
    for html in (page, client.get("/admin/keys/table.partial").text):
        assert "2026-01-01 00:01:02" in html and "2026-01-31 23:59:59" in html
    key = client.get("/admin/keys/17/details").get_json()["key"]
    assert key["created_msk"] == "2026-01-01 00:01:02"
    assert key["expire_msk"] == "2026-01-31 23:59:59"
    assert key["created_at"] == "2025-12-31 21:01:02"
    assert key["expire_at"] == "2026-01-31T23:59:59+03:00"


def test_export_streams_past_previous_cap(client, temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("""
            WITH RECURSIVE ids(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM ids WHERE n < 100001)
            INSERT INTO transactions(payment_id, user_id, status, amount_rub, payment_method)
            SELECT 'p-' || n, 123, 'paid', n, 'Platega' FROM ids
        """)
    response = client.get(PATH + ".csv?sort_by=amount&sort_dir=asc")
    assert response.is_streamed
    assert sum(chunk.count(b"\r\n") for chunk in response.response) == 100002


def test_both_routes_require_login(client):
    with client.session_transaction() as session:
        session.clear()
    for suffix in ("", ".csv"):
        response = client.get(PATH + suffix + "?reconcile=1")
        assert response.status_code == 302 and response.location.endswith("/login")
