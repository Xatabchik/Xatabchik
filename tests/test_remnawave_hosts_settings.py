"""Глобальные настройки Remnawave + каталог сквадов и галочки на хостах."""
from conftest import temp_db  # noqa: F401


def _client(monkeypatch, temp_db):
    from shop_bot.webhook_server import app as wh_mod

    class _FakeBot:
        def get_status(self):
            return {"is_running": False}

        def get_bot_instance(self):
            return None

        def get_loop(self):
            return None

    flask_app = wh_mod.create_webhook_app(_FakeBot())
    flask_app.config["WTF_CSRF_ENABLED"] = False
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess["logged_in"] = True
    return client, wh_mod


def test_remnawave_settings_sync_to_hosts(temp_db, monkeypatch):
    database = temp_db
    database.create_host("alpha", "https://old.example", "", "", 0, subscription_url="https://old-sub")
    database.update_host_remnawave_settings(
        "alpha",
        remnawave_base_url="https://old.example",
        remnawave_api_token="old-token",
    )
    client, _ = _client(monkeypatch, temp_db)

    resp = client.post(
        "/settings/remnawave",
        data={
            "remnawave_base_url": "https://panel.example",
            "remnawave_api_token": "new-token",
            "remnawave_subscription_url": "https://sub.example",
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    assert database.get_setting("remnawave_base_url") == "https://panel.example"
    assert database.get_setting("remnawave_api_token") == "new-token"
    assert database.get_setting("remnawave_subscription_url") == "https://sub.example"

    host = next(h for h in database.get_all_hosts() if h["host_name"] == "alpha")
    assert host.get("remnawave_base_url") == "https://panel.example"
    assert host.get("remnawave_api_token") == "new-token"
    assert host.get("subscription_url") == "https://sub.example"


def test_remnawave_token_empty_keeps_existing(temp_db, monkeypatch):
    database = temp_db
    database.update_setting("remnawave_api_token", "keep-me")
    database.update_setting("remnawave_base_url", "https://panel.example")
    client, _ = _client(monkeypatch, temp_db)

    resp = client.post(
        "/settings/remnawave",
        data={
            "remnawave_base_url": "https://panel.example",
            "remnawave_api_token": "",
            "remnawave_subscription_url": "",
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    assert database.get_setting("remnawave_api_token") == "keep-me"


def test_squad_catalog_and_host_checkbox_selection(temp_db, monkeypatch):
    database = temp_db
    database.create_host("beta", "https://panel.example", "", "", 0)
    database.update_setting("remnawave_base_url", "https://panel.example")
    database.update_setting("remnawave_api_token", "tok")

    base_id = database.add_remnawave_squad("11111111-1111-1111-1111-111111111111", "base", "Base pool")
    lte_id = database.add_remnawave_squad("22222222-2222-2222-2222-222222222222", "lte", "LTE pool")
    assert base_id and lte_id

    client, _ = _client(monkeypatch, temp_db)
    resp = client.post(
        "/update-host-squad-selection",
        data={"host_name": "beta", "squad_ids": [str(base_id), str(lte_id)]},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)

    selected = set(database.get_host_selected_squad_catalog_ids("beta"))
    assert selected == {base_id, lte_id}
    host_squads = database.get_host_squads("beta")
    assert {s["squad_class"] for s in host_squads} == {"base", "lte"}
    host = next(h for h in database.get_all_hosts() if h["host_name"] == "beta")
    assert host.get("squad_uuid") == "11111111-1111-1111-1111-111111111111"

    # Uncheck LTE
    resp = client.post(
        "/update-host-squad-selection",
        data={"host_name": "beta", "squad_ids": [str(base_id)]},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    host_squads = database.get_host_squads("beta")
    assert len(host_squads) == 1
    assert host_squads[0]["squad_class"] == "base"


def test_add_host_inherits_global_remnawave(temp_db, monkeypatch):
    database = temp_db
    database.update_setting("remnawave_base_url", "https://panel.example")
    database.update_setting("remnawave_api_token", "tok")
    database.update_setting("remnawave_subscription_url", "https://sub.example")
    squad_id = database.add_remnawave_squad("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "base", "Main")
    client, _ = _client(monkeypatch, temp_db)

    resp = client.post(
        "/add-host",
        data={"host_name": "gamma", "squad_ids": [str(squad_id)]},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    host = next(h for h in database.get_all_hosts() if h["host_name"] == "gamma")
    assert host.get("remnawave_base_url") == "https://panel.example"
    assert host.get("remnawave_api_token") == "tok"
    assert host.get("subscription_url") == "https://sub.example"
    assert host.get("squad_uuid") == "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


def test_host_cards_keep_host_and_plan_actions_separate(temp_db, monkeypatch):
    from shop_bot.data_manager import device_catalog

    client, _ = _client(monkeypatch, temp_db)
    empty = client.get("/settings?tab=hosts").get_data(as_text=True)
    assert "Добавьте первый пакет" in empty and 'data-screen="create"' in empty
    assert 'data-screen="remnawave"' in empty and "Добавить пакет" in empty
    assert "Хосты и тарифы" not in empty and "Добавить хост" not in empty
    for host in ("Первый", "Дом & офис"):
        temp_db.create_host(host, "https://example.org", "", "", 0)
        device_catalog.set_host_settings(host, default_limit=3, enabled=True, max_total=5)
        temp_db.create_plan(host, "Квартал", 3, 399.50)
    plan = temp_db.get_plans_for_host("Дом & офис")[0]
    pid = plan["plan_id"]
    temp_db.set_plan_active(pid, False)
    temp_db.add_host_squad("Дом & офис", "lte", "lte", "Белые списки")
    temp_db.set_host_lte_default_limit_bytes("Дом & офис", 20 * 1024**3)
    for scope in [dict(host_name="Дом & офис"), dict(plan_id=pid)]:
        device_catalog.create_package(**scope, devices=1, price=120)
    html = client.get("/settings?tab=hosts").get_data(as_text=True)
    assert 'data-choose="Дом &amp; офис"' in html and 'data-host-select' in html
    card = html.split('data-host="Дом &amp; офис"', 1)[1].split("</article>", 1)[0]
    assert "Скрыт" in card and "399.50 ₽" in card and "20 ГБ (пакет)" in card and "3 устр. (пакет)" in card
    assert "Белые списки" in card and "Белые списки-пул" not in card
    for pane in ("plans", "devices", "lte", "settings", f"edit-{pid}", f"packages-{pid}", "new"):
        assert f'data-open="{pane}"' in card and card.count(f'data-pane="{pane}"') == 1
    devices = card.split('data-pane="devices"', 1)[1].split('data-pane="lte"', 1)[0]
    assert 'name="host_name" value="Дом &amp; офис"' in devices and 'name="plan_id"' not in devices
    assert "Синхронизировать лимиты ключей" in devices
    assert 'value="120"' in devices and 'value="120.0"' not in devices
    packages = card.split(f'data-pane="packages-{pid}"', 1)[1]
    assert f'name="plan_id" value="{pid}"' in packages and 'name="host_name"' not in packages
    assert 'name="pool" value="main"' in packages and 'name="pool" value="lte"' in packages
    response = client.post("/add-traffic-package", data=dict(plan_id=pid, size_gb=7, price=60, pool="lte"))
    assert response.status_code in (302, 303)
    with client.session_transaction() as session:
        assert ("success", "Пакет трафика добавлен.") in session["_flashes"]
    result = client.get(response.location).get_data(as_text=True)
    assert 'value="60"' in result


def test_edit_daily_plan_does_not_require_or_substitute_months(temp_db, monkeypatch):
    client, _ = _client(monkeypatch, temp_db)
    temp_db.create_host("Test", "https://example.org", "", "", 0)
    temp_db.create_plan("Test", "Неделя", None, 99, duration_days=7)
    pid = temp_db.get_all_plans()[0]["plan_id"]
    html = client.get("/settings?tab=hosts").get_data(as_text=True)
    editor = html.split(f'data-pane="edit-{pid}"', 1)[1].split("</form>", 1)[0]
    assert 'name="duration_days" value="7"' in editor and 'name="months"' not in editor
    assert 'name="price" value="99"' in editor
    fields = dict(plan_name="Десять дней", duration_days="10", price="130.50")
    client.post(f"/update-plan/{pid}", data=fields)
    updated = temp_db.get_plan_by_id(pid)
    assert (updated["duration_days"], updated["months"], updated["price"]) == (10, None, 130.5)
    for invalid in ({"duration_days": "0"}, {"months": "3"}):
        client.post(f"/update-plan/{pid}", data={**fields, **invalid, "price": "1"})
        assert temp_db.get_plan_by_id(pid) == updated
