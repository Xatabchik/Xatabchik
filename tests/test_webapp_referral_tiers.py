"""Сводка программы, закрытые списки и клиент кабинета."""
import sqlite3
import subprocess
from pathlib import Path

import pytest

from conftest import insert_user, issue_auth_token, make_telegram_init_data


INFO = "/api/user/referral-info"
INVITEES = "/api/referral/invitees"
HISTORY = "/api/referral/history"


@pytest.fixture
def partner(temp_db):
    temp_db.update_setting("enable_referrals", "true")
    temp_db.update_setting("referral_mode", "tiered")
    temp_db.update_setting("webapp_domain", "https://app.example.test")
    insert_user(temp_db.DB_FILE, 89100, referral_balance=105.25, referral_balance_all=209)
    insert_user(temp_db.DB_FILE, 89101, username="private-name", referred_by=89100)
    return issue_auth_token(89100)


@pytest.mark.parametrize("path", [INFO, INVITEES, HISTORY])
def test_referral_authentication(app_client, temp_db, partner, path):
    insert_user(temp_db.DB_FILE, 89102, username="banned", is_banned=1)
    assert app_client.post(path, json={"user_id": 89100}).status_code == 401
    assert app_client.post(path, json={"token": issue_auth_token(89102)}).status_code == 401
    assert app_client.post(path, json={"token": [partner]}).status_code == 401
    assert app_client.post(path, json={"init_data": make_telegram_init_data(89100)}).json()["ok"]
    assert app_client.post(path, headers={"Authorization": f"Bearer {partner}"}).json()["ok"]


def test_referral_summary_and_scoped_pages(app_client, temp_db, partner):
    from shop_bot.data_manager import referral_tiers as tiers

    tiers.set_override(89100, 0)
    insert_user(temp_db.DB_FILE, 89103, username="private-name-2", referred_by=89100)
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany(
            """INSERT INTO referral_rewards(payment_id,kind,referrer_id,invitee_id,amount)
               VALUES (?, 'purchase', ?, 89103, ?)""",
            [("private-a", 89100, 11), ("private-b", 89100, 13), ("other", 89101, 42)],
        )
    app_client.cookies.set("auth_token", partner)
    info = app_client.post(INFO).json()
    assert info["count"] == info["total_count"] == 2
    assert info["active_count"] == 0
    assert info["level"] == info["levels"][0]
    assert info["next_level"] == info["levels"][1]
    assert info["override"] == info["percentage"] == 0
    assert info["earned_month"] == 24
    assert info["withdrawn"] == 0
    assert info["webapp_link"] == "https://app.example.test/ref/89100"
    assert info["bot_link"].endswith("?start=ref_89100")
    assert not {"revision", "notifications", "grace_days"}.intersection(info)
    for path, keys, field, expected in [
        (INVITEES, {"number", "active", "registered_at"}, "number", [2, 1]),
        (HISTORY, {"amount", "base_amount", "percentage", "level_name", "created_at", "kind",
                   "title", "status", "status_label", "request_id", "processed_at"}, "amount", [13, 11]),
    ]:
        for page, value in enumerate(expected, 1):
            response = app_client.post(path, json={"user_id": 89101, "page": page, "limit": 1})
            data = response.json()
            assert data["ok"] and data["page"] == page and data["has_more"] == (page == 1)
            item, = data["items"]
            assert set(item) == keys
            assert item[field] == value
            if path == INVITEES:
                assert item["active"] is False
            assert "private-" not in response.text and "89103" not in response.text
        assert app_client.post(path, json={"page": 3, "limit": 1}).json()["items"] == []


def test_history_only_shows_own_payout_without_requisites(app_client, temp_db, partner):
    with sqlite3.connect(temp_db.DB_FILE) as conn:
        conn.executemany("""INSERT INTO referral_withdrawal_requests
            (id,user_id,amount,method_type,requisite_value,bank_name,status,processed_at)
            VALUES (?,?,?,'sbp','private-phone','private-bank','paid',CURRENT_TIMESTAMP)""",
            [(8, 89100, 100), (9, 89101, 500)])
    resp = app_client.post(HISTORY, json={"token": partner, "user_id": 89101})
    item, = resp.json()["items"]
    assert item["amount"] == -100 and item["title"] == "Вывод · СБП · №8"
    assert item["status"] == "paid" and item["processed_at"]
    assert "private-" not in resp.text and "89101" not in resp.text


def test_referral_list_bounds(app_client, partner):
    for params in ({"page": 0}, {"page": True}, {"page": 10**20}, {"limit": -1}, {"limit": 51}):
        response = app_client.post(HISTORY, headers={"Authorization": f"Bearer {partner}"}, json=params)
        assert response.status_code == 400


def test_referral_links_keep_the_site_origin(partner, monkeypatch):
    from fastapi.testclient import TestClient
    from shop_bot.webapp.site import app

    monkeypatch.setenv("SHOPBOT_SITE_ORIGIN", "https://cabinet.example.test")
    response = TestClient(app).post(INFO, json={"token": partner})
    assert response.json()["webapp_link"] == "https://cabinet.example.test/ref/89100"


@pytest.mark.parametrize("enabled,mode", [(True, "legacy"), (True, "percent"), (False, "tiered")])
def test_referral_tiers_hidden_without_losing_balance(app_client, temp_db, partner, enabled, mode):
    temp_db.update_setting("enable_referrals", str(enabled).lower())
    temp_db.update_setting("referral_mode", mode)
    payload = {"token": partner, "user_id": 89101}
    info = app_client.post(INFO, json=payload).json()
    assert info["ok"] and info["enabled"] == enabled and info["mode"] == mode
    assert info["available"] == 105.25 and info["earned"] == 209
    assert info["count"] == 1 and not info["has_open_request"]
    assert bool(info["bot_link"]) == bool(info["webapp_link"]) == enabled
    assert "levels" not in info and "level" not in info
    for path in (INVITEES, HISTORY):
        assert app_client.post(path, json=payload).status_code == 403


def test_referral_view_and_pagination():
    """Прогон обработчиков с DOM-заглушкой: разметка из БД не попадает в innerHTML."""
    script = r"""
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('src/shop_bot/webapp/static/js/app.js', 'utf8');
const html = require('fs').readFileSync('src/shop_bot/webapp/app.html', 'utf8');
const slice = (start, end) => source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start)));
function el(tag) {
    return {
        tag, children: [], classList: { remove() {} }, style: {}, textContent: '',
        setAttribute() {}, focus() {}, addEventListener(name, handler) { this[name] = handler; },
        set innerHTML(html) { assert(!html.includes('<unsafe>')); },
        append(...nodes) { this.children.push(...nodes); },
        appendChild(node) { this.append(node); },
        prepend(node) { this.children.unshift(node); },
        replaceChildren(...nodes) { this.children = nodes; },
    };
}
const content = el('div'), modal = el('div');
const document = { createElement: el, getElementById: id => id === 'referral-info-content' ? content : null };
const _refreshWithdrawButtonState = () => {};
const _openReferralActionModal = () => modal;
let closed = false;
const closeActionModal = () => { closed = true; };
const all = node => [node, ...node.children.flatMap(all)];
const text = node => all(node).map(n => n.textContent).join(' ');
const button = (node, name) => all(node).find(n => n.tag === 'button' && text(n).includes(name));
const tier = { id: 1, name: '<unsafe>', emoji: '', threshold: 2, percentage: 12 };
const info = { ok: true, enabled: true, mode: 'tiered', active_count: 1, total_count: 4,
    level: tier, levels: [tier], next_level: { name: 'Золото', threshold: 5, percentage: 15 },
    percentage: 0, override: 0, grace_until: '2026-11-01 23:00:00', available: 42.5,
    earned: 99, earned_month: 10, withdrawn: 5, bot_link: '<unsafe>' };
const calls = [];
const window = { getAuthToken: () => 'api-token', getTgInitData: () => 'signed-data' };
eval(html.slice(html.indexOf('window.authHeaders ='), html.indexOf('window.RENDERED_USER_ID =')));
const fetch = async (url, opts) => {
    assert.equal(opts.headers.Authorization, 'Bearer api-token');
    calls.push([url, JSON.parse(opts.body || '{}')]);
    const data = url.endsWith('referral-info') ? info : {
        ok: true, has_more: calls.at(-1)[1].page === 1,
        items: url.endsWith('invitees') ? [{ number: 1, active: true, registered_at: '2026-10-01 12:00:00' }]
            : [{ kind: 'topup', title: 'Пополнение баланса рефералом', amount: 10, level_name: '<unsafe>',
                 status_label: 'Выполнено', percentage: 10, base_amount: 100 },
               { kind: 'withdrawal', title: 'Вывод · СБП · №8', amount: -100, status_label: 'Выплачено',
                 created_at: '2026-12-28 17:07:57', processed_at: '2026-12-28 17:09:00' }]
    };
    return { json: async () => data };
};
eval(slice('function _payoutDom(', 'function _payoutMethodLabel(')
    + slice('function escapeHtmlAttr(', '\n}')
    + '\n}\n' + slice('function _referralMoney(', 'async function copyToClipboard('));
(async () => {
    await loadReferralInfo();
    assert.deepEqual(calls[0], ['/api/user/referral-info', {init_data: 'signed-data'}]);
    assert.match(text(content), /Личная ставка 0%/);
    assert.match(text(content), /Неактивных 3/);
    assert.match(text(content), /02\.11\.2026, 02:00 МСК/);
    assert.match(text(content), /Золото.*4 активных/);
    assert.equal(all(content).find(n => n.tag === 'progress').value, 1);
    await button(content, 'Приглашённые').click();
    assert.match(text(modal), /Всего приглашённых: 4/);
    assert.match(text(modal), /Участник №1.*Активен/);
    assert.equal(button(modal, 'Назад').disabled, true);
    await button(modal, 'Далее').click();
    assert.deepEqual(calls.at(-1), ['/api/referral/invitees', {page: 2, init_data: 'signed-data'}]);
    assert.equal(button(modal, 'Далее').disabled, true);
    await button(modal, 'Назад').click();
    assert.deepEqual(calls.at(-1), ['/api/referral/invitees', {page: 1, init_data: 'signed-data'}]);
    all(modal).find(n => n.keydown).keydown({key: 'Escape'});
    assert.equal(closed, true);
    await button(content, 'История операций').click();
    assert.deepEqual(calls.at(-1), ['/api/referral/history', {page: 1, init_data: 'signed-data'}]);
    assert.match(text(modal), /Пополнение.*<unsafe>.*10% от 100 ₽/);
    assert.match(text(modal), /\+10 ₽.*Вывод · СБП · №8.*20:07 МСК.*Выплачено.*20:09 МСК.*−100 ₽/);
    info.enabled = false;
    await loadReferralInfo();
    assert.match(text(content), /42,5 ₽.*приостановлены/);
    assert.doesNotMatch(text(content), /уровень|Приглашённые/);
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1], check=True, timeout=15)
