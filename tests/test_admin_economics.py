"""Economics form round trips with the panel's real CSRF and session checks."""
import re
from unittest.mock import Mock

import pytest

from shop_bot.data_manager import server_costs

ROOT = "/analytics/economics"


@pytest.fixture
def client(temp_db):
    from shop_bot.webhook_server.app import create_webhook_app

    app = create_webhook_app(Mock())
    app.config["TESTING"] = True
    with app.test_client() as web:
        yield web


def admin(client):
    with client.session_transaction() as session:
        session["logged_in"] = True
    page = client.get(ROOT)
    assert page.status_code == 200
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def test_access_and_csrf(client):
    assert client.get(ROOT).location.endswith("/login")
    token = admin(client)
    routes = ["create", "1/edit", "1/status", "1/delete", "1/purge"]
    for route in routes:
        assert client.post(f"{ROOT}/{route}").status_code == 400
    with client.session_transaction() as session:
        session["logged_in"] = False
    for route in routes:
        response = client.post(f"{ROOT}/{route}", data={"csrf_token": token})
        assert response.status_code == 302 and response.location.endswith("/login")


def test_full_cycle_preserves_period_and_escapes_text(client, temp_db):
    csrf = {"csrf_token": admin(client)}
    period = "?start=2024-01-01&end=2024-02-01"
    fields = dict(csrf, server_label='A <script>alert(1)</script>', monthly_cost="300,23",
                  currency="usd", provider="P", linked_host_name="example.org", status="active",
                  location="Moscow", comment='</textarea><img src=x onerror="alert(2)">')
    created = client.post(f"{ROOT}/create{period}", data=fields)
    assert created.location == ROOT + period
    page = client.get(created.location)
    assert "300,23 USD" in page.text and "&lt;script&gt;" in page.text
    assert "<img src=x" not in page.text and "<script>alert(1)</script>" not in page.text
    key = temp_db.get_server_cost_entries()[0]["id"]
    url = f"{ROOT}/{key}"
    revision = re.search(r'name="revision" value="(\d+)"', page.text).group(1)
    edited = client.post(url + "/edit", data=dict(fields, monthly_cost="150", revision=revision),
                         follow_redirects=True)
    assert "150,00 USD" in edited.text and "300,23 USD" in edited.text
    client.post(url + "/status", data=dict(csrf, status="inactive"))
    assert temp_db.get_server_cost_entries()[0]["status"] == "inactive"
    archived = client.post(url + "/delete", data=csrf, follow_redirects=True)
    assert "Удалить из истории" in archived.text and "Удалить навсегда" in archived.text
    client.post(url + "/purge", data=csrf)
    assert len(temp_db.get_server_cost_entries(archived=True)) == 1
    purged = client.post(url + "/purge", data=dict(csrf, confirm="yes"), follow_redirects=True)
    assert "example.org" not in purged.text
    assert not temp_db.get_server_cost_entries(archived=True)


def test_errors_preserve_form_and_do_not_commit(client):
    csrf = {"csrf_token": admin(client)}
    response = client.post(f"{ROOT}/create", data=dict(csrf, server_label="Test", monthly_cost="abc"))
    assert response.status_code == 400
    assert 'value="Test"' in response.text and "Укажите цену" in response.text
    assert not server_costs.get_server_cost_entries()
    for period in ("?start=oops", "?start=2024-02-29&end=2024-01-31", "?end=9999-01-01"):
        assert client.get(ROOT + period).location == ROOT
