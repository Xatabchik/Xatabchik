"""Новая выдача: сменить номер можно только после подтверждённого конфликта."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from shop_bot.modules import remnawave_api as api


HOST = "h1"
EMAIL = "100001-2@bot.local"
USERNAME = "100001-2"
SQUAD = "11111111-1111-4111-8111-111111111111"
LOOKUPS = [("GET", "/api/users/by-email/100001-2%40bot.local"), ("GET", f"/api/users/by-username/{USERNAME}")]
CREATE = ("POST", "/api/users")
MISSING = httpx.Response(404)


@pytest.fixture
def panel(temp_db, monkeypatch):
    monkeypatch.setattr(api.rw_repo, "get_squad", lambda host: {"host_name": host, "squad_uuid": SQUAD})
    transport = AsyncMock()
    monkeypatch.setattr(api, "_request_for_host", transport)
    return transport


def _calls(panel):
    return [call.args[1:] for call in panel.await_args_list]


def _create(**kwargs):
    return asyncio.run(api.create_or_update_key_on_host(HOST, EMAIL, days_to_add=30, create_only=True, **kwargs))


@pytest.mark.parametrize("by_username", [False, True])
@pytest.mark.parametrize("delta", ["off", "payments"])
def test_existing_user_is_never_updated(panel, temp_db, by_username, delta):
    temp_db.update_setting("key_extension_delta_scope", delta)
    old = {"id": 7, "username": USERNAME, "expireAt": "2099-01-01T00:00:00Z"}
    found = httpx.Response(200, json={"response": old if by_username else [old]})
    panel.side_effect = [MISSING, found] if by_username else [found]

    with pytest.raises(api.RemnawaveKeyConflict) as exc:
        _create(payment_id="pay-1")  # Даже без raise_on_error конфликт виден обёртке.
    assert not exc.value.ambiguous
    assert _calls(panel) == (LOOKUPS if by_username else LOOKUPS[:1])
    assert api.key_write_guard.extension_get("pay-1") is None


@pytest.mark.parametrize("detail", ["{'errorCode': 'A019'}", "User username already exists", "Email already exists"])
def test_post_collision_does_not_lookup_again_or_patch(panel, detail):
    error = api.RemnawaveAPIError(f"Remnawave API request failed: 400 {detail}")
    panel.side_effect = [MISSING, MISSING, error]

    with pytest.raises(api.RemnawaveKeyConflict) as exc:
        _create(raise_on_error=True)
    assert exc.value.__cause__ is error
    assert _calls(panel) == [*LOOKUPS, CREATE]


@pytest.mark.parametrize(
    "outcome",
    [
        api.RemnawaveAmbiguousError("read timeout: A019"),
        api.RemnawaveAPIError("Remnawave API request failed: 502 A019"),
        httpx.Response(201, content=b"invalid json"),
        httpx.Response(201, json={"response": None}),
        httpx.Response(201, json={"response": {"errorCode": "A019"}}),
        httpx.Response(201, json={"response": {"id": 7, "username": "another-user"}}),
        httpx.Response(201, json={"response": {"id": 7, "email": "other@bot.local"}}),
    ],
)
def test_uncertain_post_is_not_a_conflict_or_retried(panel, outcome):
    panel.side_effect = [MISSING, MISSING, outcome]
    with pytest.raises(api.RemnawaveAmbiguousError):
        _create(raise_on_error=True)
    assert _calls(panel) == [*LOOKUPS, CREATE]


def test_lookup_error_is_not_a_conflict_or_permission_to_create(panel):
    panel.side_effect = [httpx.Response(200, json={"errorCode": "A019"})]
    with pytest.raises(api.RemnawaveAPIError) as exc:
        _create(raise_on_error=True)
    assert not isinstance(exc.value, api.RemnawaveKeyConflict)
    assert _calls(panel) == LOOKUPS[:1]


def test_unrelated_panel_error_is_not_a_conflict(panel):
    error = api.RemnawaveAPIError("Remnawave API request failed: 400 {'errorCode': 'A001'}")
    panel.side_effect = [MISSING, MISSING, error]
    with pytest.raises(api.RemnawaveAPIError) as exc:
        _create(raise_on_error=True)
    assert exc.value is error
    assert _calls(panel) == [*LOOKUPS, CREATE]


@pytest.mark.parametrize("delta", ["off", "payments"])
@pytest.mark.parametrize("absolute_ms", [None, 1900000000123])
def test_fresh_expiry_without_renewal_lookup_or_delta(panel, temp_db, delta, absolute_ms):
    temp_db.update_setting("key_extension_delta_scope", delta)
    panel.side_effect = [MISSING, MISSING, httpx.Response(201, json={"response": {"id": 42}})]
    before = datetime.now(timezone.utc)
    result = _create(raise_on_error=True, payment_id="pay-2", expiry_timestamp_ms=absolute_ms)
    assert _calls(panel) == [*LOOKUPS, CREATE]
    payload = panel.await_args.kwargs["json_payload"]
    assert payload["username"] == USERNAME and payload["email"] == EMAIL
    assert payload["activeInternalSquads"] == [SQUAD]
    expire = datetime.fromisoformat(payload["expireAt"].replace("Z", "+00:00"))
    if absolute_ms is None:
        assert before <= expire - timedelta(days=30) <= datetime.now(timezone.utc)
    else:
        assert int(expire.timestamp() * 1000) == absolute_ms
    assert result["client_uuid"] == "42"
    assert result["expiry_timestamp_ms"] == int(expire.timestamp() * 1000)
    assert api.key_write_guard.extension_get("pay-2") is None
