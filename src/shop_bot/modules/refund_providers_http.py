"""Isolated transport for refunds. No SDK globals, redirects, proxies or retries."""

from __future__ import annotations

import base64
import json
import re
from contextlib import closing
from decimal import Decimal
from http.client import HTTPSConnection

from shop_bot.data_manager.database import get_setting

_PLATEGA_HOSTS = ("api.payplatform.cc", "api.eu.payplatform.cc")
_MAX_RESPONSE = 512 * 1024


def require(condition: bool) -> None:
    if not condition:
        raise ValueError("Invalid payment evidence")


def uuid_id(value: str) -> str:
    require(
        isinstance(value, str)
        and re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", value) is not None
        and value != "00000000-0000-0000-0000-000000000000"
    )
    return value


def _setting(key: str) -> str:
    value = get_setting(key)
    require(isinstance(value, str) and re.fullmatch(r"[!-~]{1,512}", value) is not None)
    return value


def _unique_object(pairs: list) -> dict:
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


def _invalid_number(_: str):
    raise ValueError("Invalid JSON number")


class Client:
    """Pin a single credential/host pair for the payment check and the POST."""

    def __init__(self, provider: str):
        if provider == "yookassa":
            self.host = "api.yookassa.ru"
            self.merchant = _setting("yookassa_shop_id")
            require(re.fullmatch(r"[0-9]+", self.merchant) is not None)
            key = _setting("yookassa_secret_key")
            self.test_shop = key.startswith("test_")
            token = self.merchant + ":" + key
            self._auth = {"Authorization": "Basic " + base64.b64encode(token.encode()).decode()}
        else:
            require(provider == "platega")
            # Never forward keys from a legacy/custom base URL to a different host.
            base = _setting("platega_base_url").removesuffix("/")
            require(base in {"https://" + host for host in _PLATEGA_HOSTS})
            self.host = base.removeprefix("https://")
            self.merchant = uuid_id(_setting("platega_merchant_id"))
            self._auth = {"X-MerchantId": self.merchant, "X-Secret": _setting("platega_secret")}

    def request(self, method: str, path: str, *, body: bytes | None = None, **headers) -> dict:
        # HTTPSConnection verifies the certificate and hostname by default. Unlike
        # URL openers it never follows a Location header, even on a 307/308.
        headers.update(self._auth, Accept="application/json")
        if body is not None:
            headers["Content-Type"] = "application/json"
        with closing(HTTPSConnection(self.host, timeout=10)) as connection:
            # Override a process-wide http.client debug flag (prints raw headers).
            connection.set_debuglevel(0)
            connection.request(method, path, body=body, headers=headers)
            with connection.getresponse() as response:
                require(response.status == 200)
                raw = response.read(_MAX_RESPONSE + 1)
                require(len(raw) <= _MAX_RESPONSE)
        data = json.loads(
            raw.decode("utf-8"),
            parse_float=Decimal,
            parse_constant=_invalid_number,
            object_pairs_hook=_unique_object,
        )
        require(isinstance(data, dict))
        return data
