"""Конкурс в кабинете сайта: условия, свои билеты и итоги без чужих данных."""
from __future__ import annotations

import time

from fastapi.testclient import TestClient

from conftest import insert_user, issue_auth_token, temp_db  # noqa: F401
from shop_bot import contests

OWNER = 77101
OTHER = 77102


def _site():
    from shop_bot.webapp.site import app

    return TestClient(app, base_url="https://shop.example")


def _login(client, user_id):
    client.cookies.set("auth_token", issue_auth_token(user_id))


def _open_contest(**overrides):
    now = int(time.time())
    data = {
        **contests.DEFAULTS,
        "title": "Розыгрыш <b>сайта</b>",
        "description": "Условия <script>alert(1)</script>",
        "prizes": "Месяц подписки",
        "starts_at": now - 60,
        "ends_at": now + 3600,
        "draw_at": now + 7200,
    }
    data.update(overrides)
    return contests.save(None, data, True)


def test_site_contest_requires_session_and_is_shown_in_mini_app(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    site = _site()
    assert site.get("/api/site/contest").status_code == 401
    _login(site, OWNER)
    cabinet = site.get("/cabinet")
    assert cabinet.status_code == 200
    assert 'id="contest-page"' in cabinet.text
    assert 'data-site-hash="contest"' in cabinet.text
    assert 'id="site-home-contest-ticket"' in cabinet.text
    assert 'id="site-home-contest-status"' not in cabinet.text
    assert "/static/img/contest-gift.png" in cabinet.text
    assert ">Билет<" not in cabinet.text
    assert ">Конкурс<" in cabinet.text
    assert site.get("/static/img/contest-gift.png").status_code == 200
    assert "Конкурсы" in cabinet.text
    assert cabinet.text.count("<h1>Конкурсы</h1>") == 1
    assert "body.website-cabinet #contest-page,\nbody.website-cabinet .site-cabinet-page" not in site.get("/static/css/site.css").text

    from shop_bot.webapp.handlers import app as mini_app

    temp_db.update_setting("webapp_enabled", "true")
    mini = TestClient(mini_app)
    mini.cookies.set("auth_token", issue_auth_token(OWNER))
    page = mini.get("/")
    assert page.status_code == 200
    assert 'id="contest-page"' in page.text
    assert 'id="nav-contest"' in page.text
    assert "miniapp-cabinet" in page.text
    assert mini.get("/api/site/contest").status_code == 200


def test_global_pause_hides_both_cabinets_without_changing_saved_visibility(temp_db):
    from shop_bot.webapp.handlers import app as mini_app

    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    _open_contest()
    temp_db.update_setting("webapp_enabled", "true")
    contests.set_module_enabled(False)
    assert not contests.buttons_hidden()
    for client, url in ((_site(), "/cabinet"), (TestClient(mini_app), "/")):
        _login(client, OWNER)
        page = client.get(url)
        assert page.status_code == 200
        assert 'id="contest-page"' not in page.text
        assert 'data-site-hash="contest"' not in page.text
        assert client.get("/api/site/contest").json() == {"ok": True, "contest": None, "hidden": True}
    contests.set_module_enabled(True)
    assert client.get("/api/site/contest").json()["contest"]["title"]


def test_site_contest_returns_own_tickets_and_hides_other_users(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    insert_user(temp_db.DB_FILE, telegram_id=OTHER, username="contest-other")
    _open_contest()
    now = int(time.time())
    assert contests.award("pay-owner", OWNER, "new", 100, subscription_days=30, now=now) == 1
    assert contests.award("pay-other", OTHER, "new", 100, subscription_days=30, now=now) == 1

    site = _site()
    _login(site, OWNER)
    payload = site.get("/api/site/contest").json()
    contest = payload["contest"]
    assert payload["ok"] is True
    assert contest["title"] == "Розыгрыш <b>сайта</b>"
    assert contest["description"] == "Условия <script>alert(1)</script>"
    assert contest["ticket_count"] == 1
    assert contest["tickets"] == [1]
    assert contest["winners"] == []
    assert contest["won_tickets"] == []
    assert "user_id" not in contest
    assert OTHER not in contest["tickets"]

    _login(site, OTHER)
    other = site.get("/api/site/contest").json()["contest"]
    assert other["tickets"] == [2]
    assert other["ticket_count"] == 1


def test_site_contest_pages_own_tickets(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    _open_contest()
    now = int(time.time())
    for index in range(5):
        assert contests.award(
            f"pay-owner-{index}",
            OWNER,
            "new",
            100,
            subscription_days=30,
            now=now,
        ) == 1

    site = _site()
    _login(site, OWNER)
    first = site.get("/api/site/contest").json()["contest"]
    second = site.get("/api/site/contest?page=1").json()["contest"]
    assert first["ticket_count"] == 5
    assert first["pages"] == 2
    assert first["page"] == 0
    assert first["tickets"] == [1, 2, 3, 4]
    assert second["page"] == 1
    assert second["tickets"] == [5]
    assert second["ticket_count"] == 5


def test_site_contest_empty_when_nothing_is_open(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    site = _site()
    _login(site, OWNER)
    assert site.get("/api/site/contest").json() == {"ok": True, "contest": None}


def test_site_contest_hidden_when_admin_turns_it_off(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    _open_contest()
    contests.set_ui_hidden(True)
    site = _site()
    _login(site, OWNER)
    cabinet = site.get("/cabinet")
    assert cabinet.status_code == 200
    assert "contest-ui-hidden" in cabinet.text
    assert 'id="nav-contest"' not in cabinet.text
    assert 'id="site-home-contest-ticket"' not in cabinet.text
    assert 'id="contest-page"' not in cabinet.text
    assert site.get("/api/site/contest").json() == {
        "ok": True,
        "contest": None,
        "hidden": True,
    }
    contests.set_ui_hidden(False)
    cabinet = site.get("/cabinet")
    assert 'id="nav-contest"' in cabinet.text
    assert 'id="site-home-contest-ticket"' in cabinet.text
    assert 'id="contest-page"' in cabinet.text
    assert site.get("/api/site/contest").json()["contest"]["title"]


def test_site_contest_marks_only_the_signed_in_winner(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    insert_user(temp_db.DB_FILE, telegram_id=OTHER, username="contest-other")
    now = int(time.time())
    contest_id = _open_contest(
        winner_count=1,
        starts_at=now - 60,
        ends_at=now + 20,
        draw_at=now + 30,
    )
    assert contests.award("pay-owner", OWNER, "new", 100, subscription_days=30, now=now) == 1
    assert contests.award("pay-other", OTHER, "new", 100, subscription_days=30, now=now) == 1
    assert contests.draw_due(now=now + 40) == contest_id

    site = _site()
    payloads = {}
    for user_id in (OWNER, OTHER):
        _login(site, user_id)
        payloads[user_id] = site.get("/api/site/contest").json()["contest"]
        assert payloads[user_id]["status"] == "drawn"
        assert "user_id" not in payloads[user_id]

    winners = [user_id for user_id, contest in payloads.items() if contest["won_tickets"]]
    losers = [user_id for user_id, contest in payloads.items() if not contest["won_tickets"]]
    assert len(winners) == 1
    assert len(losers) == 1
    assert payloads[winners[0]]["won_tickets"] == payloads[winners[0]]["tickets"]
    assert payloads[losers[0]]["tickets"]
    assert payloads[losers[0]]["won_tickets"] == []
    assert payloads[winners[0]]["ticket_statuses"][str(payloads[winners[0]]["tickets"][0])] == "Выиграл"
    assert payloads[losers[0]]["ticket_statuses"][str(payloads[losers[0]]["tickets"][0])] == "Не участвует"


def test_site_phone_can_be_saved_and_changed(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    _open_contest()
    site = _site()
    assert site.post("/api/site/phone", json={"phone": "89001112233"}).status_code == 401
    _login(site, OWNER)
    cabinet = site.get("/cabinet")
    assert 'id="site-settings-phone"' in cabinet.text
    assert 'id="site-settings-phone-form"' in cabinet.text
    contest = site.get("/api/site/contest").json()["contest"]
    assert contest["needs_phone"] is True
    bad = site.post("/api/site/phone", json={"phone": "123"})
    assert bad.status_code == 400
    saved = site.post("/api/site/phone", json={"phone": "8 900 111-22-33"})
    assert saved.status_code == 200
    assert saved.json() == {"ok": True, "phone": "+79001112233"}
    changed = site.post("/api/site/phone", json={"phone": "+7 901 000-00-00"})
    assert changed.json()["phone"] == "+79010000000"
    contest = site.get("/api/site/contest").json()["contest"]
    assert contest["needs_phone"] is False
    assert contest["phone"] == "+79010000000"
    profile = site.post("/api/user/profile-info", json={})
    assert profile.json()["phone"] == "+79010000000"
    cleared = site.post("/api/site/phone", json={"clear": True})
    assert cleared.status_code == 200
    assert cleared.json() == {"ok": True, "phone": ""}
    assert site.get("/api/site/contest").json()["contest"]["needs_phone"] is True
    assert 'id="site-settings-phone-delete"' in cabinet.text

    temp_db.update_setting("phone_request_enabled", "false")
    contest = site.get("/api/site/contest").json()["contest"]
    assert contest["needs_phone"] is False
    assert contest["phone_request_enabled"] is False
    assert site.get("/api/site/settings").json()["phone_request_enabled"] is False
    blocked = site.post("/api/site/phone", json={"phone": "89001112233"})
    assert blocked.status_code == 403
    assert temp_db.get_user_phone(OWNER) == ""
