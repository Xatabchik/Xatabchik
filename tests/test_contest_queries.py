"""Shared ticket projections, including databases upgraded from local numbering."""

import sqlite3
from contextlib import closing, contextmanager

import pytest

from shop_bot import contests


@pytest.fixture()
def raffle(tmp_path, monkeypatch):
    path = tmp_path / "contest.db"
    monkeypatch.setattr(contests.database, "DB_FILE", path)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE bot_settings(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE users(telegram_id INTEGER PRIMARY KEY, phone TEXT);
            INSERT INTO users VALUES (7001,'+70001112233'), (7002,'+70004445566');
        """)
    with contests._db(write=True) as conn:
        conn.executemany(
            """INSERT INTO raffle_contests
               (id,title,description,prizes,help_text,purchase_tickets,gift_tickets,
                invite_tickets,winner_count,starts_at,ends_at,draw_at,enabled,drawn_at)
               VALUES (?,?,'Description','Prizes','Help',1,2,2,3,100,200,300,?,?)""",
            [(1, "One", 1, None), (2, "Two", 1, None), (3, "Past", 0, 350), (4, "Draft", 0, None)],
        )
        conn.executemany(
            "INSERT INTO raffle_events VALUES (?,?,?,'new',150)",
            [("private", 1, 7001), ("other", 1, 7002), ("old", 3, 7001)],
        )
        conn.executemany(
            """INSERT INTO raffle_tickets(number,contest_id,user_id,payment_id,reason,status)
               VALUES (?,?,?,?,'purchase',?)""",
            [
                (101, 1, 7001, "private", "participating"),
                (102, 1, 7001, "private", "participating"),
                (103, 1, 7001, "private", "participating"),
                (104, 1, 7002, "other", "participating"),
                (105, 1, 7001, "private", "deleted"),
                (106, 3, 7001, "old", "not_participating"),
            ],
        )
        conn.executemany(
            "INSERT INTO raffle_ticket_numbers VALUES (?,?,?)",
            [(101, 1, 11), (102, 1, 12), (103, 1, 13), (104, 1, 14), (105, 1, 15), (106, 3, 12)],
        )
        conn.executemany(
            "INSERT INTO raffle_entries VALUES (?,?,?)",
            [(cid, tid, int(cid == 2 and tid == 101)) for cid in (1, 2) for tid in range(101, 106)]
            + [(3, 106, 0)],
        )


def _results(*, published):
    with contests._db(write=True) as conn:
        conn.execute("UPDATE raffle_tickets SET status='won' WHERE number IN (102,103,104)")
        conn.executemany(
            """INSERT INTO raffle_winners(contest_id,place,ticket,user_id,prize,issued_at)
               VALUES (2,?,?,?,?,?)""",
            [
                (1, 103, 7001, "Gold", None),
                (2, 104, 7002, "Secret", None),
                (3, 102, 7001, "Bronze", 410),
            ],
        )
        if published:
            conn.execute("UPDATE raffle_contests SET enabled=0,drawn_at=400 WHERE id=2")


def test_owner_counts_memberships_and_paging(raffle):
    state = contests.participant_state(7001, 2, page=99, size=1)
    assert (state["count"], state["page"], state["pages"]) == (2, 1, 2)
    assert {c["id"]: c["count"] for c in state["contests"]} == {1: 3, 2: 2, 3: 1}
    assert [t["label"] for t in state["tickets"]] == [13]
    assert state["contest"]["description"] == "Description"
    assert isinstance(state["contest"]["rule_lines"], list)
    assert contests.participant_state(7001, 4) is None
    assert contests.participant_state(7001, 99) is None
    assert contests.participant_state(7001, view="ticket", ticket_id=104) is None
    assert contests.participant_state(7001, view="ticket", ticket_id=105) is None
    assert contests.participant_state(7001, view="tickets")["count"] == 4
    assert contests.participant_state(7001, view="active")["count"] == 3
    detail = contests.participant_state(7001, view="ticket", ticket_id=101)
    (ticket,) = detail["tickets"]
    assert set(ticket) == {"id", "label", "status", "reason", "awarded_at", "contests", "win"}
    assert (ticket["reason"], ticket["awarded_at"]) == ("Покупка", 150)
    assert {c["id"]: c["status"] for c in ticket["contests"]} == {1: "Участвует", 2: "Не участвует"}
    assert contests.user_ticket_statuses(7001, 2) == {
        "11": "Не участвует",
        "12": "Участвует",
        "13": "Участвует",
    }
    assert contests.public_state(7002)[1:] == (1, 0, 1, [14], [])
    for private in ("user_id", "payment_id", "7002", "phone", "private", "participant_count"):
        assert private not in str(state)


def test_pending_outcomes_are_not_published_anywhere(raffle):
    with contests._db(write=True) as conn:
        # A previously closed contest must not expose the reservation elsewhere.
        conn.execute("INSERT INTO raffle_entries VALUES (3, 103, 0)")
    _results(published=False)
    assert not contests.can_claim(7001)
    assert contests.user_winning_tickets(7001, 2) == []
    assert contests.participant_state(7001, view="wins")["count"] == 0
    assert contests.participant_state(7001, view="active")["count"] == 3
    assert contests.user_ticket_statuses(7001, 3)["13"] == "Не участвует"
    for cid in (1, 2, 3):
        assert "Выиграл" not in contests.user_ticket_statuses(7001, cid).values()
    for view in ("contest", "tickets", "ticket"):
        state = contests.participant_state(7001, 2, view=view, ticket_id=103)
        assert state["wins"] == []
        assert "Выиграл" not in str(state) and "Gold" not in str(state)
    assert len(contests.admin_state(2)[3]) == 3


def test_only_own_published_wins_in_place_order_and_unissued_claims(raffle):
    _results(published=True)
    state = contests.participant_state(7001, 2, size=1)
    assert [win["label"] for win in state["wins"]] == [13, 12]
    assert "Secret" not in str(state)
    assert contests.user_winning_tickets(7001, 2) == [13, 12]
    monthly = contests.participant_state(7001, 1)
    assert monthly["wins"] == []
    assert [t["label"] for t in monthly["tickets"]] == [11]
    assert monthly["count"] == monthly["contest"]["count"] == 1
    win = contests.participant_state(7001, view="ticket", ticket_id=103)["tickets"][0]
    assert {c["id"]: c["status"] for c in win["contests"]} == {1: "Не участвует", 2: "Выиграл"}
    assert contests.participant_state(7001, view="active")["count"] == 1
    assert contests.user_ticket_statuses(7001, 1)["13"] == "Не участвует"
    page = contests.participant_state(7001, view="wins", page=1, size=1)
    assert (page["count"], page["pages"]) == (2, 2)
    assert (
        page["wins"]
        == [page["tickets"][0]["win"]]
        == [
            {
                "contest_id": 2,
                "title": "Two",
                "place": 3,
                "prize": "Bronze",
                "ticket_id": 102,
                "label": 12,
                "issued_at": 410,
            }
        ]
    )
    assert contests.can_claim(7001) and contests.can_claim(7001, 103)
    assert not contests.can_claim(7001, 102)  # Already issued.
    assert not contests.can_claim(7001, 104)  # Someone else's ticket.
    assert not contests.can_claim(7001, 106)  # Same legacy label, different ticket.
    with contests._db(write=True) as conn:
        conn.execute("UPDATE raffle_tickets SET status='deleted' WHERE number=103")
    assert (
        contests.participant_state(7001, view="ticket", ticket_id=103)["wins"][0]["prize"] == "Gold"
    )
    assert contests.user_ticket_statuses(7001, 2)["13"] == "Выиграл"
    assert contests.can_claim(7001, 103)
    for view in ("tickets", "contest"):
        state = contests.participant_state(7001, 2, view=view)
        assert 103 not in [t["id"] for t in state["tickets"]]
    assert 103 not in [t["id"] for t in contests.list_tickets(None)["tickets"]]


def test_archived_wins_survive_deletion_even_without_a_live_contest(raffle):
    _results(published=True)
    with contests._db(write=True) as conn:
        conn.execute("UPDATE raffle_tickets SET status='deleted' WHERE number=103")
        conn.execute("UPDATE raffle_winners SET issued_at=500")
        conn.execute("UPDATE raffle_contests SET enabled=0,cancelled=1 WHERE id=1")
        conn.execute("UPDATE raffle_contests SET archived=1 WHERE id IN (2,3)")
    archive = contests.participant_state(7001, 2)
    assert {c["id"] for c in archive["contests"]} == {2, 3}
    assert archive["contest"]["count"] == archive["count"] == 2
    assert [w["label"] for w in archive["wins"]] == [13, 12]
    assert contests.participant_state(7001, view="wins")["wins"] == archive["wins"]
    assert not contests.can_claim(7001)


def test_migration_never_publishes_reserved_or_stale_win_status(tmp_path, monkeypatch):
    from shop_bot.contest_schema import SCHEMA

    path = tmp_path / "legacy.db"
    monkeypatch.setattr(contests.database, "DB_FILE", path)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(SCHEMA + """
            CREATE TABLE bot_settings(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE users(telegram_id INTEGER PRIMARY KEY);
            INSERT INTO raffle_contests VALUES
                (1,'Pending','','','',1,2,2,1,100,200,300,1,NULL),
                (2,'Published','','','',1,2,2,1,100,200,300,0,350);
            INSERT INTO raffle_events VALUES ('a',1,7001,'new',150), ('b',2,7001,'new',150);
            INSERT INTO raffle_tickets VALUES
                (101,1,7001,'a','purchase','participating'),
                (102,1,7001,'a','purchase','won'),
                (103,2,7001,'b','purchase','won'),
                (104,2,7001,'b','purchase','not_participating');
            INSERT INTO raffle_winners VALUES (1,1,101,7001), (2,1,104,7001);
        """)
    assert contests.user_ticket_statuses(7001, 1) == {"101": "Участвует", "102": "Не участвует"}
    assert contests.user_ticket_statuses(7001, 2) == {"103": "Не участвует", "104": "Выиграл"}
    assert contests.user_winning_tickets(7001, 1) == []
    wins = contests.participant_state(7001, view="wins")["wins"]
    assert [w["label"] for w in wins] == [104]
    assert not contests.can_claim(7001, 101)


@pytest.mark.parametrize(
    "key,value", [("contests_enabled", "false"), ("contest_ui_hidden", "true")]
)
def test_hidden_and_disabled_block_all_participant_reads_only(raffle, key, value):
    _results(published=True)
    with contests._db(write=True) as conn:
        conn.execute("INSERT INTO bot_settings VALUES (?,?)", (key, value))
    assert not contests.can_claim(7001)
    assert contests.participant_state(7001, view="wins") is None
    assert contests.user_winning_tickets(7001, 2) == []
    assert contests.user_ticket_statuses(7001, 2) == {}
    assert contests.public_state(7001) == (None, 0, 0, 1, [], [])
    assert contests.admin_state(2)[2] == (4, 2)


def test_admin_filters_and_notices_are_per_ticket(raffle):
    assert contests.list_tickets(None)["total"] == 5
    assert contests.list_tickets(None, query="priv")["total"] == 3
    assert contests.list_tickets(2, query="other")["tickets"][0]["id"] == 104
    assert contests.list_tickets(2, query="+7000111")["total"] == 3
    assert contests.list_tickets(2, query="#12")["tickets"][0]["id"] == 102
    assert contests.ticket_status_counts(2)["participating"] == 3
    assert contests.ticket_status_counts(1)["participating"] == 4
    (ticket,) = contests.list_tickets(2, status="not_participating")["tickets"]
    assert (ticket["id"], ticket["payment_id"], ticket["awarded_at"]) == (101, "private", 150)
    assert len(ticket["contests"]) == 2
    _results(published=True)
    with contests._db(write=True) as conn:
        conn.execute("""INSERT INTO raffle_winner_notices(contest_id,user_id,place,ticket,bot_done)
                        VALUES (2,7001,1,103,1)""")
    rows, selected, counts, winners = contests.admin_state(2)
    assert len(rows) == 4 and counts == (4, 2)
    assert isinstance(selected["sources"], list)
    assert [(w["ticket_id"], w["bot_done"]) for w in winners] == [(103, 1), (104, 0), (102, 0)]
    assert winners[0]["phone"] == "+70001112233" and winners[0]["username"] == ""
    assert contests.list_tickets(2, status="won")["tickets"][0]["win"]["prize"] == "Bronze"


def test_admin_search_and_page_bounds_with_usernames(raffle):
    with contests._db(write=True) as conn:
        conn.execute("ALTER TABLE users ADD COLUMN username TEXT")
        conn.execute("UPDATE users SET username='winner' WHERE telegram_id=7001")
    result = contests.list_tickets(None, page=999, size=3, query=" winner ")
    assert (result["total"], result["page"], result["pages"]) == (4, 2, 2)
    assert result["tickets"][0]["username"] == "winner"
    assert contests.list_tickets(None, query="#12")["total"] == 2
    assert contests.list_tickets(1, query="missing")["pages"] == 1


def test_admin_history_search_and_stable_pagination(raffle):
    with contests._db(write=True) as conn:
        conn.executemany(
            """INSERT INTO raffle_history(created_at,actor,action,contest_id,label,details)
               VALUES (500,'operator','issue',2,?,'approved')""",
            [(i,) for i in range(1, 22)],
        )
    assert contests.history(query="#12")["rows"][0]["label"] == 12
    first = contests.history(query="operator")
    assert first["rows"][0]["label"] == 21
    assert first["total"] == 21 and first["pages"] == 2
    assert contests.history(page=99)["rows"][0]["label"] == 1


def test_ticket_expansion_uses_fixed_read_only_query_count(raffle, monkeypatch):
    original = contests._db
    statements = []

    @contextmanager
    def readonly():
        with original() as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.set_trace_callback(statements.append)
            yield conn

    monkeypatch.setattr(contests, "_db", readonly)
    for read in (
        lambda size: contests.participant_state(7001, size=size),
        lambda size: contests.list_tickets(None, size=size),
    ):
        statements.clear()
        assert len(read(1)["tickets"]) == 1
        assert statements[0] == "BEGIN"
        single_count = len(statements)
        statements.clear()
        assert len(read(20)["tickets"]) > 1
        assert len(statements) == single_count
