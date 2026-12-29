"""Изолированные сценарии: все внешние каналы заменены заглушками."""
import asyncio
import json
import re
import sqlite3
from unittest.mock import AsyncMock, Mock

import pytest

from conftest import insert_user


def _login():
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
    return client


def _token(page, field="csrf_token"):
    return re.search(fr'name="{field}" value="([^"]+)"', page.get_data(as_text=True)).group(1)


def test_last_paid_subscription_and_package_union(temp_db):
    db = temp_db
    for uid in range(11, 18):
        insert_user(db.DB_FILE, uid, is_banned=uid == 17)
    with sqlite3.connect(db.DB_FILE) as conn:
        for uid, host, plan, action, amount, status in [
            (11, "A", 1, "new", 10, "paid"),
            (11, "C", 3, "new", 0, "paid"),
            (11, "C", 3, "extend", 10, "failed"),
            (12, "B", 2, "extend", 11, "completed"),
            (12, "C", 3, "gift", 100, "paid"),
            (13, "A", 1, "new", 10, "success"),
            (13, "C", 3, "extend", 10, "succeeded"),
            (14, "A", 1, "new", 10, "paid"),
            (15, "A", 1, "traffic", 10, "paid"),
            (17, "A", 1, "new", 10, "paid"),
        ]:
            conn.execute(
                """INSERT INTO transactions (payment_id,user_id,status,amount_rub,metadata)
                   VALUES (lower(hex(randomblob(12))),?,?,?,?)""",
                (uid, status, amount, json.dumps(dict(host_name=host, plan_id=plan, action=action))),
            )
        for uid, host, plan, days in [(14, "A", 1, "+1"), (14, "B", 2, "+1"), (16, "A", 1, "-1")]:
            conn.execute(
                """INSERT INTO vpn_keys(user_id,host_name,description,expire_at)
                   VALUES (?,?,?,datetime('now',?))""",
                (uid, host, json.dumps({"plan_id": plan}), days + " days"),
            )
    inactive = db.create_broadcast_campaign("Ушли", "Текст", filter_hosts=["A"], filter_plans=[2])
    assert db.get_pending_broadcast_recipients(inactive, 72) == [11, 12]
    for host, plans in [(["A"], [2]), (["B"], [1]), (["С"], [2]), (["A"], [3])]:
        cid = db.create_broadcast_campaign("Все", "Текст", target_segment="all", filter_hosts=host, filter_plans=plans)
        assert db.get_pending_broadcast_recipients(cid, 72) == [14]


def test_draft_preview_stale_replay_completed(temp_db, monkeypatch):
    from shop_bot.data_manager import scheduler

    db = temp_db
    bot = AsyncMock()
    send = Mock(return_value=True)
    mail = Mock(return_value=True)
    monkeypatch.setattr("shop_bot.webhook_server.app._send_bot_message_now", send)
    monkeypatch.setattr("shop_bot.broadcast_delivery.send_broadcast_email", mail)
    monkeypatch.setattr(scheduler, "send_broadcast_email", mail)
    insert_user(db.DB_FILE, 31, auth_email="user@example.org")
    insert_user(db.DB_FILE, 32, is_unreachable=1)
    insert_user(db.DB_FILE, 33, is_banned=1)
    client = _login()
    base = "/promotion/broadcasts"
    csrf = _token(client.get(base))
    page = client.post(base + "/create", data={
        "csrf_token": csrf, "name": "Разовая", "text_html": "<b>Новости</b><script>alert(1)</script>",
        "schedule_mode": "once", "target_segment": "all",
    }, follow_redirects=True)
    assert page.request.path == "/promotion"
    assert b"user@example.org" not in page.data
    assert b"<script>alert(1)" not in page.data
    assert "Аудитория сейчас: 1" in page.get_data(as_text=True)
    campaign, = db.get_broadcast_campaigns()
    cid = campaign["id"]
    assert campaign["status"] == "draft" and not campaign["is_active"]
    preview = db.broadcast_preview(campaign)
    assert (preview["both"], preview["telegram"], preview["email"]) == (1, 1, 1)
    asyncio.run(scheduler.check_broadcast_campaigns(bot))
    url = f"{base}/{cid}/send-now"
    client.post(url, data={"csrf_token": csrf})
    insert_user(db.DB_FILE, 34)
    client.post(url, data={"csrf_token": csrf, "preview": _token(page, "preview")})
    assert not db.get_broadcast_runs(cid)
    assert not db.list_cabinet_notifications(31)
    assert not send.called and not mail.called and not bot.send_message.called
    page = client.get(f"{base}?view=preview&campaign_id={cid}")
    payload = {"csrf_token": csrf, "preview": _token(page, "preview")}
    for _ in range(2):
        client.post(url, data=payload)
    assert [c.args[0] for c in send.call_args_list] == [31, 34]
    assert mail.call_count == 1
    assert len(db.get_broadcast_runs(cid)) == 1
    assert db.broadcast_campaign_finished(db.get_broadcast_campaign(cid))
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.execute("UPDATE broadcast_campaigns SET is_active=1 WHERE id=?", (cid,))
    assert db.toggle_broadcast_campaign(cid) is False
    asyncio.run(scheduler.check_broadcast_campaigns(bot))
    assert not bot.send_message.called
    page = client.get(base)
    assert "Завершена" in page.get_data(as_text=True)
    assert b"view=preview" not in page.data


def test_scheduler_requires_confirmed_enable_and_counts_attempts(temp_db, monkeypatch):
    from shop_bot.data_manager import scheduler

    db = temp_db
    insert_user(db.DB_FILE, 41, auth_email="both@example.org")
    insert_user(db.DB_FILE, 42, is_unreachable=1, auth_email="email@example.org")
    insert_user(db.DB_FILE, 43)
    bot = AsyncMock()
    bot.send_message.side_effect = [RuntimeError("offline"), None]
    monkeypatch.setattr(scheduler, "send_broadcast_email", lambda user, *_: user["telegram_id"] == 41)
    monkeypatch.setattr(scheduler, "store_broadcast_notification", lambda uid, *_: uid == 43)
    cid = db.create_broadcast_campaign("По расписанию", "Текст", draft=True, no_repeat=True)
    client = _login()
    base = "/analytics/broadcasts"
    page = client.get(f"{base}?view=preview&campaign_id={cid}")
    url = f"{base}/{cid}/toggle"
    data = {"csrf_token": _token(page), "action": "enable"}
    client.post(url, data=data)
    assert not db.get_broadcast_campaign(cid)["is_active"]
    client.post(url, data={**data, "preview": _token(page, "preview")})
    assert db.get_broadcast_campaign(cid)["is_active"]
    for _ in range(2):
        asyncio.run(scheduler.check_broadcast_campaigns(bot))
    run, = db.get_broadcast_runs(cid)
    assert (run["source"], run["processed"], run["sent"]) == ("scheduled", 3, 2)
    assert (run["email"], run["email_attempts"]) == (1, 2)
    assert (run["telegram"], run["telegram_attempts"]) == (1, 2)
    assert (run["cabinet"], run["cabinet_attempts"]) == (1, 3)
    assert db.get_pending_broadcast_recipients(cid, 72) == [42]
    assert db.get_broadcast_stats(cid)["total_sends"] == 2
    client.post(url, data={**data, "action": "pause"})
    assert db.broadcast_campaign_state(db.get_broadcast_campaign(cid)) == "paused"


def test_claim_prevents_concurrent_delivery_and_crash_replay(temp_db):
    db = temp_db
    insert_user(db.DB_FILE, 51)
    cid = db.create_broadcast_campaign("Тест", "Текст")
    token = db.broadcast_preview(db.get_broadcast_campaign(cid))["fingerprint"]
    run_id, _, _ = db.start_broadcast_run(cid, source="manual", preview=token)
    with pytest.raises(ValueError):
        db.start_broadcast_run(cid, source="scheduled")
    assert not db.delete_broadcast_campaign(cid)
    assert not db.update_broadcast_campaign(cid, name="Проверка", text_html="Новости", interval_hours=24)
    db.reserve_broadcast_delivery(run_id, 51)
    with pytest.raises(RuntimeError):
        db.reserve_broadcast_delivery(run_id, 51)
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.execute("UPDATE broadcast_dispatch_runs SET heartbeat_at=datetime('now','-2 hours')")
    db.recover_broadcast_runs()
    assert db.get_broadcast_runs(cid)[0]["status"] == "interrupted"
    assert not db.get_broadcast_campaign(cid)["is_active"]
    assert not db.get_pending_broadcast_recipients(cid, 72)
    assert db.get_broadcast_stats(cid)["total_sends"] == 0
    assert db.delete_broadcast_campaign(cid)
    assert not db.get_broadcast_runs(cid)


def test_legacy_runs_preserved_and_changed_segments_need_review(temp_db):
    db = temp_db
    insert_user(db.DB_FILE, 61)
    insert_user(db.DB_FILE, 62)
    with sqlite3.connect(db.DB_FILE) as conn:
        # Имитируем установку до обновления, в том числе занятые имена индексов.
        conn.executescript("""
            DROP TABLE broadcast_dispatch_deliveries;
            DROP TABLE broadcast_dispatch_runs;
            ALTER TABLE broadcast_campaigns DROP COLUMN dispatch_targeting_v2;
            CREATE TABLE broadcast_runs (
                id INTEGER PRIMARY KEY, campaign_id INTEGER, started_at TIMESTAMP, completed_at TIMESTAMP,
                status TEXT, audience_snapshot TEXT, sent_count INTEGER, failed_count INTEGER, unreachable_count INTEGER
            );
            CREATE INDEX idx_broadcast_runs_campaign ON broadcast_runs(campaign_id);
            ALTER TABLE broadcast_sends ADD COLUMN run_id INTEGER REFERENCES broadcast_runs(id);
            ALTER TABLE broadcast_sends ADD COLUMN status TEXT DEFAULT 'sent';
            ALTER TABLE broadcast_sends ADD COLUMN error_code TEXT;
            ALTER TABLE broadcast_sends ADD COLUMN error_message TEXT;
            INSERT INTO broadcast_campaigns(id,name,text_html,target_segment,filter_hosts,filter_plans,no_repeat)
                VALUES (1,'Прошлые','Текст','inactive','["A"]',NULL,1),
                       (2,'Пакет и тариф','Текст','all','["B"]','[1]',1),
                       (3,'Обычная','Текст','all',NULL,NULL,1);
            INSERT INTO broadcast_runs VALUES(1,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,'completed','{}',1,0,0);
            INSERT INTO broadcast_sends(campaign_id,user_id,run_id,status) VALUES(1,61,1,'sent');
            INSERT INTO transactions (payment_id,user_id,status,amount_rub,metadata)
                VALUES ('old',61,'paid',10,'{"action":"new","host_name":"A"}'),
                       ('fresh',62,'paid',10,'{"action":"new","host_name":"A"}');
        """)
        legacy = conn.execute("SELECT * FROM broadcast_runs").fetchall()
        old_sends = conn.execute("SELECT * FROM broadcast_sends").fetchall()
    db.run_migration()
    db.run_migration()
    for cid in (1, 2):
        assert db.broadcast_campaign_state(db.get_broadcast_campaign(cid)) == "review"
        assert db.start_broadcast_run(cid, source="scheduled") is None
    assert db.broadcast_campaign_state(db.get_broadcast_campaign(3)) == "active"
    assert not db.get_broadcast_runs(1)
    assert db.legacy_broadcast_runs(1)[0]["sent_count"] == 1
    assert db.broadcast_preview(db.get_broadcast_campaign(3), with_overlap=True)["recent_other"] == 1
    assert "Прежние запуски" in _login().get(
        "/analytics/broadcasts?view=history&campaign_id=1"
    ).get_data(as_text=True)
    snapshot = db.broadcast_preview(db.get_broadcast_campaign(1))
    assert list(snapshot["recipients"]) == [62]
    assert db.toggle_broadcast_campaign(1, enable=True, preview=snapshot["fingerprint"])
    run_id, _, _ = db.start_broadcast_run(1, source="scheduled")
    db.reserve_broadcast_delivery(run_id, 62)
    db.record_broadcast_delivery(run_id, 62, telegram=True, email=None, cabinet=True)
    db.finish_broadcast_run(run_id)
    assert db.get_broadcast_runs(1)[0]["sent"] == 1
    assert db.broadcast_campaign_summaries()[1]["total_sends"] == 2
    assert db.get_pending_broadcast_recipients(1, 72) == []
    with sqlite3.connect(db.DB_FILE) as conn:
        assert conn.execute("SELECT * FROM broadcast_runs").fetchall() == legacy
        assert conn.execute("SELECT * FROM broadcast_sends WHERE run_id=1").fetchall() == old_sends


def test_preview_only_counts_distinct_overlaps_without_contacts(temp_db):
    db = temp_db
    users = [753222801, 753222802, 753222803, 753222804]
    for n, uid in enumerate(users):
        insert_user(db.DB_FILE, uid, total_spent=n * 100, auth_email=f"secret-{uid}@example.org")
    cid = db.create_broadcast_campaign("Проверяемая", "Текст", no_repeat=True)
    db.record_broadcast_sends(cid, [users[3]])
    first = db.create_broadcast_campaign("Первая", "Текст", no_repeat=True)
    db.record_broadcast_sends(first, [users[2]])
    db.create_broadcast_campaign("Вторая", "Текст", spend_compare="gt", spend_amount=50)
    db.create_broadcast_campaign("Черновая", "Текст", draft=True)
    paused = db.create_broadcast_campaign("Приостановленная", "Текст")
    db.toggle_broadcast_campaign(paused)
    done = db.create_broadcast_campaign("Завершённая", "Текст", schedule_mode="once")
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.execute("UPDATE broadcast_campaigns SET status='completed' WHERE id=?", (done,))

    campaign = db.get_broadcast_campaign(cid)
    normal = db.broadcast_preview(campaign)
    assert "overlap_campaigns" not in normal
    preview = db.broadcast_preview(campaign, with_overlap=True)
    assert preview["fingerprint"] == normal["fingerprint"]
    assert preview["overlap_unique"] == 3
    assert preview["overlap_campaigns"] == [{"name": "Вторая", "count": 2}, {"name": "Первая", "count": 2}]
    page = _login().get(f"/analytics/broadcasts?view=preview&campaign_id={cid}").get_data(as_text=True)
    assert "Общих получателей: 3" in page and "Первая: 2" in page and "Вторая: 2" in page
    assert "secret-" not in page and all(str(uid) not in page for uid in users)
    assert db.get_pending_broadcast_recipients(cid, 72) == users[:3]
    assert not db.get_broadcast_runs(cid)
