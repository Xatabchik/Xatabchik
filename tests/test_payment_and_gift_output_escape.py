"""Подписи оплаты и запасная карточка подарка не должны вставлять разметку.

Названия способов оплаты задаются в настройках. Имя хоста подарка приходит
из настроек серверов. Оба значения попадают в HTML кабинета, поэтому на
выдаче они экранируются, даже если в настройках уже лежит разметка.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from webapp_frontend_src import mini_app_js, mini_app_keys_page_js

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = '<img src=x onerror=alert(1)>"'


def test_payment_method_labels_are_escaped_before_html():
    app_js = mini_app_js()
    assert "${m.name}" not in app_js
    assert "${methodName}" not in app_js
    assert "${data.methodName}" not in app_js
    assert "${selectedMethod.name}" not in app_js
    assert app_js.count("escapeHtmlAttr(m.name)") == 2
    assert "escapeHtmlAttr(selectedMethod.name)" in app_js
    assert "escapeHtmlAttr(data.methodName)" in app_js
    assert "escapeHtmlAttr(methodName)" in app_js


def test_gift_fallback_card_escapes_host_name_in_browser_markup():
    keys_js = mini_app_keys_page_js()
    assert "${g.host_name || 'Подарок'}" not in keys_js
    assert "escapeHtmlAttr(g.host_name || 'Подарок')" in keys_js
    assert "escapeHtmlAttr(g.created_at ? g.created_at.slice(0,10) : '')" in keys_js


def test_gift_fallback_card_escapes_host_name_on_the_server():
    from shop_bot.webapp.web_router.gifts import _get_gift_fallback_card_html

    html = _get_gift_fallback_card_html(
        {"host_name": PAYLOAD + "<script>alert(1)</script>", "created_at": "2026-01-02"},
        '<span class="badge">Не активирован</span>',
        "",
    )
    assert PAYLOAD not in html
    assert "&lt;img src=x onerror=alert(1)&gt;&quot;" in html
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "2026-01-02" in html
    assert "Не активирован" in html


def test_npd_private_secrets_are_ignored_by_git():
    for relative in (".npd-private/cabinet.json", ".npd-private/outbox.sqlite", "copy.sqlite"):
        result = subprocess.run(
            ["git", "check-ignore", "-q", relative],
            cwd=ROOT,
            check=False,
        )
        assert result.returncode == 0, relative
    tracked = subprocess.run(
        ["git", "ls-files", ".npd-private", "*.sqlite"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert tracked.stdout.strip() == ""
