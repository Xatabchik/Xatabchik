"""Exercise the shared cabinet script with a stale contest URL and API response."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_contest_refresh_repairs_missing_id_without_changing_valid_links():
    cabinet = Path(__file__).resolve().parents[1] / "src/shop_bot/webapp/static/js/site-cabinet.js"
    script = r"""
const assert = require('node:assert/strict');
const requests = [];
const location = { hash: '#contest' };
const node = () => ({append() {}, addEventListener() {}, setAttribute() {}, focus() {}});
const status = {};
let refresh;
let contest = { title: 'Старый ответ' };
const elements = {
    'contest-page': {}, 'site-contest-body': { replaceChildren() {}, append() {} },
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
global.history = { replaceState(state, title, hash) { location.hash = hash; } };
require(process.argv[1]);
setImmediate(async () => {
    assert.deepEqual(requests, ['/api/site/contest?view=contest']);
    assert.match(status.textContent, /обновляются/);
    assert.equal(location.hash, '#contest');
    for (const id of ['undefined', 'null', '42']) {
        contest = {id: id === '42' ? 42 : 7};
        location.hash = `#contest?view=contest&contest_id=${id}&tab=conditions`;
        refresh();
        await new Promise(setImmediate);
        const query = new URLSearchParams(requests.at(-1).split('?')[1]);
        assert.equal(query.get('contest_id'), id === '42' ? '42' : null);
        const params = new URLSearchParams(location.hash.split('?')[1]);
        assert.equal(params.get('contest_id'), id === '42' ? '42' : '7');
        assert.equal(params.get('tab'), 'conditions');
        assert.equal(status.textContent, '');
    }
});
"""
    subprocess.run(["node", "-e", script, str(cabinet)], check=True)
