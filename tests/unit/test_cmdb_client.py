"""Клиент CMDB: перевод HTTP-ответов интеграционного эндпоинта в доменные ошибки.

``httpx.MockTransport`` — шов клиента: контракт (какой код CMDB во что
превращается) проверяется без сети.
"""

from __future__ import annotations

import httpx
import pytest

from app.core.exceptions import Conflict, IntegrationError, NotFound, RateLimited
from app.infrastructure.cmdb import CmdbClient

ITEM = {
    "id": 159,
    "name": ' 27" Монитор Xiaomi Monitor A27i',
    "type": "monitor",
    "status": "in_service",
    "managed_by": "Петров Константин Владимирович",
    "inv": "МПЗ07_00541",
    "location": "Изобильный",
    "ip": None,
}


def client_with(handler, **kwargs) -> CmdbClient:
    return CmdbClient(
        "https://cmdb.test",
        kwargs.pop("token", "service-token"),
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def ok_handler(request: httpx.Request) -> httpx.Response:
    assert request.url.path == "/api/integration/v1/cis"
    assert request.headers["Authorization"] == "Bearer service-token"
    assert request.url.params["employee_email"] == "petrov@example.com"
    return httpx.Response(
        200,
        json={"items": [ITEM], "total": 1, "page": 1, "page_size": 50},
    )


class TestCmdbHappyPath:
    async def test_returns_payload_with_auth_and_params(self) -> None:
        payload = await client_with(ok_handler).list_equipment(
            "petrov@example.com", page=2, page_size=100
        )
        assert payload["items"][0]["inv"] == "МПЗ07_00541"
        assert payload["page"] == 1  # эхо из ответа CMDB

    async def test_missing_token_is_integration_error(self) -> None:
        with pytest.raises(IntegrationError, match="не настроена"):
            await client_with(ok_handler, token=None).list_equipment("a@b.c")

    async def test_network_failure_is_integration_error(self) -> None:
        def boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("нет сети", request=request)

        with pytest.raises(IntegrationError, match="недоступна"):
            await client_with(boom).list_equipment("a@b.c")


class TestCmdbErrorMapping:
    async def test_404_maps_to_not_found(self) -> None:
        handler = lambda request: httpx.Response(  # noqa: E731
            404, json={"detail": "Сотрудник не найден"}
        )
        with pytest.raises(NotFound):
            await client_with(handler).list_equipment("a@b.c")

    async def test_422_maps_to_conflict_with_cmdb_detail(self) -> None:
        handler = lambda request: httpx.Response(  # noqa: E731
            422, json={"detail": "Email встречается у 2 сотрудников"}
        )
        with pytest.raises(Conflict, match="2 сотрудников"):
            await client_with(handler).list_equipment("a@b.c")

    async def test_429_maps_to_rate_limited(self) -> None:
        handler = lambda request: httpx.Response(429, json={"detail": "slow down"})  # noqa: E731
        with pytest.raises(RateLimited):
            await client_with(handler).list_equipment("a@b.c")

    async def test_401_is_integration_error_not_client_fault(self) -> None:
        handler = lambda request: httpx.Response(401, json={"detail": "token revoked"})  # noqa: E731
        with pytest.raises(IntegrationError, match="токен CMDB отклонён"):
            await client_with(handler).list_equipment("a@b.c")

    async def test_500_is_integration_error(self) -> None:
        handler = lambda request: httpx.Response(500, text="oops")  # noqa: E731
        with pytest.raises(IntegrationError, match="500"):
            await client_with(handler).list_equipment("a@b.c")

    async def test_malformed_payload_is_integration_error(self) -> None:
        handler = lambda request: httpx.Response(  # noqa: E731
            200, json={"unexpected": True}
        )
        with pytest.raises(IntegrationError, match="неожиданным форматом"):
            await client_with(handler).list_equipment("a@b.c")