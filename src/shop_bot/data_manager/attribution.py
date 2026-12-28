"""First invitation and its settlement at signup, shared by Telegram and the web."""
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import logging
import sqlite3

from . import database as db
from . import referral_operations
from .db.gifts import _transfer_gift
from .db.users import _register_user

logger = logging.getLogger(__name__)


@contextmanager
def _transaction():
    # Serialize the eligibility check with registration, gift transfer and token consumption.
    with sqlite3.connect(db.DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        yield conn.cursor()


def _owner(cur, rid):
    if not rid or not 0 < rid < 2**63:
        return None
    row = cur.execute("""
        SELECT telegram_id FROM users WHERE telegram_id =
        COALESCE((SELECT target_id FROM referral_aliases WHERE old_id = ?), ?)
    """, (rid, rid)).fetchone()
    return row[0] if row and row[0] > 0 else None


def _credit(cur, uid, rid):
    """The actual relationship, one-time flag and both balances must agree."""
    if not rid or rid == uid:
        return None
    settings = dict(cur.execute("""
        SELECT key, value FROM bot_settings
        WHERE key IN ('referral_reward_type', 'referral_on_start_referrer_amount',
                      'referral_mode', 'enable_referrals')
    """).fetchall())
    if settings.get("referral_mode", "legacy") != "legacy" or settings.get("enable_referrals") != "true":
        return None
    if (settings.get("referral_reward_type") or "").strip() != "fixed_start_referrer":
        return None
    try:
        amount = Decimal(settings.get("referral_on_start_referrer_amount") or "20").quantize(Decimal(".01"))
        if not amount.is_finite() or amount <= 0:
            return None
    except InvalidOperation:
        logger.warning("Invalid referral start bonus setting")
        return None
    cur.execute("""
        UPDATE users SET referral_start_bonus_received = 1
        WHERE telegram_id = ? AND referred_by = ? AND COALESCE(referral_start_bonus_received, 0) = 0
          AND EXISTS (SELECT 1 FROM users WHERE telegram_id = ?)
    """, (uid, rid, rid))
    if not cur.rowcount:
        return None
    cur.execute("""
        UPDATE users SET referral_balance = COALESCE(referral_balance, 0) + ?,
                         referral_balance_all = COALESCE(referral_balance_all, 0) + ?
        WHERE telegram_id = ?
    """, (float(amount), float(amount), rid))
    referral_operations.record(cur, rid, "start", float(amount))
    return amount


def credit_start_bonus(uid, rid):
    with _transaction() as cur:
        return _credit(cur, uid, rid)


def _intent(cur, uid):
    return cur.execute("""
        SELECT * FROM referral_intents WHERE user_id = ? AND expires_at > CURRENT_TIMESTAMP
    """, (uid,)).fetchone()


def remember_bot_visit(uid, referrer_id=None, gift_code=None):
    """Only the first valid invitation, not a bare /start, starts the 24h clock."""
    with _transaction() as cur:
        if cur.execute("SELECT 1 FROM users WHERE telegram_id = ?", (uid,)).fetchone():
            if referrer_id or gift_code:
                logger.info("Bot invitation: user=%s already registered", uid)
            return gift_code
        cur.execute("DELETE FROM referral_intents WHERE expires_at <= CURRENT_TIMESTAMP")
        first = _intent(cur, uid)
        rid = _owner(cur, referrer_id)
        if rid == uid:
            rid = None
        if referrer_id and not rid:
            logger.info("Bot invitation: user=%s invalid or self referral", uid)
        if gift_code and not cur.execute("""
            SELECT 1 FROM user_gifts WHERE gift_code = ? AND is_activated = 0
            AND (expires_at IS NULL OR expires_at = '' OR datetime(expires_at) > CURRENT_TIMESTAMP)
        """, (gift_code,)).fetchone():
            return gift_code
        if not first and (rid or gift_code):
            cur.execute("""
                INSERT INTO referral_intents (user_id, referrer_id, gift_code, first_gift_code, expires_at)
                VALUES (?, ?, ?, ?, datetime('now', '+24 hours'))
            """, (uid, rid, gift_code, gift_code))
        elif first and gift_code and gift_code != first["gift_code"]:
            # A gift may accompany an earlier referral but cannot replace it.
            cur.execute("UPDATE referral_intents SET gift_code = ? WHERE user_id = ?", (gift_code, uid))
        return gift_code or (first and first["gift_code"])


def _settle(cur, uid, rid, code, eligible, *, first_gift=None):
    """A gift is redeemable by existing accounts too, but cannot reassign them."""
    result = {}
    if code:
        status, gift = _transfer_gift(cur, code, uid)
        result.update(status=status, gift=gift)
    direct = bool(rid)
    if not direct and result.get("status") == "activated":
        rid = result["gift"]["from_user_id"]
        if first_gift and first_gift != code:
            # Redeem only the selected key. A different, still-valid first gift
            # retains attribution without being consumed or earning a start bonus.
            sender = cur.execute("""
                SELECT from_user_id FROM user_gifts WHERE gift_code = ? AND is_activated = 0
                AND (expires_at IS NULL OR expires_at = '' OR datetime(expires_at) > CURRENT_TIMESTAMP)
            """, (first_gift,)).fetchone()
            if sender and sender[0] != uid and _owner(cur, sender[0]):
                rid = sender[0]
    rid = _owner(cur, rid)
    if not rid:
        reason = "invalid_referrer"
    elif rid == uid:
        reason = "self_referral_forbidden"
    elif not eligible:
        reason = "not_eligible"
    else:
        cur.execute("UPDATE users SET referred_by = ? WHERE telegram_id = ? AND referred_by IS NULL", (rid, uid))
        reason = "linked" if cur.rowcount else "already_linked"
        if reason == "linked" and direct:
            result.update(referrer_id=rid, bonus=_credit(cur, uid, rid))
    logger.info("Invitation: user=%s kind=%s referral=%s gift=%s",
                uid, "referral" if direct else "gift", reason, result.get("status"))
    result.setdefault("status", reason)
    return result


def finish_bot_signup(uid, username, gift_code=None):
    """Read persisted state again after captcha; never trust a cached is_new flag."""
    with _transaction() as cur:
        first = _intent(cur, uid)
        created = _register_user(cur, uid, username, None)
        rid = first and first["referrer_id"]
        first_gift = first and first["first_gift_code"]
        code = (first and first["gift_code"]) or gift_code
        if first:
            cur.execute("DELETE FROM referral_intents WHERE user_id = ?", (uid,))
        if rid or code:
            return _settle(cur, uid, rid, code, created and bool(first), first_gift=first_gift)
        return {}


def _pending(cur, token):
    return cur.execute("""
        SELECT *, expires_at <= CURRENT_TIMESTAMP AS expired
        FROM auth_pending_actions WHERE token = ?
    """, (token,)).fetchone()


def _eligible(user, pending):
    # Both dates are server generated. No blanket grace period for existing accounts.
    def utc(value):
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    try:
        registered = utc(user["registration_date"])
        visit = utc(pending["created_at"])
        return visit <= registered <= utc(pending["expires_at"])
    except ValueError:
        return False


def remember_signup(user_id, pending_token):
    """Keep an unverified email signup linked to its invitation, not to a browser."""
    if not pending_token:
        return
    with _transaction() as cur:
        pending = _pending(cur, pending_token)
        user = cur.execute("SELECT registration_date FROM users WHERE telegram_id = ?", (user_id,)).fetchone()
        if user and pending and not pending["expired"] and not pending["consumed_at"] and _eligible(user, pending):
            cur.execute("""
                INSERT OR IGNORE INTO referral_intents (user_id, pending_token, expires_at)
                VALUES (?, ?, ?)
            """, (user_id, pending_token, pending["expires_at"]))


def _complete(cur, uid, user, token):
    action = _pending(cur, token)
    if not action:
        return {"error": "invalid"}
    if action["consumed_at"]:
        if action["consumed_by_user_id"] != uid:
            return {"error": "already_used"}
        return {"already_completed": True, "status": action["result_status"] or "error",
                "action_type": action["action_type"]}
    if action["expired"]:
        return {"error": "expired"}

    rid = action["referrer_id"]
    eligible = _eligible(user, action)
    chosen_first = None
    first_gift = None
    if action["first_token"] and user["referred_by"] is None:
        first = _pending(cur, action["first_token"])
        if first and not first["expired"] and not first["consumed_at"] and _eligible(user, first):
            first_gift = first["gift_code"]
            owner = _owner(cur, first["referrer_id"])
            if owner and owner != uid:
                rid, eligible = owner, True
                chosen_first = first["token"]
    if user["referred_by"] is not None and action["action_type"] == "referral":
        status = "already_linked"
    else:
        result = _settle(cur, uid, rid, action["gift_code"], eligible, first_gift=first_gift)
        status = result["status"]
        if chosen_first and result.get("referrer_id"):
            cur.execute("""
                UPDATE auth_pending_actions SET consumed_at = CURRENT_TIMESTAMP,
                consumed_by_user_id = ?, result_status = 'linked'
                WHERE token = ? AND consumed_at IS NULL AND expires_at > CURRENT_TIMESTAMP
            """, (uid, chosen_first))
    cur.execute("""
        UPDATE auth_pending_actions SET consumed_at = CURRENT_TIMESTAMP,
        consumed_by_user_id = ?, result_status = ? WHERE token = ?
    """, (uid, status, token))
    return {"action_type": action["action_type"], "status": status}


def complete_after_login(user_id, pending_token=None):
    """Settle in one transaction; a transient failure leaves the token retryable."""
    try:
        with _transaction() as cur:
            user = cur.execute("SELECT * FROM users WHERE telegram_id = ?", (user_id,)).fetchone()
            if not user or user["is_banned"]:
                return {"error": "access_denied"}
            first = _intent(cur, user_id)
            if first:
                if first["pending_token"]:
                    saved = first["pending_token"]
                    if saved != pending_token:
                        _complete(cur, user_id, user, saved)
                elif _eligible(user, first):
                    _settle(cur, user_id, first["referrer_id"], first["gift_code"], True,
                            first_gift=first["first_gift_code"])
                cur.execute("DELETE FROM referral_intents WHERE user_id = ?", (user_id,))
            if pending_token:
                return _complete(cur, user_id, user, pending_token)
            return {}
    except (sqlite3.Error, ValueError):
        logger.exception("Invitation settlement failed for user=%s; transaction rolled back", user_id)
        return {"status": "error", "retryable": True}
