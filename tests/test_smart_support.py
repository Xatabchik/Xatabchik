"""Shared intake invariants, including cross-channel races and rollback."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import insert_gift_key, insert_user
from shop_bot import smart_support as intake

UID = 101
PDF = b"%PDF-1.7\n"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(20)
DIAG = {"category": "connection", "region": "Иркутск", "operator": "Мой оператор", "program": "Клиент"}


@pytest.fixture(autouse=True)
def storage(temp_db, monkeypatch, tmp_path):
    monkeypatch.setenv("TICKET_FILES_DIR", str(tmp_path / "files"))
    insert_user(temp_db.DB_FILE, UID)


def test_profile_is_private_and_does_not_rewrite_history(temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany("INSERT INTO support_catalog(kind,name,enabled) VALUES ('region',?,?)",
                         [("Иркутск", 1), ("Архив", 0)])
    catalogs = intake.options(UID)["catalogs"]
    assert "Иркутск" in catalogs["region"] and "Архив" not in catalogs["region"]
    files = {"ping": PNG, "settings": PNG}
    tid = intake.submit(UID, DIAG, files)
    assert intake.options(UID)["profile"]["operator"] == "Мой оператор"
    other = intake.options(102)
    assert not other["profile"]
    assert other["catalogs"] == catalogs
    assert "Мой оператор" not in other["catalogs"]["operator"]
    assert temp_db.set_ticket_status(tid, "closed")
    intake.submit(UID, dict(DIAG, region="Другой"), files)
    assert temp_db.get_ticket(tid)["region"] == "Иркутск"
    assert intake.options(UID)["profile"]["region"] == "Другой"


def test_second_upload_failure_rolls_back_everything(temp_db, tmp_path, monkeypatch):
    save = intake.media.save_ticket_media_bytes
    monkeypatch.setattr(intake.media, "save_ticket_media_bytes",
                        lambda b, *a, **kw: None if b.endswith(b"second") else save(b, *a, **kw))
    with pytest.raises(ValueError):
        intake.submit(UID, DIAG, {"ping": PNG, "settings": PNG + b"second"})
    assert not temp_db.get_user_tickets(UID)
    assert not intake.options(UID)["profile"]
    assert not list((tmp_path / "files").rglob("*"))


def test_concurrent_ideas_and_reopen_cannot_bypass_limit(temp_db):
    def send(i):
        try:
            return intake.submit(UID, dict(category="idea", text=f"Идея {i}"), {})
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=5) as pool:
        created = list(filter(None, pool.map(send, range(5))))
    assert len(created) == 1
    assert len(temp_db.get_ticket_messages(created[0])) == 1
    assert temp_db.set_ticket_status(created[0], "closed")
    assert send(6)
    assert not temp_db.set_ticket_status(created[0], "open")


def test_limit_applies_across_clients(temp_db):
    for _ in range(5):
        tid = intake.submit(UID, {"category": "idea", "text": "Текст"}, {})
        assert temp_db.set_ticket_status(tid, "closed")
    with pytest.raises(ValueError, match="час"):
        intake.submit(UID, DIAG, {"ping": PNG, "settings": PNG})


def test_recent_from_payment_not_invoice_server_snapshot_and_private_data(temp_db):
    meta = dict(payment_method="YooKassa", action="new", yookassa_payment_id="provider-ref",
                customer_email="private@example.org", url="private-url")
    temp_db.update_setting("yookassa_shop_id", "100")
    temp_db.create_payload_pending("invoice", UID, 130, meta)
    temp_db.update_setting("yookassa_shop_id", "200")
    temp_db.create_payload_pending("invoice", UID, 130, meta)
    assert temp_db.get_pending_metadata("invoice")["yookassa_shop_id"] == "100"
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("UPDATE transactions SET created_date=datetime('now','-2 days')")
    assert not intake.options(UID)["payments"][0]["recent"]
    assert temp_db.find_and_complete_pending_transaction("invoice")
    items = intake.options(UID)["payments"]
    assert len(items) == 1 and items[0]["recent"] and items[0]["status"] == "Оплачен"
    assert all(s not in json.dumps(items) for s in ("provider-ref", "private", "customer_email"))
    assert not intake.options(UID+1)["payments"]
    fields = dict(category="missing", payment_id="invoice", provider_id="forged", verified_debit=True)
    with pytest.raises(ValueError, match="5 минут"):
        intake.submit(UID, fields, {"receipt": PDF})
    fields["acknowledge_recent"] = True
    with pytest.raises(ValueError):
        intake.submit(UID, fields, {})
    with pytest.raises(ValueError):
        intake.submit(UID+1, fields, {"receipt": PDF})
    tid = intake.submit(UID, fields, {"receipt": PDF})
    ticket = temp_db.get_ticket(tid)
    assert ticket["provider_id"] == "provider-ref"
    assert "private" not in ticket["payment_snapshot"]
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("UPDATE pending_transactions SET updated_at=datetime('now','-5 minutes')")
    assert not intake.options(UID)["payments"][0]["recent"]


def test_refund_conversion_cannot_change_owner_payment_or_reset_clock(temp_db):
    for pid in ("one", "two"):
        temp_db.create_payload_pending(pid, UID, 120, {"payment_method": "Platega", "action": "extend"})
        temp_db.find_and_complete_pending_transaction(pid)
    files = {"receipt": PDF}
    tid = intake.submit(UID, dict(category="renewal", payment_id="one", acknowledge_recent=True), files)
    req = dict(category="refund", payment_id="one", reason="mistake")
    with pytest.raises(ValueError):
        intake.submit(UID, req, {}, existing_ticket_id=tid)
    assert intake.invite_refund(temp_db.get_ticket(tid), "panel:test")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("UPDATE support_tickets SET refund_invited_at='2026-01-01 12:00:00' WHERE ticket_id=?", (tid,))
    for user, pid in [(UID, "two"), (UID, ""), (UID+1, "")]:
        with pytest.raises(ValueError):
            intake.submit(user, dict(req, payment_id=pid), files, existing_ticket_id=tid)
    assert intake.reusable_receipt(UID, tid)
    assert not intake.reusable_receipt(UID+1, tid)
    assert intake.submit(UID, req, {}, existing_ticket_id=tid) == tid
    assert temp_db.get_ticket(tid)["refund_requested_at"] == "2026-01-01 12:00:00"
    with pytest.raises(ValueError):
        intake.submit(UID, req, files, existing_ticket_id=tid)
    assert len(temp_db.get_user_tickets(UID)) == 1
    assert len(temp_db.get_ticket_messages(tid)) == 4


def test_refund_needs_an_invitation_even_if_client_supplies_a_flag(temp_db):
    req = dict(category="refund", reason="other", refund_invited_at="now", can_request_refund=True)
    with pytest.raises(ValueError):
        intake.submit(UID, req, {"receipt": PDF})
    assert not temp_db.get_user_tickets(UID)
    tid = temp_db.create_support_ticket(UID, "Вопрос")
    old = temp_db.get_ticket(tid)
    assert intake.invite_refund(old, "panel:test")
    assert not intake.invite_refund(old, "telegram:1")
    assert not temp_db.get_ticket(tid)["refund_requested_at"]
    assert temp_db.set_ticket_status(tid, "closed")
    assert not intake.invite_refund(old, "panel:test")
    assert temp_db.set_ticket_status(tid, "open")
    assert not intake.can_request_refund(temp_db.get_ticket(tid))
    with pytest.raises(ValueError):
        intake.submit(UID, req, {"receipt": PDF}, existing_ticket_id=tid)


def test_ownership_ban_and_internal_proof_are_server_side(temp_db):
    insert_user(temp_db.DB_FILE, 102, is_banned=1)
    _, key_id = insert_gift_key(temp_db.DB_FILE, from_user_id=102, gift_code="test")
    with pytest.raises(ValueError):
        intake.options(102)
    with pytest.raises(ValueError):
        intake.submit(102, {"category": "idea", "text": "Текст"}, {})
    with pytest.raises(ValueError):
        intake.submit(UID, dict(category="renewal", key_id=key_id), {"receipt": PDF})
    fields = dict(category="missing", internal=True, verified_debit=True)
    for files in ({}, {"receipt": PDF}, {"receipt": b"<html>"}):
        with pytest.raises(ValueError):
            intake.submit(UID, fields, files)
    assert intake.submit(UID, fields, {"receipt": PNG})
