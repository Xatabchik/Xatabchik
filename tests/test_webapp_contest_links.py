"""Exercise contest navigation in the shared cabinet script."""
import shutil
import subprocess
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
CABINET = Path(__file__).resolve().parents[1] / "src/shop_bot/webapp/static/js/site-cabinet.js"
DOM = r"""
const assert = require('node:assert/strict');
const requests = [];
const location = { hash: '#contest' };
const node = () => ({
    children: [],
    append(...items) { this.children.push(...items); },
    replaceChildren() { this.children = []; },
    addEventListener(name, fn) { this[name] = fn; },
    setAttribute(name, value) { this[name] = value; },
    focus() {},
});
const body = node();
const tick = () => new Promise(setImmediate);
const tree = (root = body) => [root, ...root.children.flatMap(tree)];
const status = {};
let refresh;
let contest = { title: 'Старый ответ' };
const elements = {
    'contest-page': {}, 'site-contest-body': body,
    'site-contest-status': status,
};
global.document = {
    body: { classList: { contains: name => name === 'website-cabinet', toggle() {} } },
    addEventListener() {}, querySelectorAll: () => [],
    querySelector: selector => selector === '#contest-page h1' ? node() : null,
    createElement: node, createElementNS: node,
    getElementById: id => elements[id],
};
global.window = {
    location, addEventListener() {}, matchMedia: () => ({ matches: false }),
    setInterval(fn) { refresh = fn; },
    async apiFetch(url) {
        requests.push(url);
        return {ok: true, json: async () => ({ok: true, contest, tickets: [], pages: 1})};
    },
};
global.history = {
    replaceState(state, title, hash) { location.hash = hash; },
    pushState(state, title, hash) { location.hash = hash; },
};
"""


def test_contest_refresh_repairs_missing_id_without_changing_valid_links():
    script = r"""
require(process.argv[1]);
setImmediate(async () => {
    assert.deepEqual(requests, ['/api/site/contest?view=contest']);
    assert.match(status.textContent, /обновляются/);
    assert.equal(location.hash, '#contest');
    for (const id of ['undefined', 'null', '42']) {
        contest = {id: id === '42' ? 42 : 7};
        location.hash = `#contest?view=contest&contest_id=${id}&tab=conditions`;
        refresh();
        await tick();
        const query = new URLSearchParams(requests.at(-1).split('?')[1]);
        assert.equal(query.get('contest_id'), id === '42' ? '42' : null);
        const params = new URLSearchParams(location.hash.split('?')[1]);
        assert.equal(params.get('contest_id'), id === '42' ? '42' : '7');
        assert.equal(params.get('tab'), 'conditions');
        assert.equal(status.textContent, '');
    }
});
"""
    subprocess.run(["node", "-e", DOM + script, str(CABINET)], check=True)


def test_contest_overview_keeps_scoped_and_all_tickets_separate():
    script = r"""
window.apiFetch = async url => {
    requests.push(url);
    const query = new URL(url, 'https://test.example').searchParams;
    const scoped = query.get('view') === 'contest';
    return {ok: true, json: async () => ({
        ok: true, page: Number(query.get('page')), pages: scoped ? 4 : 2,
        contest: scoped ? {id: 7, title: 'Зимний', ticket_count: 16} : undefined,
        tickets: [{id: 1, label: 1, contests: []}],
    })};
};
require(process.argv[1]);
setImmediate(async () => {
    const matches = cls => tree().filter(n => n.className === cls);
    const text = value => tree().filter(n => n.textContent === value);
    assert.equal(matches('site-contest-ticket').length, 0);
    assert.equal(matches('site-contest-pager').length, 0);
    assert.equal(text('Мои билеты').length, 1);
    assert.equal(text('Все мои билеты').length, 1);
    text('Ваши билеты: 16')[0].click();
    await tick();
    assert.equal(matches('site-contest-ticket').length, 1);
    assert.equal(text('1 / 4').length, 1);
    tree().find(n => n['aria-label'] === 'Следующие билеты').click();
    await tick();
    assert.equal(requests.at(-1), '/api/site/contest?view=contest&contest_id=7&page=1');
    assert.equal(text('2 / 4').length, 1);
    matches('site-contest-row').find(row => tree(row).some(n => n.textContent === 'Мои билеты')).click();
    await tick();
    assert.equal(requests.at(-1), '/api/site/contest?view=tickets');
    assert.equal(text('1 / 2').length, 1);
    assert.equal(text('Участвуют').length, 1);
    assert.equal(status.textContent, '');
});
"""
    subprocess.run(["node", "-e", DOM + script, str(CABINET)], check=True)
