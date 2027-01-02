"""Панель возвратов. Все изменения — POST с общей CSRF-защитой панели."""

from __future__ import annotations

import secrets
import time
from collections import deque
from threading import Lock

import bcrypt
import pyotp
from flask import abort, flash, redirect, render_template, request, session, url_for

from shop_bot import support_refund_intake as intake, support_refunds as refunds
from shop_bot.data_manager import database
from shop_bot.support_refund_policy import DECISIONS, GROUNDS, VERSION, RefundError, money, msk

_QUOTE = "support_refund_quote"
_TTL = 300
_attempts = deque()
_lock = Lock()


def _actor():
    if session.get("logged_in") is not True:
        abort(403)
    return session.get("username") or ""


def _totp_enabled():
    return str(database.get_setting("panel_totp_enabled")).lower() in ("1", "true", "yes", "on")


def _authenticate():
    # Повторная проверка, не ещё один способ войти. Для исполнения не принимаем
    # устаревший открытый пароль: панель переводит его в bcrypt при входе.
    with _lock:
        now = time.monotonic()
        while _attempts and _attempts[0] < now - _TTL:
            _attempts.popleft()
        if len(_attempts) >= 5:
            abort(429)
        _attempts.append(now)
    password = request.form.get("password", "").encode()
    stored = (database.get_setting("panel_password") or "").encode()
    try:
        valid = 0 < len(password) <= 72 and bcrypt.checkpw(password, stored)
        if valid and _totp_enabled():
            secret = database.decrypt_managed_bot_token(database.get_setting("panel_totp_secret") or "")
            valid = bool(secret and pyotp.TOTP(secret).verify(request.form.get("totp", ""), valid_window=1))
    except (TypeError, ValueError):
        valid = False
    if not valid:
        abort(403)
    with _lock:
        _attempts.remove(now)


def _confirmation(ticket_id, actor):
    data = session.get(_QUOTE) or {}
    quote = data.get("quote") or {}
    if (
        data.get("expires", 0) > time.time()
        and quote.get("ticket_id") == ticket_id
        and quote.get("actor") == actor
        and refunds.authorized(actor)
        and refunds.mode_allowed(quote.get("mode"))
    ):
        return data
    return None


def context(ticket: dict) -> dict:
    actor = _actor()
    offset = request.args.get("refund_offset", 0, type=int)
    try:
        case = refunds.details(ticket["ticket_id"], offset=max(0, min(100000, offset)))
    except RefundError as exc:
        return {"error": str(exc)}
    confirmation = _confirmation(ticket["ticket_id"], actor)
    if confirmation and (not case["ready"] or confirmation["quote"]["decision_id"] != case["revision"]):
        confirmation = None
    return _display(case, actor, confirmation)


def _display(case, actor, confirmation=None):
    case.update(
        fingerprint=intake.fingerprint(case),
        mode=intake.mode(case),
        choices_labels=DECISIONS,
        grounds=GROUNDS,
        states=refunds.STATES,
        version=VERSION,
        allowed=refunds.authorized(actor),
        enabled=refunds.enabled(),
        sandbox=refunds.sandbox(),
        needs_login=not actor or actor != database.get_setting("panel_login"),
        totp=_totp_enabled(),
        confirmation=confirmation,
    )
    return case


def _preview(ticket_id, actor, mode, revision):
    session.pop(_QUOTE, None)
    quote = refunds.preview(ticket_id, actor, mode, revision)
    # На последнем шаге не читаем из формы ни сумму, ни получателя.
    session[_QUOTE] = {
        "quote": quote,
        "expires": time.time() + _TTL,
        "nonce": secrets.token_urlsafe(24),
    }


def _prepare(actor, **target):
    if not refunds.authorized(actor):
        abort(403)
    form = request.form
    fields = {"csrf_token", "revision", "ground", "checked", "amount", "reason", "receipt_reference",
              "mode", "snapshot"}
    if any(k not in fields or len(form.getlist(k)) != 1 for k in form):
        abort(400)
    ticket_id, revision, mode = intake.prepare(actor, form, **target)
    try:
        _preview(ticket_id, actor, mode, revision)
    except RefundError as exc:
        flash(f"Решение сохранено. Деньги не отправлены. {exc}", "warning")
    return ticket_id


def register(app, login_required, common_data):
    app.add_template_filter(money, "refund_money")
    app.add_template_filter(msk, "refund_msk")
    app.jinja_env.globals["refund_buttons"] = intake.buttons

    @app.route("/support/transactions/<int:transaction_id>/refund", methods=["GET", "POST"])
    @login_required
    def transaction_refund(transaction_id):
        actor = _actor()
        if not 0 < transaction_id < 2**63:
            abort(404)
        if request.method == "POST":
            try:
                ticket_id = _prepare(actor, transaction_id=transaction_id)
            except RefundError as exc:
                flash(str(exc), "warning")
                return redirect(url_for("transaction_refund", transaction_id=transaction_id), 303)
        else:
            try:
                case = intake.transaction_details(transaction_id)
            except RefundError:
                abort(404)
            ticket_id = case["ticket_id"]
            if not ticket_id:
                return render_template("transaction_refund.html", refund=_display(case, actor), **common_data())
        return redirect(url_for("support_ticket_page", ticket_id=ticket_id, _anchor="refund"), 303)

    @app.post("/support/<int:ticket_id>/refund/<action>")
    @login_required
    def support_refund_action(ticket_id, action):
        actor = _actor()
        if not 0 < ticket_id < 2**63:
            abort(404)
        form = request.form
        if (
            any(len(form.getlist(key)) != 1 for key in form)
            or {"provider_id", "provider", "merchant", "user_id", "currency"} & form.keys()
            or ("payment_id" in form and action != "bind")
            or ("amount" in form and action not in ("decision", "prepare"))
        ):
            abort(400)
        if (action in ("preview", "execute") or form.get("choice") == "approve") and not refunds.authorized(
            actor
        ):
            abort(403)
        name = actor or database.get_setting("panel_login") or "panel"
        try:
            if action == "bind":
                refunds.bind_payment(ticket_id, name, form.get("payment_id", ""))
                flash("Оплата привязана. Проверьте основание и сумму.", "success")
            elif action == "decision":
                refunds.decide(ticket_id, name, form)
                session.pop(_QUOTE, None)
                flash("Решение записано. Деньги не отправлялись.", "success")
            elif action == "prepare":
                _prepare(actor, ticket_id=ticket_id)
            elif action == "preview":
                _preview(ticket_id, actor, form.get("mode"), form.get("revision"))
            elif action == "execute":
                data = _confirmation(ticket_id, actor)
                if not data or data["nonce"] != form.get("nonce") or form.get("confirm") != "yes":
                    abort(403)
                _authenticate()
                session.pop(_QUOTE, None)
                state = refunds.execute(
                    data["quote"],
                    actor,
                    reference=form.get("reference", ""),
                    evidence=form.get("evidence", ""),
                    original=form.get("original", ""),
                    original_confirmed=form.get("confirm_original") == "yes",
                )
                prefix = "Тест ЮKassa · " if data["quote"]["mode"] == refunds.SANDBOX else ""
                flash(prefix + refunds.STATES[state], "success" if state == "succeeded" else "warning")
            elif action == "reconcile":
                state = refunds.reconcile(form.get("operation_id"), ticket_id=ticket_id, actor=name)
                flash(refunds.STATES[state], "info")
            elif action == "cancel":
                session.pop(_QUOTE, None)
            else:
                abort(404)
        except RefundError as exc:
            flash(str(exc), "warning")
        query = {
            k: request.args[k]
            for k in ("status", "category", "sort", "dir", "q", "region", "operator", "program", "page")
            if k in request.args
        }
        return redirect(url_for("support_ticket_page", ticket_id=ticket_id, _anchor="refund", **query), 303)
