"""Exercise the real schema upgrade and the same locking path used by Flask."""

import asyncio
import concurrent.futures
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from shop_bot import contests as c, contest_schema
from shop_bot import contest_payments


def create(title, **kw):
    return c.save(
        None,
        dict(title=title, starts_at=100, ends_at=200, draw_at=250, **kw),
        True,
        now=95,
    )


def test_payment_keeps_original_eligibility_and_rates(temp_db, monkeypatch):
    monkeypatch.setattr(c.time, "time", lambda: 110)
    c.initialize()

    def capture(pid):
        with sqlite3.connect(temp_db.DB_FILE) as db:
            contest_payments.snapshot_payment(db, pid, {"price": 100, "action": "new"})

    capture("before")
    first = create("first")
    capture("paid")
    c.save_rules([{"scope": "all", "tickets": 5}], 2, 2)
    c.save(first, {"sources": ["gift"]}, True)
    second = create("later")
    for pid in ["before", "paid", "new"]:
        asyncio.run(contest_payments.award_after_payment(pid, 7, "new", 100))
    assert c.export_tickets(first) == [1]
    assert c.export_tickets(second) == [2, 3, 4, 5, 6]
    with sqlite3.connect(temp_db.DB_FILE) as db:
        db.execute(
            "UPDATE raffle_payment_jobs SET state='refund' WHERE payment_id='paid'"
        )
    assert not c.export_tickets(first)
    with pytest.raises(ValueError):
        c.record_winner(first, 1, 1, now=220)


def test_atomic_legacy_migration_keeps_duplicate_labels_and_delivery_state(temp_db):
    with sqlite3.connect(temp_db.DB_FILE) as db:
        db.executescript(contest_schema.SCHEMA + contest_schema.NUMBERING_AND_NOTICES)
        db.executescript("""
            CREATE UNIQUE INDEX raffle_only_one_enabled ON raffle_contests(enabled) WHERE enabled=1;
            INSERT INTO raffle_contests VALUES
                (1,'old','','A','',1,2,2,1,1,10,15,0,16),
                (2,'live','','B','',1,2,2,1,100,200,250,1,NULL);
            INSERT INTO raffle_events VALUES ('x',1,7,'new',4),('y',2,8,'new',110);
            INSERT INTO raffle_tickets VALUES (4,1,7,'x','purchase','won'),(7,2,8,'y','purchase','won');
            INSERT INTO raffle_ticket_numbers VALUES (4,1,1),(7,2,1);
            INSERT INTO raffle_winners VALUES (1,1,4,7),(2,1,7,8);
            INSERT INTO raffle_draw_notices VALUES(1,10,20);
            CREATE TABLE raffle_winner_notices(contest_id,user_id,place,ticket,bot_done,email_done,
                PRIMARY KEY(contest_id,user_id));
            INSERT INTO raffle_winner_notices VALUES(1,7,1,4,1,0);
        """)
    for _ in range(2):
        with c._db() as db:
            assert [
                tuple(r)
                for r in db.execute("SELECT * FROM raffle_entries ORDER BY ticket_id")
            ] == [(1, 4, 0), (2, 7, 0)]
            assert [
                tuple(r)
                for r in db.execute(
                    "SELECT * FROM raffle_ticket_numbers ORDER BY ticket_id"
                )
            ] == [(4, 1, 1), (7, 2, 1)]
            assert not db.execute("PRAGMA foreign_key_check(raffle_winners)").fetchall()
            assert tuple(
                db.execute("SELECT * FROM raffle_winner_notices").fetchone()
            ) == (1, 7, 1, 4, 1, 0, 0)
            assert (
                db.execute("SELECT sent_at FROM raffle_draw_notices").fetchone()[0]
                == 20
            )
        assert c.user_winning_tickets(7, 1) == [1]
        assert c.user_winning_tickets(8, 2) == []
        assert c.admin_state(2)[3][0]["ticket_id"] == 7
    create("new")
    assert c.award("y", 8, "new", 1, subscription_days=30, now=130) == 0
    assert c.award("annual", 9, "new", 1, subscription_days=365, now=130) == 0
    assert c.award("z", 9, "new", 1, subscription_days=30, now=130) == 1
    assert c.export_tickets(2) == c.export_tickets(3) == [2]


def test_failed_upgrade_rolls_back_ddl(temp_db, monkeypatch):
    with sqlite3.connect(temp_db.DB_FILE) as db:
        db.executescript(contest_schema.SCHEMA)

    def stop(conn):
        raise RuntimeError("interrupted")

    with monkeypatch.context() as m:
        m.setattr(contest_schema, "_seed_policy", stop)
        with pytest.raises(RuntimeError):
            c.admin_state()
    with sqlite3.connect(temp_db.DB_FILE) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='raffle_entries'"
        ).fetchone()
        assert "revision" not in {
            r[1] for r in db.execute("PRAGMA table_info(raffle_contests)")
        }
    assert c.admin_state()[1] is None


def test_shared_pool_atomic_double_win_and_publication(temp_db):
    a, b = create("winter", prize_places=["A", "B"]), create(
        "monthly", prize_places=["X", "Y"]
    )
    d = create("gift only", sources=["gift"])
    c.save_rules([{"scope": "all", "tickets": 3}], 2, 0)
    assert c.award("one", 42, "extend", 1, now=120) == 3
    assert c.export_tickets(a) == c.export_tickets(b) == [1, 2, 3]
    assert c.export_tickets(d) == []

    def draw(cid):
        try:
            c.record_winner(cid, 1, 1, now=201)
            return cid
        except ValueError:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        winners = list(filter(None, pool.map(draw, [a, b] * 8)))
    assert len(winners) == 1
    cid = winners[0]
    other = b if cid == a else a
    assert c.export_tickets(a) == c.export_tickets(b) == [2, 3]
    c.record_winner(cid, 2, 2, now=201)
    assert c.export_tickets(other) == [3]
    assert not c.participant_state(42, cid)["wins"]
    assert not c._pending_winner_notices()
    c.publish_results(cid, now=250)
    with pytest.raises(ValueError):
        c.publish_results(cid, now=251)
    assert [w["label"] for w in c.participant_state(42, cid)["wins"]] == [1, 2]
    assert [t["label"] for t in c.participant_state(42, other)["tickets"]] == [3]
    assert not c.participant_state(43, cid)["wins"]
    assert len(c._pending_winner_notices()) == 2
    c.issue_prize(cid, 1, 1)
    assert not c.can_claim(42, 1) and c.can_claim(42, 2)
    with pytest.raises(ValueError):
        c.issue_prize(cid, 1, 1)
    with pytest.raises(ValueError):
        c.correct_winner(cid, 2, 3, reason="")
    with pytest.raises(ValueError):
        c.correct_winner(cid, 1, 3, reason="already issued")
    c.correct_winner(cid, 2, 3, reason="Номер из эфира", actor="operator", now=260)
    assert c.export_tickets(other) == []
    assert [w["ticket"] for w in c.admin_state(cid)[3]] == [1, 3]
    assert [r["ticket"] for r in c._pending_winner_notices()] == [1, 3]
    assert c.history(query="Номер из эфира")["rows"][0]["actor"] == "operator"
    with pytest.raises(ValueError):
        c.issue_prize(cid, 2, 2)
    c.delete_tickets([1, 2, 3])
    assert c.user_winning_tickets(42, cid) == [1, 3]
    assert not c.export_tickets(other)


def test_scoped_exclusions_stale_edits_and_payment_replay(temp_db):
    assert c.award("absent", 7, "new", 1, now=110) == 0
    a, b = create("one"), create("two")
    assert not c.award("absent", 7, "new", 1, now=112)
    c.set_module_enabled(False)
    assert not c.award("paused", 7, "new", 1, now=112)
    c.set_module_enabled(True)
    c.set_ui_hidden(True)
    assert not c.award("paused", 7, "new", 1, now=113)
    assert c.award("valid", 7, "gift", 1, now=114) == 2
    assert c.participant_state(7) is None
    c.set_ui_hidden(False)
    c.exclude_tickets(a, [1])
    with pytest.raises(ValueError):
        c.record_winner(a, 1, 1, now=201)
    with pytest.raises(ValueError):
        c.delete_tickets([1, 999])
    assert c.export_tickets(a) == [2] and c.export_tickets(b) == [1, 2]
    c.delete_tickets([2])
    assert c.award("new", 7, "new", 1, now=115) == 1
    assert c.export_tickets(a) == [3] and c.export_tickets(b) == [1, 3]
    c.save(a, {"title": "edited"}, True, revision=1, now=150)
    with pytest.raises(ValueError):
        c.record_winner(a, 1, 3, revision=1, now=201)
    with pytest.raises(ValueError):
        c.save(a, {"title": "stale"}, True, revision=1, now=150)
    assert c.admin_state(a)[1]["title"] == "edited"


def test_restart_worker_never_draws_and_notifies_each_ticket_once(temp_db, monkeypatch):
    temp_db.register_user_if_not_exists(77, "participant", None)
    a = create("manual", prize_places=["A", "B"])
    c.award("pay", 77, "gift", 100, now=123)
    bot = SimpleNamespace(send_message=AsyncMock())
    controller = SimpleNamespace(
        get_bot_instance=lambda: bot, get_status=lambda: {"is_running": True}
    )

    async def stop(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop)
    for _ in range(2):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(c.draw_worker(controller))
    assert c.export_tickets(a) == [1, 2] and not c.admin_state(a)[3]
    bot.send_message.assert_not_awaited()
    c.record_winner(a, 1, 1)
    c.record_winner(a, 2, 2)
    c.publish_results(a)

    async def send():
        await asyncio.gather(
            c.send_winner_notices(controller), c.send_winner_notices(controller)
        )

    asyncio.run(send())
    assert bot.send_message.await_count == 2 and not c._pending_winner_notices()
