"""Наследование базы HWID независимо от источника пакетов докупки."""
import json
import sqlite3

import pytest

from shop_bot.data_manager import device_catalog as catalog


@pytest.fixture
def host(temp_db):
    temp_db.create_host("Москва", "https://example.com", "", "", 0)
    assert catalog.set_host_settings(" Москва ", default_limit=3, enabled=True, max_total=10)
    return "Москва"


def test_only_empty_limits_and_explicit_inheritance_use_host_after_migration(temp_db, host):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("ALTER TABLE plans ADD COLUMN inherit_hwid_limit INTEGER NOT NULL DEFAULT 0")
        for value in (None, 0, 2):
            conn.execute(
                "INSERT INTO plans (host_name, plan_name, price, hwid_device_limit) VALUES (?, ?, 100, ?)",
                (host, str(value), value),
            )
        conn.execute("INSERT INTO plans (host_name, plan_name, price, hwid_device_limit, inherit_hwid_limit) "
                     "VALUES (?, 'old', 100, 8, 1)", (host,))
    temp_db.run_migration()
    temp_db.run_migration()
    catalog.create_package(host_name=host, devices=2, price=50)
    plans = temp_db.get_all_plans()
    assert [p["hwid_device_limit"] for p in plans] == [3, 0, 2, 3]
    assert [p["inherit_hwid_limit"] for p in plans] == [True, False, False, True]
    assert [catalog.offers(p)[0] for p in plans] == [10, 0, 10, 10]


def test_every_reader_exposes_effective_base_and_raw_limit(temp_db, host):
    temp_db.create_plan(host, "M", 1, 100, device_package_mode="disabled")
    pid = temp_db.get_all_plans()[0]["plan_id"]
    for plan in (
        temp_db.get_plan_by_id(pid),
        temp_db.get_all_plans()[0],
        temp_db.get_plans_for_host(host)[0],
        temp_db.get_active_plans_for_host(host)[0],
        temp_db.get_device_tiers(host)[0],
        temp_db.resolve_plan_for_key({"description": json.dumps({"plan_id": pid})}),
        temp_db.resolve_plan_for_key({"host_name": host}),
    ):
        assert plan["hwid_device_limit"] == 3
        assert plan["raw_hwid_device_limit"] is None
        assert catalog.offers(plan) == (0, [])

    assert catalog.set_host_settings(host, default_limit=5)
    assert temp_db.update_plan(pid, "Новое имя", 1, 200)
    assert temp_db.get_plan_by_id(pid)["hwid_device_limit"] == 5
    assert temp_db.update_plan(pid, "M", 1, 200, hwid_device_limit=0)
    assert temp_db.get_plan_by_id(pid)["hwid_device_limit"] == 0
    assert not temp_db.get_plan_by_id(pid)["inherit_hwid_limit"]
    assert temp_db.update_plan(pid, "M", 1, 200, hwid_device_limit=None)
    assert temp_db.get_plan_by_id(pid)["hwid_device_limit"] == 5


def test_modes_maximum_and_active_packages(temp_db, host):
    temp_db.create_plan(host, "M", 1, 100, hwid_device_limit=2)
    plan = temp_db.get_all_plans()[0]
    pid = plan["plan_id"]
    common = catalog.create_package(host_name=host, devices=3, price=12.34)
    own = catalog.create_package(plan_id=pid, devices=1, price=25)
    assert catalog.offers(plan) == (10, [{"package_id": common, "devices": 3, "price": 12.34}])
    assert temp_db.update_plan(pid, "M", 1, 100, device_package_mode="own", device_max_total=6)
    assert catalog.offers(plan) == (6, [{"package_id": own, "devices": 1, "price": 25}])
    assert catalog.update_package(own, plan_id=pid, devices=2, price=50, is_active=False)
    assert catalog.offers(plan) == (6, [])
    assert not catalog.delete_package(own, host_name=host)
    assert catalog.update_package(own, plan_id=pid, devices=2, price=50, is_active=True)
    assert catalog.offers(plan) == (6, [{"package_id": own, "devices": 2, "price": 50}])
    assert catalog.delete_package(own, plan_id=pid)
    assert catalog.offers(plan) == (6, [])
    assert temp_db.update_plan(pid, "M", 1, 100, device_package_mode="inherit")
    assert catalog.offers(plan)[0] == 6
    assert temp_db.update_plan(pid, "M", 1, 100, device_max_total=None)
    assert catalog.offers(plan)[0] == 10
    assert catalog.set_host_settings(host, enabled=False, max_total=10)
    assert catalog.offers(plan) == (0, [])


def test_rename_and_delete_do_not_orphan_packages(temp_db, host):
    temp_db.create_plan(host, "M", 1, 100)
    plan = temp_db.get_all_plans()[0]
    common = catalog.create_package(host_name=host, devices=1, price=50)
    catalog.create_package(plan_id=plan["plan_id"], devices=2, price=90)
    assert temp_db.update_host_name(host, "Новый")
    assert catalog.list_packages(host_name=host) == []
    assert catalog.offers(temp_db.get_all_plans()[0])[1][0]["package_id"] == common
    temp_db.delete_plan(plan["plan_id"])
    assert not catalog.list_packages(plan_id=plan["plan_id"])
    assert catalog.offers(plan) == (0, [])
    assert catalog.list_packages(host_name="Новый")
    temp_db.create_plan("Новый", "M", 1, 100)
    pid = temp_db.get_all_plans()[0]["plan_id"]
    catalog.create_package(plan_id=pid, devices=1, price=10)
    temp_db.delete_host("Новый")
    assert not catalog.list_packages(host_name="Новый")
    assert not catalog.list_packages(plan_id=pid)


@pytest.mark.parametrize("devices,price", [(0, 1), (1.5, 1), (-1, 5), (1, "nan"), (1, "inf"), (1, 0), (1, 1.001)])
def test_reject_invalid_packages(host, devices, price):
    with pytest.raises(ValueError):
        catalog.create_package(host_name=host, devices=devices, price=price)
    assert not catalog.list_packages(host_name=host)


def test_device_topup_is_not_a_plan_sale(temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        for action in ("purchase", "device_topup"):
            conn.execute(
                "INSERT INTO transactions (payment_id, user_id, status, amount_rub, metadata) "
                "VALUES (?, 5, 'paid', 100, ?)",
                (action, json.dumps({"action": action, "plan_name": "M"})),
            )
    result, = temp_db.get_plans_analytics()
    assert result["sales"] == 1 and result["revenue"] == 100
