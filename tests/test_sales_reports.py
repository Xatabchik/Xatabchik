import json
import sqlite3
from unittest.mock import Mock

import pytest

from conftest import insert_user


@pytest.fixture
def admin(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        yield client


def test_shared_analytics_navigation_and_titles(admin):
    pages = {
        "/analytics": "Обзор",
        "/statistics": "Статистика",
        "/analytics/transactions": "Транзакции",
        "/analytics/plans": "Популярные тарифы",
        "/analytics/payment-methods": "Способы оплаты",
        "/analytics/referrals": "Рефералы",
        "/analytics/economics": "Серверы и экономика",
        "/analytics/forecast": "Прогнозы",
    }
    for path, title in pages.items():
        response = admin.get(path)
        assert response.status_code == 200, path
        assert f"<title>Продажи и аналитика — {title}</title>" in response.text
        sidebar = response.text.split('id="analytics-search"')[1].split("</aside>")[0]
        assert sidebar.count('aria-current="page"') == 1
        assert sidebar.count("data-terms=") == len(pages)
        assert all(f'href="{url}"' in sidebar for url in pages)
        picker = response.text.split('id="analytics-picker"')[1].split("</select>")[0]
        assert picker.count(" selected") == 1
        assert picker.count("<option ") == len(pages)
        assert f'value="{path}" selected>{title}</option>' in picker


def test_promotion_has_its_own_menu_and_tools(admin):
    tools = {
        "/promotion": "Рассылки",
        "/promotion/utm": "UTM-метки",
        "/promotion/coupons": "Промокоды",
    }
    sales_menu = admin.get("/analytics").text.split('<div id="analytics">', 1)[0]
    assert sales_menu.count('href="/promotion"') == 2
    assert 'href="/promotion" class="nav-link active"' not in sales_menu
    for path, title in tools.items():
        response = admin.get(path)
        assert response.status_code == 200
        main, report = response.text.split('<div id="analytics">', 1)
        assert f"<title>Продвижение — {title}</title>" in main
        assert 'href="/promotion" class="nav-link active"' in main
        assert 'href="/analytics" class="nav-link active"' not in main
        nav = report.split("</select>", 1)[0]
        assert nav.count("data-terms=") == nav.count("<option ") == len(tools)
        assert all(f'href="{url}"' in nav for url in tools)
        assert nav.count('aria-current="page"') == nav.count(" selected") == 1
        assert f'value="{path}" selected>{title}</option>' in nav
        assert '/analytics/' not in report


def test_legacy_promotion_links_keep_context_and_use_new_actions(admin):
    page = admin.get("/analytics/broadcasts?view=new").text
    assert 'action="/promotion/broadcasts/create"' in page
    for tool in ("utm", "coupons"):
        page = admin.get(f"/analytics/{tool}?q=winter").text
        assert 'value="winter"' in page
        assert f'action="/promotion/{tool}/create"' in page


def test_statistics_keeps_its_url_inside_analytics_only(admin):
    html = admin.get("/statistics").text
    main_menu, report = html.split('<div id="analytics">', 1)
    assert 'href="/statistics"' not in main_menu
    assert 'href="/analytics" class="nav-link active"' in main_menu
    analytics = report.split("<h3>Аналитика</h3>")[1].split("<h3>Статистики</h3>")[0]
    assert analytics.index('href="/analytics"') < analytics.index('href="/statistics"')
    assert 'aria-current="page"' in analytics.split('href="/statistics"')[1]
    assert report.count('class="stats-card"') == 6
    for chart in ("Users", "Keys", "Payments", "Referrals", "Plans"):
        assert f'id="chart{chart}"' in report


def test_tariff_orders_keep_package_snapshot_and_separate_repeats(temp_db, admin):
    with sqlite3.connect(temp_db.DB_FILE) as db:
        for i, (package, plan, action, method, amount, age) in enumerate([
            ("Basic", 1, "new", "Balance", 100, 0),
            ("Basic", "1", "extend", "YooKassa", 150, 0),
            ("Family", 2, "gift", "Balance", 500, 0),
            ("Basic", 1, "top_up", "YooKassa", 500, 0),
            ("Basic", 1, "lte_gb_topup", "Balance", 20, 0),
            ("Archived", 3, "new", "YooKassa", 800, 10),
            (None, None, "new", "Balance", 90, 0),
        ]):
            meta = {"action": action, "host_name": package, "plan_id": plan, "plan_name": "1 месяц"}
            db.execute("""
                INSERT INTO transactions(payment_id, user_id, amount_rub, status, payment_method, metadata, created_date)
                VALUES (?, 1, ?, 'paid', ?, ?, datetime('now', ?))
            """, (str(i), amount, method, json.dumps(meta), f"-{age} days"))
        db.execute("""INSERT INTO transactions(payment_id, user_id, amount_rub, status, metadata)
                      VALUES ('corrupt', 2, 100, 'paid', 'invalid-json')""")
    basic, family, missing = temp_db.get_plans_analytics(days=7)
    assert basic["host_name"] == "Basic" and basic["sales"] == 2
    assert basic["avg_check"] == 125 and basic["repeat_buyers"] == 1 and basic["extensions"] == 1
    assert family["host_name"] == "Family" and family["gifts"] == 1 and not family["repeat_buyers"]
    assert missing["host_name"] == "Пакет не указан"
    assert len(temp_db.get_plans_analytics(limit=None)) == 4
    html = admin.get("/analytics/plans?package=Family&days=7&sort=revenue").text
    assert "500.00 ₽" in html and "250.00 ₽" not in html and "Archived" not in html
    assert "Family · " in admin.get("/statistics").text.replace("\\u00b7", "·")


def test_referral_metrics_distinguish_active_paid_from_external_payments(temp_db, admin):
    for uid in (10, 11, 12):
        insert_user(temp_db.DB_FILE, uid, referred_by=7)
    with sqlite3.connect(temp_db.DB_FILE) as db:
        for i, uid in enumerate((10, 10, 11)):
            tag = "trial" if uid == 11 else "paid"
            key = db.execute("""
                INSERT INTO vpn_keys(user_id, host_name, key_email, expire_at, tag)
                VALUES (?, 'Basic', ?, datetime('now','+3 days'), ?)
            """, (uid, f"{i}@example.org", tag)).lastrowid
            if uid == 10:
                db.execute("""
                    INSERT INTO referral_paid_periods(payment_id,user_id,key_id,starts_at,ends_at)
                    VALUES (?, ?, ?, datetime('now','-1 day'), datetime('now','+3 days'))
                """, (str(i), uid, key))
        db.executemany("""
            INSERT INTO transactions(payment_id,user_id,amount_rub,status,payment_method)
            VALUES (?, ?, ?, 'paid', ?)
        """, [("a", 10, 200, "Balance"), ("b", 11, -50, "referral_payout"),
              ("c", 12, 300, "YooKassa"), ("d", 12, 500, "YooKassa")])
    stats = temp_db.get_referrals_analytics()
    assert stats["active_paid_referrals"] == stats["paying_referrals"] == 1
    assert stats["referrals_count"] == 3 and stats["active_referrals"] == 2
    assert stats["revenue_from_referrals"] == 800
    partner, = temp_db.get_top_referrers()
    assert partner["active_paid_count"] == partner["paying_count"] == 1
    web = admin.get("/analytics/referrals").text
    assert "800.00 ₽" in web and "Топ покупателей" not in web
    stats_nav = web.split("<h3>Статистики</h3>")[1].split("<h3>Экономика</h3>")[0]
    assert '/analytics/referrals' in stats_nav
    stats_mobile = web.split('<optgroup label="Статистики">')[1].split('</optgroup>')[0]
    assert 'value="/analytics/referrals" selected' in stats_mobile
