"""Сверка ключей с панелью: чинит id и не удаляет ключ по неполному или разовому промаху."""
from __future__ import annotations

import asyncio
import inspect
from datetime import datetime, timedelta, timezone

import pytest

from conftest import insert_user

OLD_UUID = "00000000-0000-4000-8000-0000000000aa"
BASE_SQUAD = "11111111-1111-4111-8111-111111111111"
LTE_SQUAD = "22222222-2222-4222-8222-222222222222"
OTHER_SQUAD = "33333333-3333-4333-8333-333333333333"


def _iso(**delta) -> str:
    moment = datetime.now(timezone.utc) + timedelta(**delta)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ms(**delta) -> int:
    moment = datetime.now(timezone.utc) + timedelta(**delta)
    return int(moment.timestamp() * 1000)


def _stamp(**delta) -> str:
    moment = datetime.now(timezone.utc) + timedelta(**delta)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _user(
    *,
    user_id: int = 42,
    email: str = "100001-1@bot.local",
    expire: str | None = None,
    squads: list[str] | None = None,
    short_uuid: str = "short-1",
    url: str = "https://sub.example/key",
) -> dict:
    return {
        "id": user_id,
        "uuid": OLD_UUID,
        "shortUuid": short_uuid,
        "email": email,
        "expireAt": expire if expire is not None else _iso(days=10),
        "subscriptionUrl": url,
        "activeInternalSquads": [{"uuid": squad} for squad in (squads or [BASE_SQUAD])],
    }


def _host(database, name: str, url: str, squad_uuid: str = BASE_SQUAD) -> None:
    database.create_host(name, url, "", "", 0)
    database.update_host_remnawave_settings(
        name,
        remnawave_base_url=url,
        squad_uuid=squad_uuid,
    )
    database.add_host_squad(name, squad_uuid, "base", "Base")


def _key(database, user_id: int, host: str, email: str, *, uuid: str = OLD_UUID, **delta) -> int:
    insert_user(database.DB_FILE, telegram_id=user_id, username=f"u{user_id}")
    return database.add_new_key(
        user_id,
        host,
        uuid,
        email,
        _ms(**delta) if delta else _ms(days=30),
        squad_uuid=BASE_SQUAD,
        subscription_url="https://sub.example/old",
    )


class _Panel:
    def __init__(self, users, *, complete: bool = True, exists=False, verified=None):
        self.users = users
        self.complete = complete
        self.exists = exists
        self.verified = verified
        self.deleted: list[tuple[str, str]] = []
        self.exist_calls = 0
        self.lookup_calls = 0

    def install(self, monkeypatch):
        from shop_bot.modules import remnawave_api

        panel = self

        async def list_users(host_name, squad_uuid=None, size=None, *, max_pages=100000, return_completeness=False):
            if return_completeness:
                return list(panel.users), panel.complete
            return list(panel.users)

        async def panel_user_exists(*, user_ref=None, email=None, host_name=None):
            panel.exist_calls += 1
            return panel.exists

        async def lookup_panel_user(user_ref=None, *, email=None, host_name=None):
            panel.lookup_calls += 1
            if panel.verified is None:
                return None
            return dict(panel.verified)

        async def delete_user_on_host(host_name, user_uuid):
            panel.deleted.append((host_name, user_uuid))
            return True

        async def delete_client_on_host(host_name, client_email):
            raise AssertionError("delete_client_on_host")

        monkeypatch.setattr(remnawave_api, "list_users", list_users)
        monkeypatch.setattr(remnawave_api, "panel_user_exists", panel_user_exists)
        monkeypatch.setattr(remnawave_api, "lookup_panel_user", lookup_panel_user)
        monkeypatch.setattr(remnawave_api, "delete_user_on_host", delete_user_on_host)
        monkeypatch.setattr(remnawave_api, "delete_client_on_host", delete_client_on_host)


def _run():
    from shop_bot.data_manager.scheduler import sync_keys_with_panels

    asyncio.run(sync_keys_with_panels())


def test_squad_and_ambiguous_guards_stay_in_place():
    from shop_bot.modules import remnawave_api

    for name in ("add_squad_to_user", "remove_squad_from_user", "set_user_active_squads"):
        assert "email" in inspect.signature(getattr(remnawave_api, name)).parameters
    assert inspect.isclass(remnawave_api.RemnawaveAmbiguousError)


def test_old_uuid_is_rewritten_to_numeric_id_without_delete(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    panel = _Panel([_user()])
    panel.install(monkeypatch)

    _run()

    row = database.get_key_by_id(key_id)
    assert row["remnawave_user_uuid"] == "42"
    assert row["subscription_url"] == "https://sub.example/key"
    assert row["missing_from_server_at"] is None
    assert panel.deleted == []
    assert panel.exist_calls == 0


def test_first_confirmed_absence_marks_once_and_does_not_delete(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    panel = _Panel([], exists=False)
    panel.install(monkeypatch)

    _run()
    marked = database.get_key_by_id(key_id)["missing_from_server_at"]
    assert marked
    assert database.get_key_by_id(key_id)

    _run()
    assert database.get_key_by_id(key_id)["missing_from_server_at"] == marked
    assert panel.deleted == []


def test_second_absence_after_grace_deletes_local_row_only(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    database.update_key_fields(key_id, missing_from_server_at=_stamp(minutes=-11))
    panel = _Panel([], exists=False)
    panel.install(monkeypatch)

    _run()

    assert database.get_key_by_id(key_id) is None
    assert panel.deleted == []


def test_absence_inside_grace_keeps_the_original_mark(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    stamp = _stamp(minutes=-9)
    database.update_key_fields(key_id, missing_from_server_at=stamp)
    _Panel([], exists=False).install(monkeypatch)

    _run()

    row = database.get_key_by_id(key_id)
    assert row["missing_from_server_at"] == stamp


def test_unknown_absence_cancels_pending_delete(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    database.update_key_fields(key_id, missing_from_server_at=_stamp(minutes=-11))
    _Panel([], exists=None).install(monkeypatch)

    _run()

    row = database.get_key_by_id(key_id)
    assert row is not None
    assert row["missing_from_server_at"] is None


def test_present_user_with_other_email_clears_missing_without_relink(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    database.update_key_fields(key_id, missing_from_server_at=_stamp(minutes=-11))
    panel = _Panel([], exists=True, verified=_user(email="other-1@bot.local"))
    panel.install(monkeypatch)

    _run()

    row = database.get_key_by_id(key_id)
    assert row["remnawave_user_uuid"] == OLD_UUID
    assert row["missing_from_server_at"] is None
    assert panel.deleted == []


def test_incomplete_snapshot_does_not_mark_or_delete(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    panel = _Panel([], complete=False, exists=False)
    panel.install(monkeypatch)

    _run()

    row = database.get_key_by_id(key_id)
    assert row["missing_from_server_at"] is None
    assert panel.exist_calls == 0
    assert panel.deleted == []


def test_matched_user_on_incomplete_snapshot_still_updates_id(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    _Panel([_user()], complete=False).install(monkeypatch)

    _run()

    assert database.get_key_by_id(key_id)["remnawave_user_uuid"] == "42"


def test_duplicate_email_on_one_panel_is_not_relinked(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    database.update_key_fields(key_id, missing_from_server_at=_stamp(minutes=-11))
    first = _user(user_id=42)
    second = _user(user_id=43, short_uuid="short-2")
    _Panel([first, second]).install(monkeypatch)

    _run()

    row = database.get_key_by_id(key_id)
    assert row["remnawave_user_uuid"] == OLD_UUID
    assert row["missing_from_server_at"] is None


def test_ref_pointing_at_another_email_is_not_relinked(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local", uuid="42")
    stranger = _user(user_id=42, email="stranger-1@bot.local")
    _Panel([stranger]).install(monkeypatch)

    _run()

    assert database.get_key_by_id(key_id)["remnawave_user_uuid"] == "42"


def test_same_email_on_two_panels_is_not_deleted(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel-a.example")
    _host(database, "beta", "https://panel-b.example", squad_uuid=OTHER_SQUAD)
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    database.update_key_fields(key_id, missing_from_server_at=_stamp(minutes=-11))
    from shop_bot.modules import remnawave_api

    async def list_users(host_name, squad_uuid=None, size=None, *, max_pages=100000, return_completeness=False):
        if host_name == "alpha":
            users = []
        else:
            users = [_user(squads=[OTHER_SQUAD])]
        if return_completeness:
            return users, True
        return users

    async def panel_user_exists(*, user_ref=None, email=None, host_name=None):
        raise AssertionError("exists")

    monkeypatch.setattr(remnawave_api, "list_users", list_users)
    monkeypatch.setattr(remnawave_api, "panel_user_exists", panel_user_exists)
    monkeypatch.setattr(remnawave_api, "delete_user_on_host", lambda *a, **k: (_ for _ in ()).throw(AssertionError("delete")))
    monkeypatch.setattr(
        remnawave_api,
        "delete_client_on_host",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("delete_client")),
    )

    _run()

    row = database.get_key_by_id(key_id)
    assert row is not None
    assert row["missing_from_server_at"] is None
    assert row["remnawave_user_uuid"] == OLD_UUID


def test_changed_row_is_not_overwritten_by_stale_snapshot(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local")
    renewed = _ms(days=90)
    from shop_bot.data_manager import remnawave_repository as rw_repo

    real_keys = rw_repo.get_all_keys

    def stale_keys():
        rows = real_keys()
        database.update_key_fields(key_id, expire_at_ms=renewed)
        return rows

    monkeypatch.setattr(rw_repo, "get_all_keys", stale_keys)
    _Panel([_user(expire=_iso(days=3), url="https://sub.example/new")]).install(monkeypatch)

    _run()

    row = database.get_key_by_id(key_id)
    assert row["remnawave_user_uuid"] == OLD_UUID
    assert abs(
        datetime.fromisoformat(row["expire_at"]).replace(tzinfo=timezone.utc).timestamp() * 1000
        - renewed
    ) < 2000


def test_panel_expiry_past_grace_deletes_same_numeric_id(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local", uuid="42")
    expired = _user(expire=_iso(hours=-49))
    panel = _Panel([expired], verified=expired)
    panel.install(monkeypatch)

    _run()

    assert database.get_key_by_id(key_id) is None
    assert panel.deleted == [("alpha", "42")]
    assert database.reserve_next_key_number(100001) == 2


def test_renewal_between_snapshot_and_delete_keeps_the_key(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local", uuid="42", days=-3)
    snapshot = _user(expire=_iso(hours=-49))
    renewed = _user(expire=_iso(days=20), url="https://sub.example/renewed")
    panel = _Panel([snapshot], verified=renewed)
    panel.install(monkeypatch)

    _run()

    row = database.get_key_by_id(key_id)
    assert row is not None
    assert panel.deleted == []
    assert row["subscription_url"] == "https://sub.example/renewed"


def test_local_row_changed_before_delete_does_not_touch_panel(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local", uuid="42")
    expired = _user(expire=_iso(hours=-49))
    panel = _Panel([expired], verified=expired)
    panel.install(monkeypatch)
    from shop_bot.data_manager import remnawave_repository as rw_repo

    real_get = rw_repo.get_key_by_id

    def changed(requested_id):
        row = dict(real_get(requested_id))
        row["expire_at"] = "2099-01-01 00:00:00"
        return row

    monkeypatch.setattr(rw_repo, "get_key_by_id", changed)

    _run()

    assert database.get_key_by_id(key_id) is not None
    assert panel.deleted == []


def test_local_expiry_follows_live_panel_instead_of_deleting(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    key_id = _key(database, 100001, "alpha", "100001-1@bot.local", days=-10)
    _Panel([_user(expire=_iso(days=10))]).install(monkeypatch)

    _run()

    row = database.get_key_by_id(key_id)
    assert row is not None
    assert row["remnawave_user_uuid"] == "42"
    parsed = datetime.fromisoformat(row["expire_at"]).replace(tzinfo=timezone.utc)
    assert parsed > datetime.now(timezone.utc)


def test_orphan_with_base_and_lte_squads_is_restored_once(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    database.add_host_squad("alpha", LTE_SQUAD, "lte", "LTE")
    insert_user(database.DB_FILE, telegram_id=501, username="owner")
    panel_user = _user(user_id=77, email="501-1@bot.local", squads=[BASE_SQUAD, LTE_SQUAD])
    _Panel([panel_user]).install(monkeypatch)

    _run()
    _run()

    rows = database.get_user_keys(501)
    assert len(rows) == 1
    assert rows[0]["key_email"] == "501-1@bot.local"
    assert rows[0]["remnawave_user_uuid"] == "77"
    assert rows[0]["host_name"] == "alpha"
    assert rows[0]["squad_uuid"] == BASE_SQUAD


def test_legacy_orphan_email_is_restored(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    insert_user(database.DB_FILE, telegram_id=502, username="legacy")
    _Panel([_user(user_id=78, email="user502@bot.local")]).install(monkeypatch)

    _run()

    rows = database.get_user_keys(502)
    assert len(rows) == 1
    assert rows[0]["key_email"] == "user502@bot.local"


@pytest.mark.parametrize(
    "email",
    ["notuser502@bot.local", "502@bot.local", "user@502.com", "x501-1@bot.local"],
)
def test_orphan_email_outside_known_patterns_is_ignored(temp_db, monkeypatch, email):
    database = temp_db
    _host(database, "alpha", "https://panel.example")
    insert_user(database.DB_FILE, telegram_id=502, username="legacy")
    _Panel([_user(user_id=78, email=email)]).install(monkeypatch)

    _run()

    assert database.get_user_keys(502) == []
    assert database.get_key_by_email(email) is None


def test_orphan_in_squads_of_two_hosts_is_not_restored(temp_db, monkeypatch):
    database = temp_db
    _host(database, "alpha", "https://panel.example", squad_uuid=BASE_SQUAD)
    _host(database, "beta", "https://panel.example", squad_uuid=OTHER_SQUAD)
    insert_user(database.DB_FILE, telegram_id=503, username="both")
    _Panel([_user(user_id=79, email="503-1@bot.local", squads=[BASE_SQUAD, OTHER_SQUAD])]).install(monkeypatch)

    _run()

    assert database.get_user_keys(503) == []


def test_list_users_short_page_is_complete_and_plain_call_returns_list(monkeypatch):
    from shop_bot.modules import remnawave_api

    async def transport(host_name, method, path, **kwargs):
        class _Resp:
            def json(self):
                return {"response": {"users": [{"uuid": "u-1", "id": 1, "email": "a@bot.local"}]}}

        return _Resp()

    monkeypatch.setattr(remnawave_api, "_request_for_host", transport)
    users, complete = asyncio.run(
        remnawave_api.list_users("alpha", size=1000, return_completeness=True)
    )
    plain = asyncio.run(remnawave_api.list_users("alpha", size=1000))

    assert complete is True
    assert [user["id"] for user in users] == [1]
    assert isinstance(plain, list)


def test_list_users_repeated_full_page_is_incomplete(monkeypatch):
    from shop_bot.modules import remnawave_api

    page = [{"uuid": f"u-{i}", "id": i, "email": f"{i}@bot.local"} for i in range(2)]

    async def transport(host_name, method, path, **kwargs):
        class _Resp:
            def json(self):
                return {"response": {"users": page}}

        return _Resp()

    monkeypatch.setattr(remnawave_api, "_request_for_host", transport)
    users, complete = asyncio.run(remnawave_api.list_users("alpha", return_completeness=True))

    assert complete is False
    assert len(users) == 2


def test_list_users_second_short_page_is_complete(monkeypatch):
    from shop_bot.modules import remnawave_api

    calls = []

    async def transport(host_name, method, path, **kwargs):
        params = kwargs.get("params") or {}
        calls.append(dict(params))

        class _Resp:
            def __init__(self, users):
                self._users = users

            def json(self):
                return {"response": {"users": self._users}}

        if params.get("page") == 1:
            return _Resp([{"uuid": "u-2", "id": 2, "email": "b@bot.local"}])
        if "page" in params or "offset" in params or "skip" in params or "from" in params:
            return _Resp([])
        return _Resp(
            [
                {"uuid": "u-0", "id": 0, "email": "a@bot.local"},
                {"uuid": "u-1", "id": 1, "email": "c@bot.local"},
            ]
        )

    monkeypatch.setattr(remnawave_api, "_request_for_host", transport)
    users, complete = asyncio.run(remnawave_api.list_users("alpha", return_completeness=True))

    assert complete is True
    assert [user["id"] for user in users] == [0, 1, 2]
