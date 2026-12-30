"""Read-only views of contests, shared by the participant and admin interfaces."""

from contextlib import contextmanager


@contextmanager
def _snapshot():
    """Read switches, counts, page rows and results from the same SQLite snapshot."""
    with core._db() as conn:
        conn.execute("BEGIN")
        yield conn


def _pagination(total, page, size, *, first):
    pages = max(1, (total + size - 1) // size)
    page = max(first, min(int(page or first), first + pages - 1))
    return page, pages, (page - first) * size


def _visible(conn):
    return core.module_enabled(conn) and not core._ui_hidden(conn)


def _status_text(status):
    return core.TICKET_STATUSES.get(status, core.TICKET_STATUSES["not_participating"])


def _username(conn):
    # Some installations only have the telegram_id and phone columns.
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
    return "COALESCE(u.username,'')" if "username" in columns else "''"


def _admin_contests(conn):
    rows = conn.execute("""SELECT c.*, COALESCE(t.ticket_count,0) AS ticket_count,
                  COALESCE(t.participant_count,0) AS participant_count
           FROM raffle_contests c
           LEFT JOIN (
               SELECT contest_id, COUNT(*) AS ticket_count,
                      COUNT(DISTINCT user_id) AS participant_count
               FROM raffle_pool WHERE status<>'deleted' GROUP BY contest_id
           ) t ON t.contest_id=c.id
           ORDER BY c.enabled DESC, c.id DESC""")
    return [core._decode_contest(row) for row in rows]


def admin_contest_rows():
    with _snapshot() as conn:
        return _admin_contests(conn)


def admin_state(contest_id=None):
    with _snapshot() as conn:
        items = _admin_contests(conn)
        selected = next((c for c in items if contest_id is None or c["id"] == contest_id), None)
        if selected is None:
            return items, None, (0, 0), []
        winners = conn.execute(
            f"""SELECT w.place, n.label AS ticket, w.user_id, w.ticket AS ticket_id,
                       w.prize, w.issued_at, COALESCE(d.bot_done,0) AS bot_done,
                       COALESCE(d.email_done,0) AS email_done,
                       COALESCE(u.phone,'') AS phone, {_username(conn)} AS username
                FROM raffle_winners w
                JOIN raffle_ticket_numbers n ON n.ticket_id=w.ticket
                LEFT JOIN users u ON u.telegram_id=w.user_id
                LEFT JOIN raffle_winner_notices d
                    ON d.contest_id=w.contest_id AND d.ticket=w.ticket
                WHERE w.contest_id=? ORDER BY w.place""",
            (selected["id"],),
        ).fetchall()
        counts = (selected["ticket_count"], selected["participant_count"])
        return items, selected, counts, winners


def ticket_status_counts(contest_id):
    with _snapshot() as conn:
        counts = dict.fromkeys(core.TICKET_STATUSES, 0)
        for row in conn.execute(
            """SELECT status, COUNT(*) AS n FROM raffle_pool
               WHERE contest_id=? AND status<>'deleted' GROUP BY status""",
            (contest_id,),
        ):
            counts[row["status"]] = row["n"]
        return counts


def history(page=1, query=""):
    text = str(query or "").strip()
    where, params = "", ()
    if text:
        where = """WHERE CAST(label AS TEXT)=? OR CAST(contest_id AS TEXT)=?
                   OR actor LIKE ? OR action LIKE ? OR details LIKE ?"""
        params = (text.lstrip("#"), text, *([f"%{text}%"] * 3))
    with _snapshot() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM raffle_history {where}", params).fetchone()[0]
        page, pages, offset = _pagination(total, page, 20, first=1)
        rows = conn.execute(
            f"""SELECT created_at, actor, action, contest_id, label, details
                FROM raffle_history {where} ORDER BY created_at DESC, id DESC
                LIMIT 20 OFFSET ?""",
            (*params, offset),
        )
        return {"rows": [dict(row) for row in rows], "page": page, "pages": pages, "total": total}


# A ticket's number and payment belong to its original award, not to each
# contest it enters. Scope by raffle_pool only when looking at one contest.
_TICKETS = """
    FROM raffle_tickets t
    JOIN raffle_ticket_numbers n ON n.ticket_id=t.number
    JOIN raffle_events e ON e.payment_id=t.payment_id
    LEFT JOIN raffle_winners w ON w.ticket=t.number AND w.user_id=t.user_id
    LEFT JOIN raffle_contests wc ON wc.id=w.contest_id
"""
_WIN_FIELDS = "w.contest_id, wc.title, w.place, w.prize, w.issued_at"

# A reserved win changes the ticket globally. It must not reveal the result
# through a second entry (including an older contest that is already closed).
# Reconstruct the entry's public state until the winning contest publishes.
_PUBLIC_POOL = """
    (SELECT p.ticket_id, p.contest_id, p.label, p.user_id, c.enabled, c.drawn_at,
            p.status='deleted' AS deleted,
            CASE WHEN wc.drawn_at IS NOT NULL AND w.contest_id=p.contest_id THEN 'won'
                 WHEN wc.drawn_at IS NOT NULL THEN 'not_participating'
                 WHEN p.status<>'won' THEN p.status
                 WHEN w.ticket IS NULL OR c.drawn_at IS NOT NULL OR e.excluded
                      THEN 'not_participating'
                 ELSE 'participating' END AS status
     FROM raffle_pool p
     JOIN raffle_entries e ON e.ticket_id=p.ticket_id AND e.contest_id=p.contest_id
     JOIN raffle_contests c ON c.id=p.contest_id
     LEFT JOIN raffle_winners w ON w.ticket=p.ticket_id AND w.user_id=p.user_id
     LEFT JOIN raffle_contests wc ON wc.id=w.contest_id
     WHERE c.cancelled=0 AND (c.archived=0 OR c.drawn_at IS NOT NULL))
"""
# Live contests list only entries still in play. Keep historical memberships
# available in the ticket detail, and all non-deleted entries in past draws.
_CONTEST_LIST = "NOT p.deleted AND (p.drawn_at IS NOT NULL OR p.status='participating')"
_ACTIVE = f"""EXISTS (
    SELECT 1 FROM {_PUBLIC_POOL} a
    WHERE a.ticket_id=t.number AND a.enabled=1 AND a.drawn_at IS NULL
      AND a.status='participating')"""
_PUBLIC_STATUS = f"""CASE WHEN wc.drawn_at IS NOT NULL THEN 'won'
                          WHEN t.status NOT IN ('participating','won') THEN t.status
                          WHEN {_ACTIVE} THEN 'participating'
                          ELSE 'not_participating' END"""


def _ticket_scope(contest_id, *, public):
    if contest_id is None:
        return _TICKETS, _PUBLIC_STATUS if public else "t.status", []
    pool = _PUBLIC_POOL if public else "raffle_pool"
    join = f" JOIN {pool} p ON p.ticket_id=t.number AND p.contest_id=?"
    return _TICKETS + join, "p.status", [contest_id]


def _ticket_links(conn, tickets, *, public):
    """Enrich a page in one batch, never by looking up a displayed label."""
    by_id = {ticket["id"]: ticket for ticket in tickets}
    if not by_id:
        return
    marks = ",".join("?" for _ in by_id)
    pool = _PUBLIC_POOL if public else "raffle_pool"
    rows = conn.execute(
        f"""SELECT p.ticket_id, c.id, c.title, p.status
            FROM {pool} p JOIN raffle_contests c ON c.id=p.contest_id
            WHERE p.ticket_id IN ({marks}) AND p.status<>'deleted'
            ORDER BY c.enabled DESC, c.id DESC""",
        tuple(by_id),
    )
    for row in rows:
        by_id[row["ticket_id"]]["contests"].append(
            {
                "id": row["id"],
                "title": row["title"],
                "status" if public else "status_text": _status_text(row["status"]),
            }
        )


def _win(row):
    return {key: row[key] for key in ("contest_id", "title", "place", "prize", "issued_at")}


def _ticket(row, *, public):
    status = row["status"]
    win = None
    if row["contest_id"] is not None and (not public or row["drawn_at"] is not None):
        win = _win(row)
        if public:
            win.update(ticket_id=row["id"], label=row["label"])
    ticket = {
        "id": row["id"],
        "label": row["label"],
        "reason": core.TICKET_REASONS.get(row["reason"], row["reason"]),
        "awarded_at": row["awarded_at"],
        "status": _status_text(status) if public else status,
        "contests": [],
        "win": win,
    }
    if not public:
        ticket.update(
            user_id=row["user_id"],
            username=row["username"],
            phone=row["phone"],
            payment_id=row["payment_id"],
            status_text=_status_text(status),
        )
    return ticket


def _ticket_page(conn, source, status_sql, params, page, size, *, public, order, extra=""):
    total = conn.execute(f"SELECT COUNT(*) {source}", params).fetchone()[0]
    page, pages, offset = _pagination(total, page, size, first=0 if public else 1)
    rows = conn.execute(
        f"""SELECT t.number AS id, n.label, t.reason, e.awarded_at, {status_sql} AS status,
                   {_WIN_FIELDS}, wc.drawn_at {extra}
            {source} ORDER BY {order} LIMIT ? OFFSET ?""",
        (*params, size, offset),
    )
    tickets = [_ticket(row, public=public) for row in rows]
    _ticket_links(conn, tickets, public=public)
    return tickets, total, page, pages


def list_tickets(contest_id=None, page=1, query="", size=10, status=""):
    text = str(query or "").strip()
    status = str(status or "").strip()
    if status not in core.TICKET_STATUSES:
        status = ""
    with _snapshot() as conn:
        username = _username(conn)
        source, status_sql, params = _ticket_scope(contest_id, public=False)
        source += f" LEFT JOIN users u ON u.telegram_id=t.user_id WHERE {status_sql}<>'deleted'"
        if text.startswith("#") and text[1:].isdigit():
            source += " AND CAST(n.label AS TEXT)=?"
            params.append(text[1:])
        elif text:
            like = f"%{text}%"
            source += f""" AND (CAST(n.label AS TEXT)=? OR CAST(t.user_id AS TEXT) LIKE ?
                           OR u.phone LIKE ? OR {username} LIKE ? OR t.payment_id LIKE ?)"""
            params.extend((text, like, like, like, like))
        if status:
            source += f" AND {status_sql}=?"
            params.append(status)
        tickets, total, page, pages = _ticket_page(
            conn,
            source,
            status_sql,
            params,
            page,
            max(1, int(size or 10)),
            public=False,
            order="n.label, t.number",
            extra=f", t.user_id, t.payment_id, COALESCE(u.phone,'') AS phone, {username} AS username",
        )
        return {
            "tickets": tickets,
            "page": page,
            "pages": pages,
            "total": total,
            "query": text,
            "status": status,
        }


def _catalog(conn, user_id):
    # Compute only this owner's counts. A disabled draft must not become visible
    # merely because a different person has tickets in it.
    return conn.execute(
        f"""SELECT c.*, COALESCE(own.n,0) AS count
           FROM raffle_contests c
           LEFT JOIN (
               SELECT contest_id, COUNT(*) AS n FROM {_PUBLIC_POOL} p
               WHERE user_id=? AND {_CONTEST_LIST} GROUP BY contest_id
           ) own ON own.contest_id=c.id
           WHERE c.cancelled=0 AND (c.archived=0 OR c.drawn_at IS NOT NULL)
             AND (c.enabled=1 OR c.drawn_at IS NOT NULL OR own.n>0)
           ORDER BY c.enabled DESC, c.id DESC""",
        (user_id,),
    ).fetchall()


def _summary(row):
    return {
        key: row[key]
        for key in (
            "id",
            "title",
            "starts_at",
            "ends_at",
            "draw_at",
            "drawn_at",
            "enabled",
            "count",
            "prizes",
        )
    }


def _contest_wins(conn, user_id, contest_id):
    rows = conn.execute(
        f"""SELECT {_WIN_FIELDS}, n.label, t.number AS ticket_id {_TICKETS}
            WHERE t.user_id=? AND w.contest_id=? AND wc.drawn_at IS NOT NULL
            ORDER BY w.place""",
        (user_id, contest_id),
    )
    return [dict(row) for row in rows]


def can_claim(user_id, ticket_id=None):
    with _snapshot() as conn:
        if not _visible(conn):
            return False
        return (
            conn.execute(
                """SELECT 1 FROM raffle_winners w
               JOIN raffle_contests c ON c.id=w.contest_id
               JOIN raffle_tickets t ON t.number=w.ticket AND t.user_id=w.user_id
               WHERE w.user_id=? AND c.drawn_at IS NOT NULL AND w.issued_at IS NULL
                 AND (? IS NULL OR w.ticket=?) LIMIT 1""",
                (user_id, ticket_id, ticket_id),
            ).fetchone()
            is not None
        )


def participant_state(user_id, contest_id=None, *, page=0, size=20, view="contest", ticket_id=None):
    """Only the authenticated user's tickets, memberships and published wins."""
    if view not in {"contest", "tickets", "wins", "ticket", "active"}:
        return None
    with _snapshot() as conn:
        if not _visible(conn):
            return None
        catalog = _catalog(conn, user_id)
        selected = next((c for c in catalog if contest_id is None or c["id"] == contest_id), None)
        if selected is None:
            return None
        source, status_sql, params = _ticket_scope(
            selected["id"] if view == "contest" else None, public=True
        )
        source += " WHERE t.user_id=?"
        params.append(user_id)
        order = "n.label, t.number"
        if view == "ticket":
            source += " AND t.number=? AND (t.status<>'deleted' OR wc.drawn_at IS NOT NULL)"
            params.append(ticket_id)
        elif view == "wins":
            source += " AND wc.drawn_at IS NOT NULL"
            order = "wc.drawn_at DESC, wc.id DESC, w.place"
        elif view == "active":
            source += f" AND {_ACTIVE}"
        elif view == "contest":
            source += f" AND {_CONTEST_LIST}"
        else:
            source += " AND t.status<>'deleted'"
        tickets, count, page, pages = _ticket_page(
            conn,
            source,
            status_sql,
            params,
            page,
            max(1, int(size or 20)),
            public=True,
            order=order,
        )
        if view == "ticket" and not tickets:
            return None
        if view == "contest":
            wins = _contest_wins(conn, user_id, selected["id"])
        else:
            wins = [ticket["win"] for ticket in tickets if ticket["win"]]
        return {
            "contests": [_summary(row) for row in catalog],
            "contest": {
                **_summary(selected),
                "description": selected["description"],
                "help_text": selected["help_text"],
                "rule_lines": core._rule_lines(conn, core._decode_contest(selected)),
            },
            "tickets": tickets,
            "page": page,
            "pages": pages,
            "count": count,
            "wins": wins,
        }


def public_state(user_id, page=0, size=20):
    state = participant_state(user_id, page=page, size=size)
    if not state:
        return None, 0, 0, 1, [], []
    return (
        state["contest"],
        state["count"],
        state["page"],
        state["pages"],
        [ticket["label"] for ticket in state["tickets"]],
        [win["label"] for win in state["wins"]],
    )


def user_ticket_statuses(user_id, contest_id):
    with _snapshot() as conn:
        if not _visible(conn):
            return {}
        rows = conn.execute(
            f"""SELECT label, status FROM {_PUBLIC_POOL}
                WHERE user_id=? AND contest_id=? AND status<>'deleted'""",
            (user_id, contest_id),
        )
        return {str(row["label"]): _status_text(row["status"]) for row in rows}


def user_winning_tickets(user_id, contest_id):
    with _snapshot() as conn:
        if not _visible(conn):
            return []
        return [win["label"] for win in _contest_wins(conn, user_id, contest_id)]


# contests re-exports these functions. Allow either module to be imported first.
from shop_bot import contests as core
