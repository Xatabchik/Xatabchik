import json
import sqlite3

from conftest import insert_user, temp_db  # noqa: F401


def _key(db_path, user_id, host_name, plan_id, *, days=10):
    description = json.dumps({"plan_id": plan_id})
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """INSERT INTO vpn_keys
               (user_id, host_name, email, key_email, subscription_url, expire_at, description)
               VALUES (?, ?, ?, ?, 'vless://sub', datetime('now', ?), ?)""",
            (
                user_id,
                host_name,
                f"{user_id}-{host_name}@example.com",
                f"{user_id}-{host_name}@example.com",
                f"+{days} days",
                description,
            ),
        )
        conn.commit()


def test_broadcast_audience_filters(temp_db):
    from shop_bot.data_manager import database

    insert_user(database.DB_FILE, telegram_id=31001, username="poor", total_spent=100)
    insert_user(database.DB_FILE, telegram_id=31002, username="rich", total_spent=2500)
    insert_user(database.DB_FILE, telegram_id=31003, username="active", total_spent=2500)
    insert_user(
        database.DB_FILE,
        telegram_id=999000000310,
        username="email_only",
        auth_email="only@example.com",
        total_spent=9000,
    )
    database.create_host("Alpha", "https://panel.test", "user", "pass", 1)
    database.create_host("Beta", "https://panel.test", "user", "pass", 1)
    database.create_plan("Alpha", "Alpha месяц", 1, 100.0)
    database.create_plan("Beta", "Beta месяц", 1, 200.0)
    alpha_plan = database.get_plans_for_host("Alpha")[0]["plan_id"]
    beta_plan = database.get_plans_for_host("Beta")[0]["plan_id"]
    _key(database.DB_FILE, 31003, "Alpha", alpha_plan)

    everyone = database.create_broadcast_campaign(
        "all", "<b>hi</b>", 72, "all", no_repeat=True
    )
    recipients = database.get_pending_broadcast_recipients(everyone, 72)
    assert 31001 in recipients
    assert 31002 in recipients
    assert 31003 in recipients
    assert 999000000310 in recipients

    database.record_broadcast_sends(everyone, [31001])
    pending = database.get_pending_broadcast_recipients(everyone, 72)
    assert 31001 not in pending
    assert 31002 in pending

    rich = database.create_broadcast_campaign(
        "rich",
        "<b>hi</b>",
        72,
        "all",
        spend_compare="gt",
        spend_amount=1000,
    )
    rich_ids = database.get_pending_broadcast_recipients(rich, 72)
    assert 31002 in rich_ids
    assert 31003 in rich_ids
    assert 31001 not in rich_ids

    modest = database.create_broadcast_campaign(
        "modest",
        "<b>hi</b>",
        72,
        "all",
        spend_compare="lt",
        spend_amount=1000,
    )
    modest_ids = database.get_pending_broadcast_recipients(modest, 72)
    assert 31001 in modest_ids
    assert 31002 not in modest_ids

    hosted = database.create_broadcast_campaign(
        "alpha",
        "<b>hi</b>",
        72,
        "all",
        filter_hosts=["Alpha"],
    )
    hosted_ids = database.get_pending_broadcast_recipients(hosted, 72)
    assert hosted_ids == [31003]

    planned = database.create_broadcast_campaign(
        "beta-plan",
        "<b>hi</b>",
        72,
        "all",
        filter_plans=[beta_plan],
    )
    assert database.get_pending_broadcast_recipients(planned, 72) == []
    _key(database.DB_FILE, 31002, "Beta", beta_plan)
    assert database.get_pending_broadcast_recipients(planned, 72) == [31002]

    inactive = database.create_broadcast_campaign("inactive", "<b>hi</b>", 72, "inactive")
    inactive_ids = database.get_pending_broadcast_recipients(inactive, 72)
    assert 31001 in inactive_ids
    assert 31003 not in inactive_ids


def test_completed_once_campaign_is_not_sent_again(temp_db):
    from shop_bot.data_manager import database

    insert_user(database.DB_FILE, telegram_id=32001, username="once_user")
    campaign_id = database.create_broadcast_campaign("once", "<b>hi</b>", 72, "all")
    with sqlite3.connect(database.DB_FILE) as conn:
        conn.execute(
            """UPDATE broadcast_campaigns
               SET schedule_mode='once', status='completed', target_mode='all', target_segment='none'
               WHERE id=?""",
            (campaign_id,),
        )
        conn.commit()
    campaign = database.get_broadcast_campaign(campaign_id)
    assert database.broadcast_campaign_finished(campaign) is True
    assert database.get_pending_broadcast_recipients(campaign_id, 72) == []


def test_admin_broadcast_form_shows_targeting(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app
    from unittest.mock import Mock

    database = temp_db
    database.create_host("Alpha", "https://panel.test", "user", "pass", 1)
    database.create_plan("Alpha", "Alpha месяц", 1, 100.0)
    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["logged_in"] = True
        page = client.get("/analytics/broadcasts")
        assert page.status_code == 200
        assert "Создать рассылку".encode() in page.data
        assert b'name="text_html"' not in page.data
        page = client.get("/analytics/broadcasts?view=new")
        assert page.status_code == 200
        assert "Всем пользователям".encode() in page.data
        assert "Без повторов".encode() in page.data
        assert "Потратили больше".encode() in page.data
        assert "Потратили меньше".encode() in page.data
        assert b"Alpha" in page.data
        assert "Alpha месяц".encode() in page.data
        assert "сообщение уходит и на неё".encode() in page.data
        assert "уведомлениях кабинета".encode() in page.data
