"""Публичный телефонный справочник: без авторизации, дерево из узлов.

Проверяются вещи, которые ломаются тихо:

* эндпоинты отвечают без ``Authorization`` — это их смысл;
* счётчик узла — всё поддерево, и только активные сотрудники;
* карточки узла включают людей из дочерних отделов, «Без отдела» доступно
  отдельным фильтром, а не выдуманным идентификатором.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import PhonebookNode


@pytest.fixture
async def tree(session: AsyncSession) -> dict[str, PhonebookNode]:
    """Филиал с двумя отделами, один из которых вложенный."""
    branch = PhonebookNode(
        node_type="branch",
        name="Организация",
        phone="+7 (495) 100-00-00",
        email="info@corp.local",
    )
    session.add(branch)
    await session.flush()
    accounting = PhonebookNode(
        node_type="department",
        name="Бухгалтерия",
        parent_id=branch.id,
        sort_order=1,
    )
    operations = PhonebookNode(
        node_type="department",
        name="Управление",
        parent_id=branch.id,
        sort_order=2,
    )
    session.add_all([accounting, operations])
    await session.flush()
    site = PhonebookNode(
        node_type="department",
        name="ОП «ПГС»",
        parent_id=operations.id,
        sort_order=1,
    )
    session.add(site)
    await session.flush()
    return {
        "branch": branch,
        "accounting": accounting,
        "operations": operations,
        "site": site,
    }


def find(nodes: list[dict], name: str) -> dict | None:
    """Найти узел по имени на любом уровне дерева."""
    for node in nodes:
        if node["name"] == name:
            return node
        if child := find(node["children"], name):
            return child
    return None


class TestPublicTree:
    async def test_tree_is_available_without_authorization(
        self, api_client: AsyncClient, tree: dict[str, PhonebookNode]
    ) -> None:
        response = await api_client.get("/api/phonebook/tree")

        assert response.status_code == 200
        payload = response.json()
        assert len(payload) == 1
        root = payload[0]
        assert root["name"] == "Организация"
        assert root["node_type"] == "branch"
        assert root["phone"] == "+7 (495) 100-00-00"
        assert root["email"] == "info@corp.local"

    async def test_counts_aggregate_subtree_and_skip_inactive(
        self,
        api_client: AsyncClient,
        tree: dict[str, PhonebookNode],
        employee_factory,
    ) -> None:
        await employee_factory(
            username="accountant", node_id=tree["accounting"].id
        )
        await employee_factory(username="master", node_id=tree["site"].id)
        await employee_factory(username="fired", node_id=tree["site"].id, is_active=False)
        await employee_factory(
            username="director", node_id=tree["branch"].id
        )

        payload = (await api_client.get("/api/phonebook/tree")).json()
        root = payload[0]

        assert root["count"] == 3  # бухгалтер + мастер + директор
        accounting = find(payload, "Бухгалтерия")
        operations = find(payload, "Управление")
        site = find(payload, "ОП «ПГС»")
        assert accounting and accounting["count"] == 1
        assert site and site["count"] == 1  # уволенный не считается
        assert operations and operations["count"] == 1  # только поддерево

    async def test_empty_nodes_stay_visible(
        self, api_client: AsyncClient, tree: dict[str, PhonebookNode]
    ) -> None:
        """Структуру задаёт администратор: пустой отдел не исчезает."""
        payload = (await api_client.get("/api/phonebook/tree")).json()
        assert find(payload, "Бухгалтерия")["count"] == 0

    async def test_admin_order_is_preserved(
        self, api_client: AsyncClient, tree: dict[str, PhonebookNode]
    ) -> None:
        payload = (await api_client.get("/api/phonebook/tree")).json()
        names = [child["name"] for child in payload[0]["children"]]
        assert names == ["Бухгалтерия", "Управление"]

    async def test_employees_without_node_become_unassigned(
        self,
        api_client: AsyncClient,
        tree: dict[str, PhonebookNode],
        employee_factory,
    ) -> None:
        await employee_factory(username="freelancer", department=None)

        payload = (await api_client.get("/api/phonebook/tree")).json()
        unassigned = payload[-1]
        assert unassigned["name"] == "Без отдела"
        assert unassigned["id"] is None
        assert unassigned["count"] == 1

    async def test_no_unassigned_node_without_such_employees(
        self, api_client: AsyncClient, tree: dict[str, PhonebookNode]
    ) -> None:
        payload = (await api_client.get("/api/phonebook/tree")).json()
        assert all(node["name"] != "Без отдела" for node in payload)


class TestPublicEntries:
    async def test_entries_without_filters_needs_no_authorization(
        self,
        api_client: AsyncClient,
        tree: dict[str, PhonebookNode],
        employee_factory,
    ) -> None:
        person = await employee_factory(
            username="accountant",
            first_name="Иван",
            last_name="Иванов",
            node_id=tree["accounting"].id,
        )

        response = await api_client.get("/api/phonebook/entries")

        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 1
        item = payload["items"][0]
        assert item["id"] == str(person.id)
        assert item["display_name"] == "Иванов Иван"
        # username и служебные поля наружу не уходят.
        assert "username" not in item
        assert "is_active" not in item
        assert "last_synced_at" not in item

    async def test_layout_shifted_query_finds_cyrillic_name(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        """«gtnhjd» — это «петров», набранный не тем раскладом клавиатуры."""
        await employee_factory(username="petrov", last_name="Петров")
        await employee_factory(username="smirnov", last_name="Смирнова")

        payload = (
            await api_client.get("/api/phonebook/entries", params={"q": "gtnhjd"})
        ).json()

        assert payload["total"] == 1
        assert payload["items"][0]["display_name"].startswith("Петров")

    async def test_node_filter_includes_subtree(
        self,
        api_client: AsyncClient,
        tree: dict[str, PhonebookNode],
        employee_factory,
    ) -> None:
        await employee_factory(username="master", node_id=tree["site"].id)
        await employee_factory(username="accountant", node_id=tree["accounting"].id)

        response = await api_client.get(
            "/api/phonebook/entries", params={"node_id": str(tree["operations"].id)}
        )

        usernames = [item["display_name"] for item in response.json()["items"]]
        assert len(usernames) == 1  # вложенный «ОП «ПГС»» входит, сосед — нет

    async def test_inactive_never_leak(
        self,
        api_client: AsyncClient,
        tree: dict[str, PhonebookNode],
        employee_factory,
    ) -> None:
        await employee_factory(username="fired", node_id=tree["branch"].id, is_active=False)

        payload = (
            await api_client.get("/api/phonebook/entries", params={"q": "fired"})
        ).json()
        assert payload["total"] == 0

    async def test_unassigned_filter(
        self,
        api_client: AsyncClient,
        tree: dict[str, PhonebookNode],
        employee_factory,
    ) -> None:
        freelancer = await employee_factory(
            username="freelancer", first_name="Фёдор", last_name="Фёдоров", department=None
        )
        await employee_factory(username="accountant", node_id=tree["accounting"].id)

        response = await api_client.get(
            "/api/phonebook/entries", params={"unassigned": "true"}
        )

        payload = response.json()
        assert payload["total"] == 1
        item = payload["items"][0]
        assert item["id"] == str(freelancer.id)
        assert item["display_name"] == "Фёдоров Фёдор"
        # Логин в публичном справочнике не отдаётся.
        assert "username" not in item

    async def test_unknown_node_is_empty_page(
        self, api_client: AsyncClient, tree: dict[str, PhonebookNode]
    ) -> None:
        response = await api_client.get(
            "/api/phonebook/entries", params={"node_id": "00000000-0000-0000-0000-000000000099"}
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 0
        assert payload["items"] == []

    async def test_search_inside_node(
        self,
        api_client: AsyncClient,
        tree: dict[str, PhonebookNode],
        employee_factory,
    ) -> None:
        await employee_factory(
            username="petrov",
            first_name="Пётр",
            last_name="Петров",
            node_id=tree["accounting"].id,
            phone="+7 (495) 123-45-67",
        )
        await employee_factory(
            username="sidorov",
            first_name="Сидор",
            last_name="Сидоров",
            node_id=tree["accounting"].id,
        )

        response = await api_client.get(
            "/api/phonebook/entries",
            params={"node_id": str(tree["accounting"].id), "q": "495123"},
        )

        payload = response.json()
        assert payload["total"] == 1
        assert payload["items"][0]["phone"] == "+7 (495) 123-45-67"

    async def test_manual_employee_order_is_respected(
        self,
        api_client: AsyncClient,
        tree: dict[str, PhonebookNode],
        employee_factory,
    ) -> None:
        await employee_factory(
            username="second",
            first_name="Алексей",
            last_name="Алексеев",
            node_id=tree["accounting"].id,
            sort_order=2,
        )
        await employee_factory(
            username="first",
            first_name="Борис",
            last_name="Борисов",
            node_id=tree["accounting"].id,
            sort_order=1,
        )

        response = await api_client.get(
            "/api/phonebook/entries", params={"node_id": str(tree["accounting"].id)}
        )

        items = response.json()["items"]
        assert [item["display_name"] for item in items] == [
            "Борисов Борис",
            "Алексеев Алексей",
        ]
