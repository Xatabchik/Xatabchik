"""Pending invitations across web signup, Telegram confirmation and browser retries."""
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import insert_gift_key, insert_user, issue_auth_token, make_telegram_init_data


@pytest.mark.parametrize("resume", [False, True])
def test_email_invitation_survives_interrupted_signup(temp_db, app_client, no_smtp, resume):
    insert_user(temp_db.DB_FILE, 401)
    pending = temp_db.create_pending_action("referral", referrer_id=401)
    credentials = {"email": "invited@example.com", "password": "Signup123!"}
    registered = app_client.post("/api/auth/email/register", json={**credentials, "pending_token": pending})
    assert registered.json()["requires_verification"]
    uid = temp_db.get_user_by_email(credentials["email"])["telegram_id"]
    assert temp_db.get_user(uid)["referred_by"] is None
    assert not app_client.post("/api/auth/email/login", json={**credentials, "pending_token": pending}).json()["ok"]
    assert not temp_db.get_pending_action(pending)["consumed_at"]

    verify = {"email": credentials["email"], "code": no_smtp[credentials["email"]]}
    if resume:
        # No URL, no original cookies and no browser-supplied invitation on resume.
        app_client = TestClient(app_client.app)
    else:
        verify["pending_token"] = pending
    assert app_client.post("/api/auth/email/verify", json=verify).json()["ok"]
    assert temp_db.get_user(uid)["referred_by"] == 401
    assert temp_db.get_pending_action(pending)["consumed_by_user_id"] == uid


def test_email_existing_account_needs_successful_login_to_activate_gift(temp_db, app_client, no_smtp):
    insert_user(temp_db.DB_FILE, 402)
    gift, _ = insert_gift_key(temp_db.DB_FILE, from_user_id=402, gift_code="email-auth")
    credentials = {"email": "existing@example.com", "password": "Existing123!"}
    uid = temp_db.create_user_by_email(**credentials)["telegram_id"]
    assert temp_db.mark_email_verified(uid)
    pending = temp_db.create_pending_action("gift", gift_code="email-auth")
    payload = {**credentials, "pending_token": pending}
    assert app_client.post("/api/auth/email/register", json=payload).json()["requires_verification"]
    assert not app_client.post("/api/auth/email/login", json={**payload, "password": "wrong"}).json()["ok"]
    assert app_client.post("/api/auth/email/login", json=credentials).json()["ok"]
    assert not temp_db.get_pending_action(pending)["consumed_at"]
    assert app_client.post("/api/auth/email/login", json=payload).json()["ok"]
    assert temp_db.get_user_gift(gift)["activated_by_user_id"] == uid
    assert temp_db.get_user(uid)["referred_by"] is None


def test_signed_telegram_signup_requires_live_pending_action(temp_db, app_client):
    insert_user(temp_db.DB_FILE, 403)
    pending = temp_db.create_pending_action("referral", referrer_id=403)
    expired = temp_db.create_pending_action("referral", referrer_id=403, ttl_hours=-1)
    signed = make_telegram_init_data(404)
    payload = {"init_data": signed, "pending_token": pending, "user_id": 403}
    assert app_client.post("/api/auth/telegram-direct", json=payload).status_code == 401
    assert app_client.post("/api/auth/token", json={**payload, "init_data": signed + "bad"}).status_code == 401
    for invalid in (None, "invalid", expired):
        assert app_client.post("/api/auth/token", json={**payload, "pending_token": invalid}).status_code == 401
    assert not temp_db.get_user(404)
    assert not temp_db.get_pending_action(pending)["consumed_at"]
    response = app_client.post("/api/auth/token", json=payload)
    user = temp_db.get_user_by_auth_token(response.cookies["auth_token"])
    assert user["telegram_id"] == 404 and user["referred_by"] == 403
    assert temp_db.get_pending_action(pending)["consumed_by_user_id"] == 404
    # Same signed identity can reuse the session and replay the terminal outcome.
    assert app_client.post("/api/auth/telegram-direct", json=payload).json()["token"] == response.json()["token"]
    replay = app_client.post("/api/webapp/pending-actions/complete", json={"pending_token": pending})
    assert replay.json()["ok"] and replay.json()["status"] == "linked"


def test_bot_confirmation_persists_invitation_and_is_one_shot(temp_db, app_client):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("ALTER TABLE webapp_auth_requests DROP COLUMN pending_token")
    pending = temp_db.create_pending_action("referral", referrer_id=405)
    response = app_client.get("/api/auth/request-token", params={"pending_token": pending})
    token = response.json()["token"]
    assert pending not in response.json()["auth_url"]
    assert temp_db.get_webapp_pending_token(token) == pending
    assert temp_db.confirm_webapp_auth_request(token, 406, username="recipient")
    assert not temp_db.confirm_webapp_auth_request(token, 407, username="other")
    assert not temp_db.get_user(407)
    assert temp_db.get_user(406)["username"] == "recipient"
    url = f"/api/auth/check-token/{token}"
    assert not TestClient(app_client.app).get(url).json()["authorized"]
    assert app_client.get(url).json()["user_id"] == 406
    assert not app_client.get(url).json()["authorized"]
    assert temp_db.get_webapp_pending_token(token) is None


def test_bot_login_does_not_issue_unpersisted_deep_link(temp_db, app_client, monkeypatch):
    monkeypatch.setattr(temp_db, "create_webapp_auth_request", lambda *args: False)
    response = app_client.get("/api/auth/request-token", params={"pending_token": "pending"})
    assert response.status_code == 503
    assert "auth_url" not in response.json() and "auth_login" not in response.cookies


def test_bot_confirmation_rolls_back_if_registration_fails(temp_db, monkeypatch):
    from shop_bot.data_manager.db import users

    def fail(*args):
        raise sqlite3.OperationalError("registration unavailable")

    assert temp_db.create_webapp_auth_request("req", "binder")
    monkeypatch.setattr(users, "_register_user", fail)
    assert not temp_db.confirm_webapp_auth_request("req", 408, username="new")
    assert temp_db.get_webapp_auth_request("req") is None


def test_auth_expiry_blocks_both_confirmation_and_polling(temp_db, app_client):
    token = app_client.get("/api/auth/request-token", params={"pending_token": "pending"}).json()["token"]
    assert temp_db.confirm_webapp_auth_request(token, 409, username="recipient")
    assert temp_db.create_webapp_auth_request("unconfirmed", "binder", "pending")
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.execute("UPDATE webapp_auth_requests SET created_at = datetime('now', '-11 minutes')")
    assert temp_db.get_webapp_pending_token("unconfirmed") is None
    assert not temp_db.confirm_webapp_auth_request("unconfirmed", 410, username="late")
    assert not temp_db.get_user(410)
    assert temp_db.get_webapp_auth_request(token) is None
    assert not app_client.get(f"/api/auth/check-token/{token}").json()["authorized"]


def test_stale_tab_cannot_activate_for_another_account(temp_db, app_client):
    insert_user(temp_db.DB_FILE, 411)
    insert_user(temp_db.DB_FILE, 412)
    pending = temp_db.create_pending_action("referral", referrer_id=411)
    app_client.cookies.set("auth_token", issue_auth_token(412))
    result = app_client.post("/api/webapp/pending-actions/complete", json={
        "pending_token": pending, "expected_user_id": 411,
    })
    assert not result.json()["ok"]
    assert not temp_db.get_pending_action(pending)["consumed_at"]


def _run_js(script):
    subprocess.run(
        ["node", "-e", """
const vm = require('node:vm');
const assert = require('node:assert/strict');
const read = file => require('node:fs').readFileSync(file, 'utf8');
(async () => {
""" + script + "\n})();"],
        cwd=Path(__file__).resolve().parents[1] / "src/shop_bot/webapp",
        check=True, timeout=10,
    )


def test_login_forwards_invitation_and_restores_verification_after_reload():
    _run_js(r"""
const login = read('login.html').split('<script>').pop().split('</script>')[0];
const history = {state: null, replaceState(state) { this.state = state; }};
const calls = new Map();
const email = 'reload@example.com';
function page() {
    const elements = {};
    const el = id => elements[id] ||= {
        classList: {add(){}, remove(){}}, addEventListener(name, fn) { this[name] = fn; }
    };
    const digits = Array.from({length:6}, (_, i) => el(i));
    const ctx = {
        history, URLSearchParams, location: {search:'?pending_token=invite'},
        document: {
            getElementById: el, querySelectorAll: s => s === '.verify-digit' ? digits : [],
            addEventListener(name, fn) { this[name] = fn; }
        },
        setTimeout(fn, ms) { if (ms === 300) ctx.start = fn; }, setInterval(){},
        localStorage: {removeItem(){}, getItem(){}},
        async fetch(url, opts) {
            calls.set(url, opts ? JSON.parse(opts.body) : null);
            const data = url.endsWith('register') ? {ok:true, requires_verification:true} : {ok:true, token:'token'};
            return {ok:true, json:async () => data};
        }
    };
    ctx.window = ctx;
    vm.runInNewContext(login, ctx);
    ctx.document.DOMContentLoaded();
    return {ctx, el, digits};
}
const before = page();
before.el('email-input').value = email;
before.el('password-input').value = 'Passw0rd!';
await before.el('email-register-btn').click();
assert.equal(calls.get('/api/auth/email/register').pending_token, 'invite');
assert(!JSON.stringify(history.state).includes('Passw0rd!'));
const after = page();
await after.ctx.start();
assert.equal(after.el('verify-email-label').textContent, email);
assert(calls.has('/api/auth/request-token?pending_token=invite'));
after.digits.forEach(d => d.value = '1');
await after.el('verify-confirm-btn').click();
assert.deepEqual(calls.get('/api/auth/email/verify'), {email, code:'111111', pending_token:'invite'});
assert.equal(history.state.emailVerification, undefined);
const tg = page();
tg.ctx.Telegram = {WebApp:{ready(){}, expand(){}, initDataUnsafe:{user:{id:1}}, initData:'signed'}};
await tg.ctx.start();
assert.deepEqual(calls.get('/api/auth/token'), {init_data:'signed', pending_token:'invite'});
""")


def test_retry_network_error_reload_and_account_switch():
    _run_js(r"""
const head = read('app.html').split('<script>')[1].split('</script>')[0];
const app = read('static/js/app.js');
const handler = app.slice(app.indexOf('// ── Единый сценарий pending action'), app.indexOf('// ── Профиль: смена пароля'));
const stored = new Map();
const sessionStorage = {getItem: k => stored.get(k), setItem: (k, v) => stored.set(k, v), removeItem: k => stored.delete(k)};
const requests = [];
const responses = [null, {retryable:true}, {ok:true, status:'linked'}, {ok:false, error:'expired'}];
function load(uid, search = '') {
    const events = {};
    const ctx = {
        sessionStorage, URL, URLSearchParams, localStorage: {removeItem(){}}, document: {cookie:'auth_present=1'},
        location: {href:'https://example.test/' + search, search},
        history: {replaceState(_, __, href) { assert.equal(href, 'https://example.test/'); }},
        addEventListener(name, fn) { events[name] = fn; },
        removeEventListener(name) { delete events[name]; },
        setTimeout(fn) { events.retry = fn; return 1; }, clearTimeout() { delete events.retry; },
        async fetch(url, options) {
            requests.push(JSON.parse(options.body));
            const data = responses.shift();
            if (!data) throw Error('offline');
            return {json: async () => data};
        }
    };
    ctx.window = ctx;
    vm.runInNewContext(head.replace('{{ user_id }}', uid) + '\n' + handler, ctx);
    return events;
}
const offline = load(5, '?pending_token=abc');
await offline.appReady();
await offline.retry();
assert.equal(requests.length, 2);
await load(6).appReady();
assert.equal(requests.length, 2);
await load(5).appReady();
await load(5).appReady();
assert.equal(requests.length, 3);
assert(requests.every(r => r.expected_user_id === 5 && r.pending_token === 'abc'));
await load(5, '?pending_token=old').appReady();
await load(5).appReady();
assert.equal(requests.length, 4);
assert.equal(stored.size, 0);
""")
