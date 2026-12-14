"""Эндпоинт ``GET /api/me/equipment``: моё оборудование из CMDB.

Email берётся из учётной записи заявителя, а не из запроса; ответы CMDB
проходят через реальный ``CmdbClient`` с ``MockTransport`` — проверяется весь
путь «маршрут → клиент → доменная ошибка», сеть не трогается.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.api.deps import get_cmdb_client
from app.core.security import create_access_token
from app.infrastructure.cmdb import CmdbClient
from app.services.auth import principal_for_employee, principal_for_user

ITEM = {
    "id": 159,
    "name": ' 27" Монитор Xiaomi Monitor A27i',
    "type": "monitor",
    "status": "in_service",
    "managed_by": "Ivan Ivanov",
    "inv": "МПЗ07_00541",
    "location": "Изобильный",
    "ip": None,
}


def applicant_headers(employee) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_employee(employee))}"}


def wire_cmdb(app: FastAPI, handler) -> None:
    """Подменяет только транспорт клиента: маршрутизация и маппинг ошибок боевые."""
    app.dependency_overrides[get_cmdb_client] = lambda: CmdbClient(
        "https://cmdb.test", "service-token", transport=httpx.MockTransport(handler)
    )


@pytest.fixture(autouse=True)
def _no_real_notifications(mail_outbox) -> object:
    return mail_outbox


class TestMyEquipment:
    async def test_returns_page_of_items_for_the_signed_in_applicant(
        self, api_app: FastAPI, api_client: AsyncClient, employee
    ) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.params["employee_email"])
            return httpx.Response(
                200, json={"items": [ITEM], "total": 1, "page": 1, "page_size": 50}
            )

        wire_cmdb(api_app, handler)
        response = await api_client.get(
            "/api/me/equipment", headers=applicant_headers(employee)
        )

        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert body["items"][0]["inv"] == "МПЗ07_00541"
        assert body["items"][0]["type"] == "monitor"
        # Email пришёл из учётной записи, а не из параметров запроса.
        assert seen == [employee.email]

    async def test_missing_email_is_404_without_calling_cmdb(
        self, api_app: FastAPI, api_client: AsyncClient, employee_factory
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("CMDB не должна вызываться без email")

        wire_cmdb(api_app, handler)
        person = await employee_factory(username="no-mail", email=None)
        response = await api_client.get("/api/me/equipment", headers=applicant_headers(person))

        assert response.status_code == 404
        assert "электронной почты" in response.json()["detail"]

    async def test_cmdb_404_is_reported_as_404(
        self, api_app: FastAPI, api_client: AsyncClient, employee
    ) -> None:
        wire_cmdb(api_app, lambda request: httpx.Response(404, json={"detail": "не найден"}))
        response = await api_client.get(
            "/api/me/equipment", headers=applicant_headers(employee)
        )
        assert response.status_code == 404

    async def test_duplicate_email_in_cmdb_is_409(
        self, api_app: FastAPI, api_client: AsyncClient, employee
    ) -> None:
        wire_cmdb(
            api_app,
            lambda request: httpx.Response(
                422, json={"detail": "Email встречается у 2 сотрудников"}
            ),
        )
        response = await api_client.get(
            "/api/me/equipment", headers=applicant_headers(employee)
        )
        assert response.status_code == 409
        assert "2 сотрудников" in response.json()["detail"]

    async def test_unconfigured_token_is_502(
        self, api_app: FastAPI, api_client: AsyncClient, employee
    ) -> None:
        api_app.dependency_overrides[get_cmdb_client] = lambda: CmdbClient(
            "https://cmdb.test", None
        )
        response = await api_client.get(
            "/api/me/equipment", headers=applicant_headers(employee)
        )
        assert response.status_code == 502
        assert "не настроена" in response.json()["detail"]

    async def test_staff_is_forbidden(
        self, api_app: FastAPI, api_client: AsyncClient, engineer
    ) -> None:
        wire_cmdb(
            api_app,
            lambda request: httpx.Response(
                200, json={"items": [], "total": 0, "page": 1, "page_size": 50}
            ),
        )
        headers = {"Authorization": f"Bearer {create_access_token(principal_for_user(engineer))}"}
        response = await api_client.get("/api/me/equipment", headers=headers)
        assert response.status_code == 403

    async def test_anonymous_is_401(self, api_app: FastAPI, api_client: AsyncClient) -> None:
        response = await api_client.get("/api/me/equipment")
        assert response.status_code == 401

    async def test_page_size_is_capped(
        self, api_app: FastAPI, api_client: AsyncClient, employee
    ) -> None:
        wire_cmdb(
            api_app,
            lambda request: httpx.Response(
                200, json={"items": [], "total": 0, "page": 1, "page_size": 50}
            ),
        )
        response = await api_client.get(
            "/api/me/equipment?page_size=500", headers=applicant_headers(employee)
        )
        assert response.status_code == 422