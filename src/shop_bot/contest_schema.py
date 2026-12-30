"""Atomic upgrade from contest-local numbers to shared tickets."""

import json

SCHEMA = """
CREATE TABLE IF NOT EXISTS raffle_contests (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL, description TEXT NOT NULL, prizes TEXT NOT NULL, help_text TEXT NOT NULL,
    purchase_tickets INTEGER NOT NULL, gift_tickets INTEGER NOT NULL, invite_tickets INTEGER NOT NULL,
    winner_count INTEGER NOT NULL,
    starts_at INTEGER NOT NULL, ends_at INTEGER NOT NULL, draw_at INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0, drawn_at INTEGER
);
CREATE TABLE IF NOT EXISTS raffle_events (
    payment_id TEXT PRIMARY KEY, contest_id INTEGER NOT NULL REFERENCES raffle_contests(id),
    buyer_id INTEGER NOT NULL, action TEXT NOT NULL, awarded_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS raffle_tickets (
    number INTEGER PRIMARY KEY AUTOINCREMENT, contest_id INTEGER NOT NULL REFERENCES raffle_contests(id),
    user_id INTEGER NOT NULL, payment_id TEXT NOT NULL REFERENCES raffle_events(payment_id),
    reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'participating'
);
CREATE INDEX IF NOT EXISTS raffle_tickets_owner ON raffle_tickets(contest_id, user_id, number);
CREATE TABLE IF NOT EXISTS raffle_winners (
    contest_id INTEGER NOT NULL REFERENCES raffle_contests(id), place INTEGER NOT NULL,
    ticket INTEGER NOT NULL REFERENCES raffle_tickets(number), user_id INTEGER NOT NULL,
    PRIMARY KEY (contest_id, place), UNIQUE (contest_id, user_id)
);
"""

# Preserve labels already shown to users. Only historical numbers are scoped to one contest.
NUMBERING_AND_NOTICES = """
CREATE TABLE IF NOT EXISTS raffle_ticket_numbers (
    ticket_id INTEGER PRIMARY KEY REFERENCES raffle_tickets(number),
    contest_id INTEGER NOT NULL REFERENCES raffle_contests(id),
    label INTEGER NOT NULL,
    UNIQUE (contest_id, label)
);
INSERT OR IGNORE INTO raffle_ticket_numbers(ticket_id, contest_id, label)
    SELECT number, contest_id, number FROM raffle_tickets;
CREATE TABLE IF NOT EXISTS raffle_draw_notices (
    contest_id INTEGER PRIMARY KEY REFERENCES raffle_contests(id),
    retry_at INTEGER NOT NULL,
    sent_at INTEGER
);
"""


def _table_columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _ensure_ticket_rules(conn):
    columns = _table_columns(conn, "raffle_contests")
    if columns and "ticket_rules_set" not in columns:
        conn.execute(
            "ALTER TABLE raffle_contests ADD COLUMN ticket_rules_set INTEGER NOT NULL DEFAULT 0"
        )
    conn.execute("""CREATE TABLE IF NOT EXISTS raffle_ticket_rules (
            contest_id INTEGER NOT NULL REFERENCES raffle_contests(id),
            scope TEXT NOT NULL,
            host_name TEXT NOT NULL DEFAULT '',
            plan_id INTEGER NOT NULL DEFAULT 0,
            tickets INTEGER NOT NULL,
            PRIMARY KEY (contest_id, scope, host_name, plan_id)
        )""")


def _ensure_ticket_storage(conn):
    ticket_columns = _table_columns(conn, "raffle_tickets")
    if ticket_columns and "status" not in ticket_columns:
        conn.execute(
            "ALTER TABLE raffle_tickets ADD COLUMN status TEXT NOT NULL DEFAULT 'participating'"
        )
        conn.execute(
            "UPDATE raffle_tickets SET status='won' WHERE number IN (SELECT ticket FROM raffle_winners)"
        )
        conn.execute(
            """UPDATE raffle_tickets SET status='not_participating'
               WHERE status='participating'
                 AND contest_id IN (SELECT id FROM raffle_contests WHERE drawn_at IS NOT NULL)"""
        )
    user_columns = _table_columns(conn, "users")
    if user_columns and "phone" not in user_columns:
        conn.execute("ALTER TABLE users ADD COLUMN phone TEXT")


# contest_id on events/numbers/tickets remains the original provenance, never
# the source of truth for eligibility. In particular two legacy #1s stay distinct.
SHARED = """
DROP INDEX IF EXISTS raffle_only_one_enabled;
ALTER TABLE raffle_contests ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;
ALTER TABLE raffle_contests ADD COLUMN archived INTEGER NOT NULL DEFAULT 0;
ALTER TABLE raffle_contests ADD COLUMN cancelled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE raffle_contests ADD COLUMN legacy_invites INTEGER NOT NULL DEFAULT 1;
ALTER TABLE raffle_contests ADD COLUMN sources TEXT NOT NULL DEFAULT '["new","extend","gift","invite"]';
ALTER TABLE raffle_contests ADD COLUMN hosts TEXT NOT NULL DEFAULT '[]';
ALTER TABLE raffle_contests ADD COLUMN plans TEXT NOT NULL DEFAULT '[]';
ALTER TABLE raffle_contests ADD COLUMN prize_places TEXT NOT NULL DEFAULT '[]';
CREATE TABLE raffle_entries (
    contest_id INTEGER NOT NULL REFERENCES raffle_contests(id),
    ticket_id INTEGER NOT NULL REFERENCES raffle_tickets(number),
    excluded INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(contest_id,ticket_id)
);
INSERT INTO raffle_entries(contest_id,ticket_id) SELECT contest_id,number FROM raffle_tickets;
CREATE INDEX raffle_entries_by_ticket ON raffle_entries(ticket_id,contest_id);
CREATE INDEX raffle_labels ON raffle_ticket_numbers(label);
CREATE INDEX raffle_by_user ON raffle_tickets(user_id,number);
CREATE INDEX raffle_by_payment ON raffle_tickets(payment_id);
CREATE TABLE raffle_history (
    id INTEGER PRIMARY KEY, created_at INTEGER NOT NULL, actor TEXT NOT NULL,
    action TEXT NOT NULL, contest_id INTEGER, label INTEGER, details TEXT NOT NULL
);
CREATE TABLE raffle_policy (
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL,
    rules TEXT NOT NULL, legacy INTEGER NOT NULL, gift_tickets INTEGER NOT NULL,
    invite_tickets INTEGER NOT NULL, extend_tickets INTEGER
);
CREATE TABLE raffle_processed (
    payment_id TEXT PRIMARY KEY, buyer_id INTEGER NOT NULL, action TEXT NOT NULL,
    event_at INTEGER NOT NULL, decision TEXT NOT NULL, details TEXT NOT NULL
);
INSERT INTO raffle_processed SELECT payment_id,buyer_id,action,awarded_at,'legacy','{}' FROM raffle_events;
CREATE TABLE raffle_refunds(payment_id TEXT PRIMARY KEY,created_at INTEGER NOT NULL);
ALTER TABLE raffle_winners RENAME TO raffle_previous_winners;
CREATE TABLE raffle_winners (
    contest_id INTEGER NOT NULL, place INTEGER NOT NULL CHECK(place>0),
    ticket INTEGER NOT NULL UNIQUE, user_id INTEGER NOT NULL,
    prize TEXT NOT NULL, issued_at INTEGER,
    PRIMARY KEY(contest_id, place),
    FOREIGN KEY(contest_id,ticket) REFERENCES raffle_entries(contest_id,ticket_id)
);
INSERT INTO raffle_winners(contest_id,place,ticket,user_id,prize)
    SELECT w.contest_id,w.place,w.ticket,w.user_id,
        CASE WHEN c.winner_count=1 AND c.prizes<>'' THEN c.prizes ELSE 'Приз за '||w.place||' место' END
    FROM raffle_previous_winners w JOIN raffle_contests c ON c.id=w.contest_id;
DROP TABLE raffle_previous_winners;
UPDATE raffle_tickets SET status='won' WHERE number IN (SELECT ticket FROM raffle_winners);
CREATE TABLE IF NOT EXISTS raffle_winner_notices (
    contest_id INTEGER, user_id INTEGER, place INTEGER, ticket INTEGER, bot_done INTEGER, email_done INTEGER
);
ALTER TABLE raffle_winner_notices RENAME TO raffle_previous_notices;
CREATE TABLE raffle_winner_notices (
    contest_id INTEGER NOT NULL, user_id INTEGER NOT NULL, place INTEGER NOT NULL,
    ticket INTEGER PRIMARY KEY, bot_done INTEGER NOT NULL DEFAULT 0,
    email_done INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0
);
INSERT INTO raffle_winner_notices(contest_id,user_id,place,ticket,bot_done,email_done)
    SELECT contest_id,user_id,place,ticket,bot_done,email_done FROM raffle_previous_notices;
DROP TABLE raffle_previous_notices;
CREATE VIEW raffle_pool AS
    SELECT e.contest_id,e.ticket_id,n.label,t.user_id,
        CASE WHEN t.status<>'participating' THEN t.status
             WHEN e.excluded OR c.drawn_at IS NOT NULL OR c.cancelled THEN 'not_participating'
             ELSE 'participating' END AS status
    FROM raffle_entries e
    JOIN raffle_tickets t ON t.number=e.ticket_id
    JOIN raffle_ticket_numbers n ON n.ticket_id=e.ticket_id
    JOIN raffle_contests c ON c.id=e.contest_id;
"""


def _seed_policy(conn):
    # There could be at most one live contest before this migration. Draft
    # and past rules stay in the old tables; never sum or take their maximum.
    current = conn.execute(
        "SELECT * FROM raffle_contests WHERE enabled=1 AND drawn_at IS NULL"
    ).fetchone()
    rules = [{"scope": "all", "host_name": "", "plan_id": 0, "tickets": 1}]
    legacy = False
    gift = invite = 2
    if current:
        gift, invite = current["gift_tickets"], current["invite_tickets"]
        legacy = not current["ticket_rules_set"]
        if legacy:
            rules[0]["tickets"] = int(current["purchase_tickets"] > 0)
        else:
            rules = [
                dict(r)
                for r in conn.execute(
                    "SELECT scope,host_name,plan_id,tickets FROM raffle_ticket_rules WHERE contest_id=?",
                    (current["id"],),
                )
            ]
    conn.execute(
        "INSERT INTO raffle_policy VALUES (1,1,?,?,?,?,NULL)",
        (json.dumps(rules), int(legacy), gift, invite),
    )
    for row in conn.execute("SELECT id,prizes,winner_count FROM raffle_contests"):
        prizes = row["prizes"].splitlines()
        if len(prizes) != row["winner_count"]:
            prizes = [f"Приз за {i+1} место" for i in range(row["winner_count"])]
        conn.execute(
            "UPDATE raffle_contests SET prize_places=? WHERE id=?",
            (json.dumps(prizes), row["id"]),
        )


def migrate(conn):
    def ready():
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='raffle_entries'"
        ).fetchone()

    if ready():
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if ready():
            return
        # sqlite3.executescript would commit before DDL, breaking rollback.
        for statement in (SCHEMA + NUMBERING_AND_NOTICES).split(";"):
            if statement.strip():
                conn.execute(statement)
        _ensure_ticket_storage(conn)
        _ensure_ticket_rules(conn)
        if conn.execute(
            """SELECT 1 FROM raffle_tickets t LEFT JOIN raffle_ticket_numbers n
                           ON n.ticket_id=t.number AND n.contest_id=t.contest_id
                           WHERE n.label IS NULL LIMIT 1"""
        ).fetchone():
            raise ValueError(
                "Невозможно однозначно восстановить старые номера билетов."
            )
        for statement in SHARED.split(";"):
            if statement.strip():
                conn.execute(statement)
        _seed_policy(conn)
