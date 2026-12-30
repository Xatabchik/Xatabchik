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
    return contests.save(None, data, True, now=data["starts_at"])


def _labels(payload):
    return [item["label"] for item in payload["tickets"]]


def _claim(client, ticket_id, phone="89001112233"):
    return client.post(
        "/api/site/contest/claim",
        json={"ticket_id": ticket_id, "phone": phone},
        headers={"X-Site-Action": "contest-claim"},
    )


def test_site_contest_requires_session_and_is_shown_in_mini_app(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    site = _site()
    assert site.get("/api/site/contest").status_code == 401
    assert _claim(site, 1).status_code == 401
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
    assert 'id="site-contest-refresh"' in cabinet.text
    assert 'id="site-contest-phone-form"' not in cabinet.text
    assert "body.website-cabinet #contest-page,\nbody.website-cabinet .site-cabinet-page" not in site.get("/static/css/site.css").text

    from shop_bot.webapp.handlers import app as mini_app

    _open_contest()
    expected = site.get("/api/site/contest").json()
    assert expected["contest"]["title"]
    temp_db.update_setting("webapp_enabled", "true")
    mini = TestClient(mini_app)
    mini.cookies.set("auth_token", issue_auth_token(OWNER))
    page = mini.get("/")
    assert page.status_code == 200
    assert 'id="contest-page"' in page.text
    assert 'id="nav-contest"' in page.text
    assert "miniapp-cabinet" in page.text
    response = mini.get("/api/site/contest")
    assert response.json() == expected
    assert "no-store" in response.headers["cache-control"]
    assert mini.get("/api/site/contest?view=visibility").json() == {"ok": True, "hidden": False}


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
        for view in ("contest", "visibility", "list", "archive", "tickets", "active", "wins", "ticket"):
            assert client.get(f"/api/site/contest?view={view}&ticket_id=1").json() == {
                "ok": True, "contest": None, "hidden": True,
            }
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
    response = site.get(f"/api/site/contest?user_id={OTHER}")
    assert "no-store" in response.headers["cache-control"]
    payload = response.json()
    contest = payload["contest"]
    assert payload["ok"] is True
    assert contest["title"] == "Розыгрыш <b>сайта</b>"
    assert contest["description"] == "Условия <script>alert(1)</script>"
    assert contest["ticket_count"] == 1
    assert contest["draw_at"].endswith(" МСК")
    assert _labels(payload) == [1]
    assert payload["wins"] == []
    assert payload["tickets"][0]["status"] == "Участвует"
    for private in ("user_id", "payment_id", "phone", "pay-owner", "contest-other", "participant_count", "winners"):
        assert private not in str(payload)
    assert site.get("/api/site/contest?view=ticket&ticket_id=2").json() == {"ok": True, "contest": None}
    assert site.get("/api/site/contest?view=ticket").status_code == 400
    assert site.get("/api/site/contest?view=ticket&ticket_id=99999999999999999999").status_code == 422
    assert site.get("/api/site/contest?view=invalid").status_code == 422
    assert _claim(site, 1).status_code == 404
    assert temp_db.get_user_phone(OWNER) == ""

    _login(site, OTHER)
    other = site.get("/api/site/contest").json()
    assert _labels(other) == [2]
    assert other["contest"]["ticket_count"] == 1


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
    first = site.get("/api/site/contest").json()
    second = site.get("/api/site/contest?page=1").json()
    assert first["contest"]["ticket_count"] == 5
    assert first["pages"] == 2
    assert first["page"] == 0
    assert _labels(first) == [1, 2, 3, 4]
    assert second["page"] == 1
    assert _labels(second) == [5]
    assert second["contest"]["ticket_count"] == 5


def test_site_shared_tickets_catalog_and_deep_links(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER)
    ids = [_open_contest(title=f"Конкурс {i}") for i in range(9)]
    for i in range(9):
        contests.award(f"pay-{i}", OWNER, "new", 100, subscription_days=30)
    site = _site()
    _login(site, OWNER)
    first = site.get("/api/site/contest?view=list").json()
    last = site.get("/api/site/contest?view=list&page=100").json()
    assert (first["pages"], last["page"]) == (2, 1)
    items = first["contests"] + last["contests"]
    assert {c["id"] for c in items} == set(ids)
    assert all(c["ticket_count"] == 9 for c in items)
    detail = site.get(f"/api/site/contest?contest_id={ids[2]}").json()
    assert detail["contest"]["title"] == "Конкурс 2"
    assert detail["contest"]["rule_lines"]
    for view in ("tickets", "active"):
        page1 = site.get(f"/api/site/contest?view={view}").json()
        page2 = site.get(f"/api/site/contest?view={view}&page=1").json()
        assert _labels(page1) + _labels(page2) == list(range(1, 10))
    ticket_id = detail["tickets"][0]["id"]
    single = site.get(f"/api/site/contest?view=ticket&ticket_id={ticket_id}").json()
    assert {c["id"] for c in single["tickets"][0]["contests"]} == set(ids)
    assert "needs_phone" not in single
    assert site.get("/api/site/contest?contest_id=999").json() == {"ok": True, "contest": None}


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


def test_site_contest_published_results_and_contact_are_per_ticket(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    insert_user(temp_db.DB_FILE, telegram_id=OTHER, username="contest-other")
    now = int(time.time())
    current = _open_contest(starts_at=now - 300)
    contest_id = _open_contest(
        prize_places=["Книга <i>1</i>", "Подписка", "Наушники"],
        starts_at=now - 300,
        ends_at=now - 60,
        draw_at=now - 30,
    )
    for i, owner in enumerate((OWNER, OWNER, OTHER, OWNER), 1):
        contests.award(f"pay-{i}", owner, "new", 100, subscription_days=30, now=now - 120)
    for place in (1, 2, 3):
        contests.record_winner(contest_id, place, place)
    site = _site()
    _login(site, OWNER)
    url = f"/api/site/contest?contest_id={contest_id}"
    ticket_url = "/api/site/contest?view=ticket&ticket_id=1"
    assert site.get(url).json()["contest"]["status"] == "waiting"
    assert site.get(url).json()["wins"] == []
    assert "needs_phone" not in site.get(ticket_url).json()
    assert _claim(site, 1).status_code == 404
    contests.publish_results(contest_id)
    contests.issue_prize(contest_id, 2, 2)
    result = site.get(url).json()
    assert result["contest"]["status"] == "drawn"
    assert result["contest"]["ticket_count"] == len(result["tickets"]) == 3
    assert _labels(result) == [1, 2, 4]
    lost = next(c for c in result["tickets"][-1]["contests"] if c["id"] == contest_id)
    assert lost["outcome"] == "Не выиграл здесь"
    assert [(w["label"], w["place"], w["issued"]) for w in result["wins"]] == [(1, 1, False), (2, 2, True)]
    assert result["wins"][0]["prize"] == "Книга <i>1</i>"
    assert "needs_phone" not in result
    assert site.get("/api/site/contest?view=wins").json()["wins"] == result["wins"]
    assert _labels(site.get("/api/site/contest?view=active").json()) == [4]
    ongoing = site.get(f"/api/site/contest?contest_id={current}").json()
    assert ongoing["wins"] == []
    assert ongoing["contest"]["ticket_count"] == 1 and _labels(ongoing) == [4]
    archive = site.get("/api/site/contest?view=archive").json()
    assert [c["id"] for c in archive["contests"]] == [contest_id]
    assert "needs_phone" not in site.get("/api/site/contest?view=ticket&ticket_id=2").json()
    assert site.get(ticket_url).json()["needs_phone"] is True
    for number in (2, 3, 4):
        assert _claim(site, number).status_code == 404
    assert _claim(site, 1, "123").status_code == 400
    assert site.post("/api/site/contest/claim", json={"ticket_id": 1, "phone": "89001112233"}).status_code == 403
    contests.set_ui_hidden(True)
    assert _claim(site, 1).status_code == 404
    contests.set_ui_hidden(False)
    temp_db.update_setting("phone_request_enabled", "false")
    assert _claim(site, 1).status_code == 403
    assert "needs_phone" not in site.get(ticket_url).json()
    temp_db.update_setting("phone_request_enabled", "true")
    assert temp_db.get_user_phone(OWNER) == ""
    assert _claim(site, 1).json() == {"ok": True}
    assert _claim(site, 1, "89001112244").json() == {"ok": True}
    assert temp_db.get_user_phone(OWNER) == "+79001112233"
    after = site.get(ticket_url).json()
    assert after["needs_phone"] is False and "79001112233" not in str(after)
    assert after["wins"][0]["issued"] is False
    links = {c["id"]: c for c in after["tickets"][0]["contests"]}
    assert links[current]["outcome"] == "Выиграл в другом конкурсе"
    assert links[contest_id]["outcome"] == "Выиграл · 1 место"
    contests.issue_prize(contest_id, 1, 1)
    issued = site.get(ticket_url).json()
    assert "needs_phone" not in issued and issued["wins"][0]["issued"] is True
    assert _claim(site, 1).status_code == 404
    _login(site, OTHER)
    other = site.get(url).json()
    assert [w["label"] for w in other["wins"]] == [3]
    assert "79001112233" not in str(other)
    assert _claim(site, 1).status_code == 404


def test_site_closed_contests_keep_prior_outcomes_and_archived_wins(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER)
    insert_user(temp_db.DB_FILE, telegram_id=OTHER)
    now = int(time.time())
    schedule = dict(starts_at=now - 600, ends_at=now - 300, draw_at=now - 240)
    first = _open_contest(title="Первый", **schedule)
    last = _open_contest(title="Второй", **schedule)
    for uid in (OWNER, OTHER):
        contests.award(f"pay-{uid}", uid, "new", 100, subscription_days=30, now=now - 500)
    contests.record_winner(first, 1, 2, now=now - 150)
    contests.publish_results(first, now=now - 140)
    contests.record_winner(last, 1, 1, now=now - 100)
    site = _site()
    _login(site, OWNER)
    url = f"/api/site/contest?contest_id={first}"
    previous = site.get(url).json()
    assert previous["wins"] == [] and previous["tickets"][0]["win"] is None
    assert "Выиграл" not in str(previous)
    contests.publish_results(last, now=now - 90)
    contests.issue_prize(last, 1, 1)
    contests.set_lifecycle(last, "archive")
    closed = site.get(url).json()
    assert closed["wins"] == []
    assert closed["tickets"][0]["status"] == previous["tickets"][0]["status"]
    links = {c["id"]: c for c in closed["tickets"][0]["contests"]}
    assert links[first]["outcome"] == "Не выиграл здесь"
    assert links[last]["outcome"] == "Выиграл · 1 место"
    assert site.get("/api/site/contest?view=list").json()["contests"] == []
    assert {c["id"] for c in site.get("/api/site/contest?view=archive").json()["contests"]} == {first, last}
    assert site.get("/api/site/contest?view=wins").json()["wins"][0]["issued"] is True
    assert site.get("/api/site/contest?view=active").json()["tickets"] == []


def test_site_phone_can_be_saved_and_changed(temp_db):
    insert_user(temp_db.DB_FILE, telegram_id=OWNER, username="contest-owner")
    _open_contest()
    site = _site()
    assert site.post("/api/site/phone", json={"phone": "89001112233"}).status_code == 401
    _login(site, OWNER)
    cabinet = site.get("/cabinet")
    assert 'id="site-settings-phone"' in cabinet.text
    assert 'id="site-settings-phone-form"' in cabinet.text
    assert "phone" not in str(site.get("/api/site/contest").json())
    bad = site.post("/api/site/phone", json={"phone": "123"})
    assert bad.status_code == 400
    saved = site.post("/api/site/phone", json={"phone": "8 900 111-22-33"})
    assert saved.status_code == 200
    assert saved.json() == {"ok": True, "phone": "+79001112233"}
    changed = site.post("/api/site/phone", json={"phone": "+7 901 000-00-00"})
    assert changed.json()["phone"] == "+79010000000"
    assert "79010000000" not in str(site.get("/api/site/contest").json())
    profile = site.post("/api/user/profile-info", json={})
    assert profile.json()["phone"] == "+79010000000"
    cleared = site.post("/api/site/phone", json={"clear": True})
    assert cleared.status_code == 200
    assert cleared.json() == {"ok": True, "phone": ""}
    assert "needs_phone" not in site.get("/api/site/contest").json()
    assert 'id="site-settings-phone-delete"' in cabinet.text

    temp_db.update_setting("phone_request_enabled", "false")
    assert "phone" not in str(site.get("/api/site/contest").json())
    assert site.get("/api/site/settings").json()["phone_request_enabled"] is False
    blocked = site.post("/api/site/phone", json={"phone": "89001112233"})
    assert blocked.status_code == 403
    assert temp_db.get_user_phone(OWNER) == ""
