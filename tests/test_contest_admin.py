"""Exercise the actual admin routes and generated workbook against temporary SQLite."""

import io
import re
import time
import zipfile
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest

from shop_bot import contests


@pytest.fixture()
def admin(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert client.get("/contests/preview?id=1&label=1").status_code == 302
        with client.session_transaction() as session:
            session.update(logged_in=True, username="panel-operator")
        page = client.get("/contests")
        token = (
            re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
            .group(1)
            .decode()
        )

        def post(path, expected=200, **fields):
            response = client.post(
                "/contests" + path,
                data={"csrf_token": token, **fields},
                headers={"Accept": "application/json"},
            )
            assert response.status_code == expected, response.get_data(as_text=True)[
                :500
            ]
            if expected == 400:
                return
            data = response.get_json()
            assert data["ok"] is (expected == 200)
            if data["ok"]:
                assert client.get(data["target"]).status_code == 200
            return data

        yield client, post


def _contest(title, now, **overrides):
    data = {
        "title": title,
        "starts_at": now - 600,
        "ends_at": now - 120,
        "draw_at": now - 60,
        "prize_places": ["Телефон", "Мышь"],
        **overrides,
    }
    return contests.save(None, data, True, now=now - 600)


def _revision(cid):
    return contests.admin_state(cid)[1]["revision"]


@pytest.fixture()
def shared(temp_db):
    now = int(time.time())
    first = _contest("Зимний", now)
    second = _contest("Месячный", now)
    temp_db.register_user_if_not_exists(88001, "ticket-owner", None)
    temp_db.set_user_phone(88001, "+79001112233")
    contests.save_rules([{"scope": "all", "tickets": 4}], 2, 2)
    assert (
        contests.award(
            "pay-private", 88001, "new", 100, subscription_days=30, now=now - 300
        )
        == 4
    )
    return first, second


def _numbers(client, cid):
    response = client.get(
        f"/contests/tickets.xlsx?id={cid}&tickets_q=missing&tickets_status=won&tickets_page=42"
    )
    assert response.status_code == 200
    assert (
        response.mimetype
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert response.headers["Cache-Control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        assert [p for p in archive.namelist() if p.startswith("xl/worksheets/")] == [
            "xl/worksheets/sheet1.xml"
        ]
        for path in archive.namelist():
            assert not any(
                value in archive.read(path)
                for value in (b"ticket-owner", b"88001", b"79001112233", b"pay-private")
            )
        sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    rows = sheet.findall(".//{*}row")
    for idx, row in enumerate(rows, 1):
        assert len(row) == 1 and row[0].get("r") == f"A{idx}"
    assert "".join(rows[0].itertext()) == "Номер билета"
    return [int("".join(row.itertext())) for row in rows[1:]]


def test_admin_manages_ticket_status_and_bulk_actions(admin, shared):
    client, post = admin
    first, second = shared
    page = client.get(f"/contests?id={first}&tab=tickets").get_data(as_text=True)
    assert "Выгрузить билеты" in page and "Исключить из конкурса" in page
    assert "Удалить билет" not in page and "Статус ВСЕМ" not in page
    assert client.get("/contests/tickets.xlsx").status_code == 404
    assert _numbers(client, first) == [1, 2, 3, 4]
    global_page = client.get("/contests?section=all&all_q=pay-private").get_data(
        as_text=True
    )
    assert (
        "Удалить выбранные" in global_page
        and "Исключить из конкурса" not in global_page
    )
    assert "Зимний" in global_page and "Месячный" in global_page
    ids = [t["id"] for t in contests.list_tickets()["tickets"]]
    post(
        "/tickets",
        400,
        action="status",
        status="won",
        id=first,
        ticket_ids=ids,
        confirm=1,
    )
    post("/tickets", 400, action="delete", scope="all", ticket_ids=ids, confirm=1)
    post("/tickets", 422, action="delete", ticket_ids=ids)
    post("/tickets", 422, action="delete", confirm=1)
    post("/tickets", action="exclude", ticket_ids=ids[0], confirm=1, id=first)
    assert _numbers(client, first) == [2, 3, 4]
    assert _numbers(client, second) == [1, 2, 3, 4]
    post("/tickets", action="delete", ticket_ids=[ids[1], ids[3]], confirm=1)
    assert _numbers(client, first) == [3]
    assert _numbers(client, second) == [1, 3]
    assert contests.history(query="Удаление билета")["total"] == 2


def test_admin_contest_form_saves_host_rules(temp_db, admin, shared):
    client, post = admin
    cid = shared[0]
    temp_db.create_host("Alpha", "https://panel.test", "user", "pass", 1)
    temp_db.create_plan("Alpha", "Месяц", 1, 100.0)
    plan_id = temp_db.get_plans_for_host("Alpha")[0]["plan_id"]
    page = client.get("/contests?section=rules").get_data(as_text=True)
    assert "Все пакеты и тарифы" in page and "Пакет · Alpha" in page
    revision = contests.global_rules()["revision"]
    post(
        "/rules",
        block="new",
        revision=revision,
        rule_all=1,
        rule_all_tickets=2,
        rule_host_name="Alpha",
        rule_host_tickets=3,
        rule_plan_id=plan_id,
        rule_plan_tickets=0,
    )
    post("/rules", 422, block="gift", revision=revision, gift_tickets=5)
    for name, count in (("gift", 5), ("invite", 3), ("extend", 0)):
        post(
            "/rules",
            block=name,
            revision=contests.global_rules()["revision"],
            **{name + "_tickets": count},
        )
    rules = contests.global_rules()
    assert (
        rules["gift_tickets"],
        rules["invite_tickets"],
        rules["extend_tickets"],
    ) == (5, 3, 0)
    assert rules["hosts"][0]["tickets"] == 3
    assert rules["hosts"][0]["plans"][0]["tickets"] == 0
    page = client.get(f"/contests?id={cid}&tab=settings").get_data(as_text=True)
    assert "Какие билеты участвуют" in page and "rule_plan_tickets" not in page
    post(
        "",
        block="eligibility",
        id=cid,
        revision=_revision(cid),
        sources=["new", "extend"],
        plans=[plan_id],
    )
    post(
        "",
        block="description",
        id=cid,
        revision=_revision(cid),
        title="Новое название",
        winner_count=1,
    )
    item = contests.admin_state(cid)[1]
    assert item["sources"] == ["new", "extend"] and item["plans"] == [plan_id]
    assert item["prize_places"] == ["Телефон", "Мышь"]
    assert contests.export_tickets(cid) == [1, 2, 3, 4]
    assert contests.global_rules()["revision"] == rules["revision"]
    bad = post(
        "",
        422,
        block="schedule",
        id=cid,
        revision=_revision(cid),
        starts_at="2036-01-02T10:00",
        ends_at="2036-01-01T10:00",
    )
    assert bad["field"] == "ends_at" and _revision(cid) == item["revision"]


def test_admin_manual_draw_publishes_corrects_and_issues_each_prize(admin, shared):
    client, post = admin
    first, second = shared
    preview = f"/contests/preview?id={first}&label="
    assert client.get(preview + "999").status_code == 422
    assert client.get(preview + "1").get_json()["username"] == "ticket-owner"
    args = dict(id=first, place=1, label=1, action="record", revision=_revision(first))
    post("/results", 422, **args)
    post("/results", **args, confirm=1)
    post("/results", 422, **args, confirm=1)
    assert client.get(preview + "1").status_code == 422
    assert _numbers(client, second) == [2, 3, 4]
    post(
        "",
        422,
        block="prizes",
        id=first,
        revision=_revision(first),
        prize_places="Изменённый приз\nМышь",
    )
    post(
        "/results",
        id=first,
        place=2,
        label=2,
        action="record",
        revision=_revision(first),
        confirm=1,
    )
    assert _numbers(client, second) == [3, 4]
    post("/results", id=first, action="publish", revision=_revision(first), confirm=1)
    page = client.get(f"/contests?id={first}&tab=results").get_data(as_text=True)
    assert "Получателей: 1" in page and page.count("Отметить выдачу") == 2
    assert client.get(preview + "3").get_json()["ok"]
    correction = dict(
        id=first, action="correct", place=2, label=3, revision=_revision(first)
    )
    post("/results", 422, **correction, confirm=1, reason=" ")
    post("/results", 422, **correction, reason="Опечатка")
    post("/results", **correction, confirm=1, reason="Опечатка")
    assert _numbers(client, second) == [4]
    winners = contests.admin_state(first)[3]
    assert [w["ticket"] for w in winners] == [1, 3]
    post(
        "/results",
        id=first,
        action="issue",
        place=1,
        ticket_id=winners[0]["ticket_id"],
        confirm=1,
    )
    a, b = contests.admin_state(first)[3]
    assert a["issued_at"] and not b["issued_at"]
    history = client.get("/contests?section=history&history_q=Опечатка").get_data(
        as_text=True
    )
    assert "panel-operator" in history and "Опечатка" in history


def test_admin_pause_and_refund_require_explicit_actions(admin, shared):
    client, post = admin
    first, second = shared
    for path in ("/tickets", "/rules", "/results", "/refund", "/lifecycle"):
        assert client.post("/contests" + path).status_code == 400
    post("/switch", enabled=0)
    post(
        "/results",
        422,
        id=first,
        action="record",
        place=1,
        label=1,
        confirm=1,
        revision=_revision(first),
    )
    post("/tickets", 422, action="delete", confirm=1, ticket_ids=1)
    # A panel username must not make a manual refund a system event.
    with client.session_transaction() as session:
        session["username"] = "system"
    post("/refund", 422, payment_id="pay-private", confirm=1)
    assert _numbers(client, second) == [1, 2, 3, 4]
    post("/switch", enabled=1)
    post("/refund", 422, payment_id="unknown", confirm=1)
    post("/refund", 422, payment_id="pay-private")
    post("/refund", payment_id="pay-private", confirm=1)
    assert _numbers(client, first) == _numbers(client, second) == []


def test_admin_catalog_filters_drafts_and_archive(admin):
    client, post = admin
    for index in range(11):
        post(
            "",
            block="create",
            title=f"Сезон {index}",
            starts_at="2036-01-01T10:00",
            ends_at="2036-01-02T10:00",
        )
    catalog = client.get("/contests?catalog_status=off").get_data(as_text=True)
    assert "catalog_page=2" in catalog
    assert "Сезон 0" in client.get("/contests?catalog_page=2").get_data(as_text=True)
    assert "Сбросить фильтры" in client.get("/contests?catalog_q=пусто").get_data(
        as_text=True
    )
    cid = contests.admin_state()[1]["id"]
    for action in ("resume", "pause", "cancel", "archive"):
        post("/lifecycle", id=cid, action=action, revision=_revision(cid), confirm=1)
    assert contests.admin_state(cid)[1]["archived"]
    assert (
        client.get("/contests?catalog_status=archived&tab=settings").status_code == 200
    )
    assert client.get("/contests?id=0").status_code == 404
