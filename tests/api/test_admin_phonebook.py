"""Админ: структура телефонного справочника.

Проверяются вещи, которые ломаются тихо:

* граница контура: аноним — 401, инженер — 403 (guard на агрегирующем
  роутере уже проверяет это параметризацией, здесь — типовой сценарий);
* перенос узла в собственное поддерево и удаление непустого узла не
  портят дерево (409 вместо частичного результата);
* ручной порядок сотрудников и перенос карточки между узлами живут до
  следующей синхронизации через ``manual_fields``.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.infrastructure.db.models import User
from app.services.auth import principal_for_user


def bearer(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_user(user))}"}


async def create_node(
    api_client: AsyncClient, headers: dict[str, str], **payload: object
) -> dict:
    response = await api_client.post(
        "/api/admin/phonebook/nodes", headers=headers, json=payload
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def admin_headers(admin: User) -> dict[str, str]:
    return bearer(admin)


@pytest.fixture
async def branch(api_client: AsyncClient, admin_headers: dict[str, str]) -> dict:
    return await create_node(
        api_client,
        admin_headers,
        node_type="branch",
        name="Организация",
        phone="+7 (495) 100-00-00",
    )


@pytest.fixture
async def department(api_client: AsyncClient, admin_headers: dict[str, str], branch: dict) -> dict:
    return await create_node(
        api_client,
        admin_headers,
        node_type="department",
        name="Бухгалтерия",
        parent_id=branch["id"],
    )


class TestAccessBoundary:
    async def test_anonymous_is_unauthorized(self, api_client: AsyncClient) -> None:
        response = await api_client.get("/api/admin/phonebook/nodes")

        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"

    async def test_engineer_is_forbidden(
        self, api_client: AsyncClient, engineer: User
    ) -> None:
        response = await api_client.get(
            "/api/admin/phonebook/nodes", headers=bearer(engineer)
        )

        assert response.status_code == 403


class TestCreate:
    async def test_branch_without_parent(
        self, api_client: AsyncClient, admin_headers: dict[str, str], branch: dict
    ) -> None:
        assert branch["node_type"] == "branch"
        assert branch["parent_id"] is None
        assert branch["is_mapped"] is False
        assert branch["ad_path"] is None
        assert branch["employees_count"] == 0

    async def test_department_requires_parent(
        self, api_client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        response = await api_client.post(
            "/api/admin/phonebook/nodes",
            headers=admin_headers,
            json={"node_type": "department", "name": "ИТ"},
        )

        assert response.status_code == 409

    async def test_branch_rejects_parent(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        branch: dict,
    ) -> None:
        response = await api_client.post(
            "/api/admin/phonebook/nodes",
            headers=admin_headers,
            json={
                "node_type": "branch",
                "name": "Филиал",
                "parent_id": branch["id"],
            },
        )

        assert response.status_code == 409

    async def test_unknown_parent_is_404(
        self, api_client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        response = await api_client.post(
            "/api/admin/phonebook/nodes",
            headers=admin_headers,
            json={
                "node_type": "department",
                "name": "ИТ",
                "parent_id": "00000000-0000-0000-0000-000000000099",
            },
        )

        assert response.status_code == 404

    async def test_name_is_normalized(
        self, api_client: AsyncClient, admin_headers: dict[str, str], branch: dict
    ) -> None:
        node = await create_node(
            api_client,
            headers=admin_headers,
            node_type="department",
            name="  ИТ   отдел  ",
            parent_id=branch["id"],
        )

        assert node["name"] == "ИТ отдел"


class TestUpdate:
    async def test_rename_and_contacts(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        department: dict,
    ) -> None:
        response = await api_client.patch(
            f"/api/admin/phonebook/nodes/{department['id']}",
            headers=admin_headers,
            json={"name": "Финансы", "email": "finance@corp.local"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "Финансы"
        assert body["email"] == "finance@corp.local"
        # Не упомянутое поле не трогается.
        assert body["phone"] is None

    async def test_move_to_another_branch(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        department: dict,
    ) -> None:
        second = await create_node(
            api_client, admin_headers, node_type="branch", name="Филиал-2"
        )

        response = await api_client.patch(
            f"/api/admin/phonebook/nodes/{department['id']}",
            headers=admin_headers,
            json={"parent_id": second["id"]},
        )

        assert response.status_code == 200
        assert response.json()["parent_id"] == second["id"]

    async def test_move_into_own_subtree_is_409(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        branch: dict,
        department: dict,
    ) -> None:
        child = await create_node(
            api_client,
            admin_headers,
            node_type="department",
            name="Отдел",
            parent_id=department["id"],
        )

        response = await api_client.patch(
            f"/api/admin/phonebook/nodes/{department['id']}",
            headers=admin_headers,
            json={"parent_id": child["id"]},
        )

        assert response.status_code == 409

    async def test_self_parent_is_409(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        department: dict,
    ) -> None:
        response = await api_client.patch(
            f"/api/admin/phonebook/nodes/{department['id']}",
            headers=admin_headers,
            json={"parent_id": department["id"]},
        )

        assert response.status_code == 409

    async def test_branch_cannot_be_moved(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        branch: dict,
        department: dict,
    ) -> None:
        response = await api_client.patch(
            f"/api/admin/phonebook/nodes/{branch['id']}",
            headers=admin_headers,
            json={"parent_id": department["id"]},
        )

        assert response.status_code == 409

    async def test_empty_name_is_409(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        department: dict,
    ) -> None:
        response = await api_client.patch(
            f"/api/admin/phonebook/nodes/{department['id']}",
            headers=admin_headers,
            json={"name": "   "},
        )

        assert response.status_code == 409

    async def test_no_changes_is_409(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        department: dict,
    ) -> None:
        response = await api_client.patch(
            f"/api/admin/phonebook/nodes/{department['id']}",
            headers=admin_headers,
            json={},
        )

        assert response.status_code == 409


class TestDelete:
    async def test_empty_node_is_deleted(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        session: AsyncSession,
        department: dict,
    ) -> None:
        response = await api_client.delete(
            f"/api/admin/phonebook/nodes/{department['id']}",
            headers=admin_headers,
        )

        assert response.status_code == 204
        payload = await api_client.get(
            "/api/admin/phonebook/nodes", headers=admin_headers
        )
        assert [node["id"] for node in payload.json()] != [department["id"]]

    async def test_node_with_children_is_409(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        department: dict,
    ) -> None:
        await create_node(
            api_client,
            admin_headers,
            node_type="department",
            name="Отдел",
            parent_id=department["id"],
        )

        response = await api_client.delete(
            f"/api/admin/phonebook/nodes/{department['id']}",
            headers=admin_headers,
        )

        assert response.status_code == 409

    async def test_node_with_employees_is_409(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        employee_factory,
        department: dict,
    ) -> None:
        await employee_factory(username="accountant", node_id=department["id"])

        response = await api_client.delete(
            f"/api/admin/phonebook/nodes/{department['id']}",
            headers=admin_headers,
        )

        assert response.status_code == 409


class TestEmployeeOrder:
    async def test_order_is_applied(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        employee_factory,
        department: dict,
    ) -> None:
        second = await employee_factory(
            username="second",
            first_name="Алексей",
            last_name="Алексеев",
            node_id=department["id"],
            sort_order=2,
        )
        first = await employee_factory(
            username="first",
            first_name="Борис",
            last_name="Борисов",
            node_id=department["id"],
            sort_order=1,
        )

        response = await api_client.post(
            f"/api/admin/phonebook/nodes/{department['id']}/employees/order",
            headers=admin_headers,
            json={"employee_ids": [str(second.id), str(first.id)]},
        )

        assert response.status_code == 204
        payload = await api_client.get(
            "/api/phonebook/entries", params={"node_id": department["id"]}
        )
        names = [item["display_name"] for item in payload.json()["items"]]
        assert names == ["Алексеев Алексей", "Борисов Борис"]

    async def test_foreign_ids_are_409(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        employee_factory,
        department: dict,
        branch: dict,
    ) -> None:
        insider = await employee_factory(
            username="insider", first_name="Инна", last_name="Иннова",
            node_id=department["id"],
        )
        outsider = await employee_factory(username="outsider", node_id=branch["id"])

        response = await api_client.post(
            f"/api/admin/phonebook/nodes/{department['id']}/employees/order",
            headers=admin_headers,
            json={"employee_ids": [str(insider.id), str(outsider.id)]},
        )

        assert response.status_code == 409
        # Частичный порядок не сохранился: insider остался с исходным sort_order.
        payload = await api_client.get(
            "/api/phonebook/entries", params={"node_id": department["id"]}
        )
        assert payload.json()["items"][0]["display_name"] == "Иннова Инна"


class TestEmployeePlacement:
    async def test_move_employee_pins_node_id(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        admin: User,
        employee_factory,
        department: dict,
        branch: dict,
    ) -> None:
        person = await employee_factory(username="drifter")

        response = await api_client.patch(
            f"/api/admin/employees/{person.id}",
            headers=admin_headers,
            json={"node_id": str(department["id"])},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["node_id"] == str(department["id"])
        assert "node_id" in body["manual_fields"]

        # Карточка видна в публичном справочнике под новым узлом.
        payload = await api_client.get(
            "/api/phonebook/entries", params={"node_id": department["id"]}
        )
        assert payload.json()["total"] == 1

        # Больше не «Без отдела».
        unassigned = await api_client.get(
            "/api/phonebook/entries", params={"unassigned": "true"}
        )
        assert unassigned.json()["total"] == 0

    async def test_unknown_node_is_404(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        employee_factory,
    ) -> None:
        person = await employee_factory(username="anybody")

        response = await api_client.patch(
            f"/api/admin/employees/{person.id}",
            headers=admin_headers,
            json={"node_id": "00000000-0000-0000-0000-000000000099"},
        )

        assert response.status_code == 404
