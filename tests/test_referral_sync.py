"""Перенос рефералов и ссылок при привязке Telegram к email-аккаунту."""
import sqlite3
from datetime import datetime, timezone

import pytest

from conftest import insert_gift_key, insert_user


def test_sync_moves_referrals_pending_actions_rewards_and_gifts(temp_db):
    db = temp_db
    old = db.EMAIL_ONLY_TELEGRAM_ID_MIN + 7
    insert_user(db.DB_FILE, 101)
    insert_user(db.DB_FILE, old, referred_by=101, auth_email="owner@example.com")
    insert_user(db.DB_FILE, 102, referred_by=old)
    insert_user(db.DB_FILE, 103)
    pending = db.create_pending_action("referral", referrer_id=old)
    consumed = db.create_pending_action("referral", referrer_id=101)
    assert db.claim_pending_action(consumed, old)
    assert db.accrue_referral_reward_once("p1", old, 12) == "accrued"
    _, sent = insert_gift_key(db.DB_FILE, from_user_id=old, gift_code="sent")
    _, received = insert_gift_key(db.DB_FILE, from_user_id=101, gift_code="received")
    assert db.activate_user_gift("received", old)[0]

    assert db.link_telegram_to_email_user(old, 104, "newname") is True
    db.run_migration()
    assert db.get_user(old) is None
    user = db.get_user_by_email("owner@example.com")
    assert (user["telegram_id"], user["username"], user["referred_by"]) == (104, "newname", 101)
    assert db.get_user(102)["referred_by"] == 104
    assert db.get_user(103)["referred_by"] is None
    assert db.get_pending_action(pending)["referrer_id"] == 104
    assert db.get_pending_action(consumed)["consumed_by_user_id"] == 104
    assert not db.claim_pending_action(consumed, 104)
    assert db.get_gift_by_code("sent")["from_user_id"] == 104
    assert db.get_gift_by_code("received")["activated_by_user_id"] == 104
    assert db.get_key_by_id(sent)["user_id"] == db.get_key_by_id(received)["user_id"] == 104
    assert db.accrue_referral_reward_once("p1", 104, 12) == "already"
    assert db.get_referral_balance(104) == 12
    with sqlite3.connect(db.DB_FILE) as conn:
        assert conn.execute("SELECT old_id, target_id FROM referral_aliases").fetchall() == [(old, 104)]
        assert conn.execute("SELECT referrer_id FROM referral_rewards").fetchall() == [(104,)]


@pytest.mark.parametrize(("ttl", "expected"), [
    ("+1 hour", (102, 101, "email-gift")),
    ("-1 hour", (102, 103, None)),
])
def test_sync_merges_pending_intents_and_updates_their_referrer(temp_db, ttl, expected):
    db = temp_db
    old = db.EMAIL_ONLY_TELEGRAM_ID_MIN + 8
    insert_user(db.DB_FILE, old)
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.executemany(
            "INSERT INTO referral_intents(user_id, referrer_id, gift_code, expires_at) "
            "VALUES (?, ?, ?, datetime('now', ?))",
            [(old, 101, "email-gift", ttl), (102, 103, None, "+1 hour"), (104, old, "outgoing-gift", "+1 hour")],
        )
    assert db.link_telegram_to_email_user(old, 102) is True
    with sqlite3.connect(db.DB_FILE) as conn:
        assert conn.execute(
            "SELECT user_id, referrer_id, gift_code FROM referral_intents ORDER BY user_id"
        ).fetchall() == [expected, (104, 102, "outgoing-gift")]


def test_sync_cannot_create_self_referral(temp_db):
    db = temp_db
    old = db.EMAIL_ONLY_TELEGRAM_ID_MIN + 9
    insert_user(db.DB_FILE, old, referred_by=101)
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.execute(
            "INSERT INTO referral_intents(user_id, referrer_id, expires_at) "
            "VALUES (101, ?, datetime('now', '+1 hour'))", (old,),
        )
    assert db.link_telegram_to_email_user(old, 101) is True
    assert db.get_user(101)["referred_by"] is None
    with sqlite3.connect(db.DB_FILE) as conn:
        assert not conn.execute("SELECT 1 FROM referral_intents").fetchone()


def test_sync_rolls_back_alias_and_account_on_reference_failure(temp_db):
    db = temp_db
    old = db.EMAIL_ONLY_TELEGRAM_ID_MIN + 10
    insert_user(db.DB_FILE, old)
    insert_user(db.DB_FILE, 101, referred_by=old)
    token = db.create_pending_action("referral", referrer_id=old)
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.execute("""
            CREATE TRIGGER fail_sync BEFORE UPDATE OF referrer_id ON auth_pending_actions
            BEGIN SELECT RAISE(ABORT, 'failed reference update'); END
        """)
    assert db.link_telegram_to_email_user(old, 102) is not True
    assert db.get_user(old) and not db.get_user(102)
    assert db.get_user(101)["referred_by"] == old
    assert db.get_pending_action(token)["referrer_id"] == old
    with sqlite3.connect(db.DB_FILE) as conn:
        assert not conn.execute("SELECT 1 FROM referral_aliases").fetchone()


def test_sync_and_deletion_never_recycle_virtual_ids(temp_db):
    db = temp_db
    before = datetime.now(timezone.utc).replace(tzinfo=None)
    user = db.create_user_by_email("first@example.com", "Passw0rd!")
    registered = datetime.fromisoformat(user["registration_date"])
    assert before <= registered <= datetime.now(timezone.utc).replace(tzinfo=None)
    assert user["registration_date"] == registered.isoformat(sep=" ", timespec="microseconds")
    old = user["telegram_id"]
    assert db.link_telegram_to_email_user(old, 101) is True
    assert db.link_telegram_to_email_user(old, 102) is not True
    second = db.create_user_by_email("second@example.com", "Passw0rd!")["telegram_id"]
    assert second > old
    assert db.delete_user_completely(101)
    assert db.delete_user_completely(second)
    db.initialize_db()
    assert db.create_user_by_email("third@example.com", "Passw0rd!")["telegram_id"] > second
    with sqlite3.connect(db.DB_FILE) as conn:
        assert dict(conn.execute("SELECT old_id, target_id FROM referral_aliases")) == {old: 0, second: 0}


def test_migration_does_not_infer_aliases_from_legacy_data(temp_db):
    db = temp_db
    old = db.EMAIL_ONLY_TELEGRAM_ID_MIN + 12
    insert_user(db.DB_FILE, 101, auth_email="synced@example.com")
    insert_user(db.DB_FILE, 102, referred_by=old)
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.execute("DROP TABLE referral_aliases")
    db.run_migration()
    assert db.get_user(102)["referred_by"] == old
    with sqlite3.connect(db.DB_FILE) as conn:
        assert not conn.execute("SELECT 1 FROM referral_aliases").fetchone()


def test_sync_after_telegram_deletion_preserves_key_counter(temp_db):
    db = temp_db
    old = db.EMAIL_ONLY_TELEGRAM_ID_MIN + 11
    insert_user(db.DB_FILE, old)
    insert_user(db.DB_FILE, 101)
    assert db.reserve_next_key_number(101) == 1
    assert db.reserve_next_key_number(101) == 2
    assert db.delete_user_completely(101)
    assert db.reserve_next_key_number(old) == 1
    assert db.link_telegram_to_email_user(old, 101) is True
    assert db.reserve_next_key_number(101) == 3
