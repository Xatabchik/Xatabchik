"""Клик по результату поиска открывает найденный ключ, а не только список."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CABINET_JS = ROOT / "src/shop_bot/webapp/static/js/site-cabinet.js"
KEYS_JS = ROOT / "src/shop_bot/webapp/static/js/keys-page.js"
CABINET_HTML = ROOT / "src/shop_bot/webapp/site_templates/cabinet_sections.html"
APP_HTML = ROOT / "src/shop_bot/webapp/app.html"
NODE = shutil.which("node")


def test_search_hit_opens_the_found_key_card():
    cabinet = CABINET_JS.read_text(encoding="utf-8")
    keys = KEYS_JS.read_text(encoding="utf-8")
    assert "function openFoundKey(" in cabinet
    assert "window._pendingKeysPageFocus" in cabinet
    assert "item.key_id" in cabinet
    assert "go('subscriptions')" in cabinet
    assert "openSearch" not in cabinet
    assert "async function focusKeysPageCard(" in keys
    assert "window.focusKeysPageCard = focusKeysPageCard" in keys
    assert "window._pendingKeysPageFocus" in keys
    assert "scrollIntoView" in keys
    assert 'maxlength="128"' in CABINET_HTML.read_text(encoding="utf-8")
    assert 'id="keys-search-input"' in APP_HTML.read_text(encoding="utf-8")
    assert 'maxlength="128"' in APP_HTML.read_text(encoding="utf-8")


@pytest.mark.skipif(NODE is None, reason="node is required to execute keys-page.js")
def test_focus_keys_page_card_opens_paginated_key():
    src = KEYS_JS.read_text(encoding="utf-8")
    script = r"""
const src = %s;
const vm = require('vm');

function classList(initial) {
  const set = new Set(String(initial || '').split(/\s+/).filter(Boolean));
  return {
    add(name) { set.add(name); },
    remove(name) { set.delete(name); },
    toggle(name, force) {
      if (force === true) set.add(name);
      else if (force === false) set.delete(name);
      else if (set.has(name)) set.delete(name);
      else set.add(name);
    },
    contains(name) { return set.has(name); },
  };
}

function el(id, extra) {
  const node = {
    id: id || '',
    className: (extra && extra.className) || '',
    classList: classList(extra && extra.className),
    style: {},
    children: (extra && extra.children) || [],
    attributes: Object.assign({}, extra && extra.attributes),
    nextElementSibling: extra && extra.nextElementSibling || null,
    scrollHeight: extra && extra.scrollHeight || 180,
    scrolled: false,
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] || (this.listeners[type] = [])).push(fn); },
    getAttribute(name) { return this.attributes[name] != null ? String(this.attributes[name]) : ''; },
    querySelector(sel) {
      if (sel === '.key-toggle') return this._toggle || null;
      if (sel === '.rotate-icon') return this._icon || null;
      return null;
    },
    scrollIntoView() { this.scrolled = true; },
  };
  return node;
}

const cards = [];
for (let i = 1; i <= 7; i++) {
  const body = el('body-' + i, { className: '' });
  const toggle = el('toggle-' + i, { className: 'key-toggle' });
  toggle.nextElementSibling = body;
  toggle._icon = { classList: classList('') };
  const card = el('card-' + i, {
    className: 'glass-card',
    attributes: { 'data-key-id': String(i) },
  });
  card._toggle = toggle;
  card._body = body;
  cards.push(card);
}

const keysContainer = el('profile-keys-list-container', { children: cards });
const byId = {
  'keys-tab-btn-personal': el('keys-tab-btn-personal', { className: 'bg-white/10 text-white' }),
  'keys-tab-btn-gifts': el('keys-tab-btn-gifts', { className: 'text-gray-400' }),
  'keys-tab-personal': el('keys-tab-personal'),
  'keys-tab-gifts': el('keys-tab-gifts', { className: 'hidden' }),
  'keys-tabs': el('keys-tabs'),
  'keys-search-input': el('keys-search-input'),
  'keys-search-clear': el('keys-search-clear', { className: 'hidden' }),
  'keys-search-results-wrap': el('keys-search-results-wrap', { className: 'hidden' }),
  'keys-search-results': el('keys-search-results'),
  'profile-keys-list-container': keysContainer,
  'profile-keys-pagination': el('profile-keys-pagination', { className: 'hidden' }),
  'gifts-content': el('gifts-content', { className: 'hidden' }),
  'gifts-pagination': el('gifts-pagination', { className: 'hidden' }),
  'gifts-loading': el('gifts-loading'),
};
byId['keys-search-input'].value = '';
byId['gifts-loading'].style = { display: 'none' };

const sandbox = {
  console,
  setTimeout(fn) { if (typeof fn === 'function') fn(); return 1; },
  clearTimeout() {},
      parseInt, Number, String, Boolean, Array, Object, JSON, Date, Math, Error, Promise, URL,
  document: {
    getElementById(id) { return byId[id] || null; },
    addEventListener() {},
    querySelector(sel) {
      const match = String(sel).match(/data-key-id="(\d+)"/);
      if (!match) return null;
      return cards.find((card) => card.getAttribute('data-key-id') === match[1]) || null;
    },
  },
  window: {},
  location: { href: 'https://mini.test/', hash: '', pathname: '/' },
  history: { replaceState() {} },
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

vm.runInNewContext(src, sandbox, { filename: 'keys-page.js' });

Promise.resolve(sandbox.focusKeysPageCard(6, false)).then(() => {
  const visible = cards.filter((card) => card.style.display !== 'none').map((card) => card.getAttribute('data-key-id'));
  console.log(JSON.stringify({
    visible,
    expanded: cards[5]._body.classList.contains('expanded'),
    highlighted: cards[5].classList.contains('site-key-search-target'),
    scrolled: cards[5].scrolled,
    firstHidden: cards[0].style.display === 'none',
  }));
}).catch((err) => {
  console.log(JSON.stringify({ error: String(err && err.stack || err) }));
  process.exitCode = 1;
});
""" % json.dumps(src)
    proc = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stderr or proc.stdout
    result = json.loads((proc.stdout or "").strip().splitlines()[-1])
    assert "error" not in result, result
    assert result["visible"] == ["6", "7"]
    assert result["expanded"] is True
    assert result["scrolled"] is True
    assert result["firstHidden"] is True

