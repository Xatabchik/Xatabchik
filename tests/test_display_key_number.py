"""Номер ключа не зависит от сортировки, фильтра и позиции на странице."""

import pytest

from shop_bot.config import get_key_info_text
from shop_bot.key_numbers import display_key_number


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"key_number": 19, "email": "100-7@bot.local"}, 19),
        ({"key_number": None, "email": "100-7@bot.local"}, 7),
        ({"key_email": "100-7@custom.example"}, 7),
        ({"email": "100-7"}, 7),
        ({"email": "legacy-7@bot.local"}, 845),
        ({"email": "100-7-extra@bot.local"}, 845),
        ({"email": "100-0@bot.local"}, 845),
        ({"email": "9223372036854775808-7@bot.local"}, 845),
        ({"key_number": 0, "email": "gift-abcd@bot.local"}, 845),
    ],
)
def test_number_source_priority(fields, expected):
    assert display_key_number({"key_id": 845, **fields}) == expected


@pytest.fixture
def key():
    return {
        "key_id": 845,
        "user_id": 200,
        "key_number": 19,
        "key_email": "100-7@bot.local",
        "created_date": "2026-01-01 00:00:00",
        "expiry_date": "2030-01-01 00:00:00",
    }


@pytest.mark.parametrize("name", [None, "Домашний"])
def test_list_and_filtered_search_use_same_number_and_callback(temp_db, key, name):
    from shop_bot.bot import keyboards

    key["user_key_name"] = name
    newer = [dict(key, key_id=900 + i, key_number=20 + i) for i in range(5)]
    for markup in (
        keyboards.create_keys_management_keyboard(newer + [key], page=1),
        keyboards.create_search_keys_results_keyboard([key]),
    ):
        button = markup.inline_keyboard[0][0]
        assert ("#19 Домашний" if name else "Ключ #19") in button.text
        assert button.callback_data == "show_key_845"


def test_gifts_keep_distinct_key_and_gift_callbacks(temp_db, key):
    from shop_bot.bot import keyboards

    sent = keyboards.create_sent_gifts_keyboard([key]).inline_keyboard[0][0]
    inactive = keyboards.create_gifts_management_keyboard([dict(key, gift_id=321)]).inline_keyboard[0][0]
    assert "Подарок #19" in sent.text and "Подарок #19" in inactive.text
    assert sent.callback_data == "show_key_845"
    assert inactive.callback_data == "show_gift_321"


def test_telegram_and_webapp_use_recipient_number_and_preserve_name(temp_db, key):
    from shop_bot.webapp.web_router.render_keys import _get_profile_keys_html, _process_key_data

    assert "Ваш ключ: #19" in get_key_info_text(key)
    assert "Ваш ключ: #19" in get_key_info_text(key, key_number=1)
    assert _process_key_data(key)["name"] == "Ключ #19"
    assert 'data-key-id="845" data-key-name="Ключ #19"' in _get_profile_keys_html([key])

    key["user_key_name"] = "Дом & офис"
    card = get_key_info_text(key)
    assert "Ваш ключ: #19" in card and "Дом &amp; офис" in card
    assert _process_key_data(key)["name"] == "Дом & офис"
    assert 'data-key-id="845" data-key-name="Дом &amp; офис"' in _get_profile_keys_html([key])
