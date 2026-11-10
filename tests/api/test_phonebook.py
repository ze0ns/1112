"""Телефонный справочник рабочего места.

Проверяются три вещи, которые ломаются тихо:

* в справочник не попадают отключённые сотрудники и служебные поля;
* поиск работает по контактам, а телефон находится без форматирования;
* заявитель не получает доступ к контактам коллег.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.core.security import create_access_token
from app.infrastructure.db.models import User
from app.services.auth import principal_for_employee, principal_for_user


def auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_user(user))}"}


def employee_auth(employee) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_employee(employee))}"}


async def create_petrov(employee_factory):
    return await employee_factory(
        username="petrov",
        first_name="Пётр",
        last_name="Петров",
        department="ИТ",
        phone="+7 (495) 123-45-67",
        email="petrov@corp.local",
    )


class TestPhonebookContract:
    async def test_staff_sees_active_employees_with_contacts(
        self,
        api_client: AsyncClient,
        employee_factory,
        engineer: User,
    ) -> None:
        person = await create_petrov(employee_factory)
        await employee_factory(username="fired", is_active=False)

        response = await api_client.get(
            "/api/workspace/phonebook", headers=auth(engineer)
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 1
        item = payload["items"][0]
        assert item["id"] == str(person.id)
        assert item["display_name"] == "Петров Пётр"
        assert item["phone"] == "+7 (495) 123-45-67"
        assert item["department"] == "ИТ"
        assert item["email"] == "petrov@corp.local"
        # Служебные поля админского справочника наружу не уходят.
        assert "is_active" not in item
        assert "last_synced_at" not in item

    @pytest.mark.parametrize(
        "query",
        ["Петров", "petrov", "ИТ", "petrov@corp.local", "495123"],
    )
    async def test_search_matches_contacts(
        self,
        api_client: AsyncClient,
        employee_factory,
        engineer: User,
        query: str,
    ) -> None:
        await create_petrov(employee_factory)
        await employee_factory(
            username="sidorov",
            first_name="Сидор",
            last_name="Сидоров",
            department="Бухгалтерия",
            phone="+7 (812) 000-00-00",
            email="sidorov@corp.local",
        )

        response = await api_client.get(
            "/api/workspace/phonebook",
            params={"q": query},
            headers=auth(engineer),
        )

        assert response.status_code == 200, query
        payload = response.json()
        assert payload["total"] == 1, query
        assert payload["items"][0]["username"] == "petrov"

    async def test_department_filter_and_department_list(
        self,
        api_client: AsyncClient,
        employee_factory,
        engineer: User,
    ) -> None:
        await employee_factory(username="it1", department="IT")
        await employee_factory(username="fin", department="Finance")
        await employee_factory(username="fired", department="IT", is_active=False)

        filtered = await api_client.get(
            "/api/workspace/phonebook",
            params={"department": "IT"},
            headers=auth(engineer),
        )
        departments = await api_client.get(
            "/api/workspace/phonebook/departments", headers=auth(engineer)
        )

        assert filtered.status_code == 200
        assert filtered.json()["total"] == 1
        assert filtered.json()["items"][0]["username"] == "it1"
        assert departments.status_code == 200
        assert departments.json() == ["Finance", "IT"]

    async def test_pagination_is_stable(
        self,
        api_client: AsyncClient,
        employee_factory,
        engineer: User,
    ) -> None:
        for index in range(5):
            await employee_factory(
                username=f"emp{index}",
                first_name="Ivan",
                last_name=f"Fam{index}",
            )

        response = await api_client.get(
            "/api/workspace/phonebook",
            params={"page": 2, "size": 2},
            headers=auth(engineer),
        )

        payload = response.json()
        assert payload["total"] == 5
        assert payload["page"] == 2
        assert payload["size"] == 2
        assert [item["last_name"] for item in payload["items"]] == ["Fam2", "Fam3"]

    async def test_applicant_is_forbidden(
        self,
        api_client: AsyncClient,
        employee_factory,
        engineer: User,
    ) -> None:
        applicant = await employee_factory(username="applicant")
        headers = employee_auth(applicant)

        list_response = await api_client.get(
            "/api/workspace/phonebook", headers=headers
        )
        departments = await api_client.get(
            "/api/workspace/phonebook/departments", headers=headers
        )

        assert list_response.status_code == 403
        assert departments.status_code == 403

    async def test_anonymous_is_unauthorized(self, api_client: AsyncClient) -> None:
        response = await api_client.get("/api/workspace/phonebook")

        assert response.status_code == 401
