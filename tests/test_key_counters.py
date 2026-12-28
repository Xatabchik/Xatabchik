"""Счётчик принадлежит Telegram ID, а не набору оставшихся ключей."""
import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import pytest

from conftest import insert_gift_key, insert_user
from shop_bot.data_manager import remnawave_repository as repo
from shop_bot.key_numbers import display_key_number
from shop_bot.modules import remnawave_api as api


def _issue(db, uid=123):
    email = repo.generate_key_email_for_user(uid)
    key_id = db.add_new_key(uid, "host", f"uuid-{email}", email, 1900000000000)
    assert key_id
    return key_id


def test_delete_and_reregister_never_recycle_numbers(temp_db):
    db = temp_db
    insert_user(db.DB_FILE, 123)
    first, second, third = [_issue(db) for _ in range(3)]
    assert db.delete_key_by_id(first)
    assert db.delete_key_by_id(third)
    assert display_key_number(db.get_key_by_id(second)) == 2
    assert db.get_key_by_id(_issue(db))["email"] == "123-4@bot.local"
    assert db.delete_user_completely(123)
    insert_user(db.DB_FILE, 123)
    db.run_migration()
    assert repo.generate_key_email_for_user(123) == "123-5@bot.local"
    assert repo.generate_key_email_for_user(124) == "124-1@bot.local"


def test_parallel_reservations_one_row_no_reuse(temp_db):
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(temp_db.reserve_next_key_number, [123] * 32))
    assert sorted(results) == list(range(1, 33))
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        assert conn.execute("SELECT * FROM vpn_key_counters").fetchall() == [(123, 32)]


def test_migration_preserves_email_and_uses_history_and_deleted_rows(temp_db):
    db = temp_db
    insert_user(db.DB_FILE, 123)
    insert_user(db.DB_FILE, 124)
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.execute("DROP TABLE vpn_key_counters")
        conn.execute("""
            INSERT INTO vpn_keys(user_id, email, remnawave_user_uuid, subscription_url)
            VALUES (123, '123-7@bot.local', 'old', 'old-url'), (124, '124-1@bot.local', 'gone', NULL)
        """)
        conn.execute("DELETE FROM vpn_keys WHERE user_id = 124")
        conn.execute("""
            INSERT INTO key_extension_applied(payment_id, lock_key, state, target_ms, created_at)
            VALUES ('p1', 'host|125-23@bot.local', 'done', 0, 0)
        """)
    db.run_migration()
    key = db.get_user_keys(123)[0]
    assert (key["email"], key["remnawave_user_uuid"], key["subscription_url"]) == (
        "123-7@bot.local", "old", "old-url",
    )
    assert db.reserve_next_key_number(123) == 8
    assert db.reserve_next_key_number(124) > 1
    assert db.reserve_next_key_number(125) == 24
    db.run_migration()
    assert db.reserve_next_key_number(123) == 9


def test_panel_maximum_and_import_never_lower_counter(temp_db):
    temp_db.observe_panel_key_numbers(["123-14", "123-3@bot.local", "user123", "gift-22"])
    assert temp_db.get_next_key_number(123) == 15
    key_id = temp_db.add_new_key(123, "host", "u", "123-25@bot.local", 1900000000000)
    assert temp_db.delete_key_by_id(key_id)
    temp_db.observe_panel_key_numbers(["123-1"])
    assert temp_db.reserve_next_key_number(123) == 26


def test_activation_reserves_once_and_preserves_panel_identity(temp_db):
    db = temp_db
    _, key_id = insert_gift_key(db.DB_FILE, from_user_id=100, gift_code="gift-1")
    before = db.get_key_by_id(key_id)
    assert db.reserve_next_key_number(123) == 1
    assert db.activate_user_gift("gift-1", 123)[0]
    assert not db.activate_user_gift("gift-1", 124)[0]
    after = db.get_key_by_id(key_id)
    assert after["user_id"] == 123 and display_key_number(after) == 2
    for field in ("email", "key_email", "subscription_url", "remnawave_user_uuid"):
        assert after[field] == before[field]
    assert db.get_next_key_number(123) == 3
    assert db.get_next_key_number(124) == 1


def test_activation_rolls_back_if_owner_changed(temp_db):
    _, key_id = insert_gift_key(temp_db.DB_FILE, from_user_id=100, gift_code="gift-2")
    assert temp_db.update_key_fields(key_id, user_id=101)
    assert not temp_db.activate_user_gift("gift-2", 123)[0]
    assert temp_db.get_key_by_id(key_id)["user_id"] == 101
    assert not temp_db.get_gift_by_code("gift-2")["is_activated"]
    assert temp_db.get_next_key_number(123) == 1


def test_only_confirmed_panel_conflict_allows_new_number(temp_db, monkeypatch):
    create = AsyncMock(side_effect=[api.RemnawaveKeyConflict("A019"), {"email": "123-2@bot.local"}])
    monkeypatch.setattr(api, "create_or_update_key_on_host", create)
    result = asyncio.run(repo.create_numbered_key_on_host(123, "host", days_to_add=30))
    assert result["email"] == "123-2@bot.local"
    assert [c.kwargs["email"] for c in create.await_args_list] == ["123-1@bot.local", "123-2@bot.local"]
    assert all(c.kwargs["create_only"] for c in create.await_args_list)
    create.side_effect = api.RemnawaveAmbiguousError("timeout")
    with pytest.raises(api.RemnawaveAmbiguousError):
        asyncio.run(repo.create_numbered_key_on_host(123, "host"))
    assert create.await_count == 3
    assert temp_db.get_next_key_number(123) == 4


def test_counter_failure_never_falls_back_to_timestamp(temp_db, monkeypatch):
    create = AsyncMock()
    monkeypatch.setattr(api, "create_or_update_key_on_host", create)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("DROP TABLE vpn_key_counters")
    with pytest.raises(sqlite3.OperationalError):
        asyncio.run(repo.create_numbered_key_on_host(123, "host"))
    create.assert_not_awaited()


def test_record_does_not_reassign_another_key(temp_db):
    key_id = _issue(temp_db)
    original = temp_db.get_key_by_id(key_id)
    for email, ref in [(original["email"], "different"), ("124-1@bot.local", original["remnawave_user_uuid"])]:
        assert not repo.record_key(124, "squad", ref, email, host_name="host")
    assert temp_db.get_key_by_id(key_id) == original


def test_admin_preview_is_read_only_and_post_ignores_stale_address(temp_db, monkeypatch):
    from unittest.mock import Mock
    from shop_bot.webhook_server.app import create_webhook_app

    insert_user(temp_db.DB_FILE, 123)
    controller = Mock()
    controller.get_bot_instance.return_value = None
    app = create_webhook_app(controller)
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
    for _ in range(2):
        preview = client.get("/admin/keys/generate-email?user_id=123").get_json()
        assert preview["email"] == "123-1@bot.local"
    assert temp_db.reserve_next_key_number(123) == 1
    create = AsyncMock(return_value={"client_uuid": "uuid", "email": "123-2@bot.local"})
    monkeypatch.setattr(api, "create_or_update_key_on_host", create)
    client.post("/admin/keys/create", data={"user_id": 123, "host_name": "host", "key_email": preview["email"]})
    assert create.await_args.kwargs["email"] == "123-2@bot.local"
    assert create.await_args.kwargs["create_only"]
    assert temp_db.get_user_keys(123)[0]["email"] == "123-2@bot.local"
