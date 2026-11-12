"""Repository tests: phonebook tree nodes (этап 2 — структура справочника).

Проверяются контракты, которые ломаются тихо:

* ``ensure_path`` не дублирует узлы при повторном проходе и не переименовывает
  узлы, отредактированные администратором;
* порядок сотрудников применяется только к сотрудникам своего отдела;
* RESTRICT не даёт удалить узел, на который ещё смотрят сотрудники.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import PhonebookNode
from app.infrastructure.repositories.phonebook_nodes import (
    PhonebookNodeRepository,
    normalize_path,
)


@pytest.fixture
def repo(session: AsyncSession) -> PhonebookNodeRepository:
    return PhonebookNodeRepository(session)


@pytest.fixture
async def branch(repo: PhonebookNodeRepository) -> PhonebookNode:
    return await repo.add(PhonebookNode(node_type="branch", name="ПГС"))


class TestCrud:
    async def test_add_normalizes_name_and_ad_path(
        self, repo: PhonebookNodeRepository, branch: PhonebookNode
    ) -> None:
        node = await repo.add(
            PhonebookNode(
                node_type="department",
                name="  Отдел   кадров  ",
                ad_path=" Отдел   кадров ",
                parent_id=branch.id,
                is_mapped=True,
            )
        )
        assert node.name == "Отдел кадров"
        assert node.ad_path == "Отдел кадров"
        assert await repo.get(node.id) is node

    async def test_get_by_name_is_normalized(
        self, repo: PhonebookNodeRepository, branch: PhonebookNode
    ) -> None:
        await repo.add(
            PhonebookNode(node_type="department", name="Отдел   кадров", parent_id=branch.id)
        )
        found = await repo.get_by_name("  Отдел   кадров ")
        # Нормализация схлопывает пробелы, но регистр сохраняется: имя — данные
        # администратора, а не ключ каталога.
        assert found is not None and found.name == "Отдел кадров"

        # Регистр значим: «отдел кадров» — это не узел «Отдел кадров».
        assert await repo.get_by_name("отдел кадров") is None

    async def test_duplicate_ad_path_breaks_transaction(
        self, repo: PhonebookNodeRepository, branch: PhonebookNode, savepoint
    ) -> None:
        await repo.add(
            PhonebookNode(
                node_type="department", name="Цех", ad_path="Цех", parent_id=branch.id
            )
        )
        async with savepoint():
            with pytest.raises(IntegrityError):
                await repo.add(
                    PhonebookNode(
                        node_type="department",
                        name="Цех №2",
                        ad_path="Цех",
                        parent_id=branch.id,
                    )
                )


class TestEnsurePath:
    async def test_creates_chain_under_branch_and_is_idempotent(
        self, repo: PhonebookNodeRepository, session: AsyncSession
    ) -> None:
        root = await repo.ensure_root_branch()

        nodes = await repo.ensure_path("Управление/ ОП «ПГС»", root)

        # Канонический ad_path: пробелы сегментов схлопнуты.
        assert list(nodes) == ["Управление", "Управление/ОП «ПГС»"]
        department = nodes["Управление/ОП «ПГС»"]
        assert department.node_type == "department"
        assert department.is_mapped is True
        assert department.parent_id == nodes["Управление"].id
        assert nodes["Управление"].parent_id == root.id

        again = await repo.ensure_path("Управление/ ОП «ПГС»", root)
        assert again["Управление/ОП «ПГС»"] is department

        total = len((await session.scalars(select(PhonebookNode))).all())
        assert total == 3  # root branch + два отдела, дубликатов нет

    async def test_empty_segments_are_skipped(
        self, repo: PhonebookNodeRepository
    ) -> None:
        assert normalize_path(" A //  B /") == ["A", "B"]

        root = await repo.ensure_root_branch()
        nodes = await repo.ensure_path(" A // B /", root)
        assert list(nodes) == ["A", "A/B"]

    async def test_existing_admin_node_keeps_its_name(
        self, repo: PhonebookNodeRepository, branch: PhonebookNode
    ) -> None:
        manual = await repo.add(
            PhonebookNode(
                node_type="department", name="Своё имя", ad_path="Цех", parent_id=branch.id
            )
        )
        root = await repo.ensure_root_branch()

        nodes = await repo.ensure_path("Цех", root)

        assert nodes["Цех"] is manual
        assert manual.name == "Своё имя"  # переименование админа не перезаписано

    async def test_empty_department_creates_nothing(
        self, repo: PhonebookNodeRepository
    ) -> None:
        root = await repo.ensure_root_branch()
        assert await repo.ensure_path("   /  ", root) == {}

    async def test_empty_root_branch_creates_branch(
        self, repo: PhonebookNodeRepository
    ) -> None:
        root = await repo.ensure_root_branch()
        assert root.node_type == "branch"
        assert root.name == "Организация"


class TestOrderAndCounts:
    async def test_set_employee_order_touches_only_same_department(
        self,
        repo: PhonebookNodeRepository,
        session: AsyncSession,
        employee_factory,
    ) -> None:
        root = await repo.ensure_root_branch()
        nodes = await repo.ensure_path("Отдел", root)
        department = nodes["Отдел"]
        other = await repo.add(
            PhonebookNode(node_type="department", name="Другой", parent_id=root.id)
        )
        a = await employee_factory(username="a", node_id=department.id)
        b = await employee_factory(username="b", node_id=department.id)
        c = await employee_factory(username="c", node_id=department.id)
        stranger = await employee_factory(username="x", node_id=other.id)

        matched = await repo.set_employee_order(
            department.id, [c.id, stranger.id, a.id, b.id]
        )

        # stranger из другого отдела игнорируется: порядок частичный -> 409 в сервисе
        assert matched == 3
        for employee, expected in ((c, 1), (a, 2), (b, 3)):
            await session.refresh(employee)
            assert employee.sort_order == expected
        await session.refresh(stranger)
        assert stranger.sort_order == 0

    async def test_counts_children_and_employees(
        self, repo: PhonebookNodeRepository, employee_factory
    ) -> None:
        root = await repo.ensure_root_branch()
        department = (await repo.ensure_path("Отдел", root))["Отдел"]
        await employee_factory(username="a", node_id=department.id)
        await employee_factory(username="b", node_id=department.id)

        assert await repo.count_employees(department.id) == 2
        assert await repo.count_children(department.id) == 0
        assert await repo.count_children(root.id) == 1

    async def test_all_loads_employees_without_lazy_raise(
        self, repo: PhonebookNodeRepository, employee_factory
    ) -> None:
        root = await repo.ensure_root_branch()
        department = (await repo.ensure_path("Отдел", root))["Отдел"]
        fired = await employee_factory(username="fired", node_id=department.id)
        fired.is_active = False

        nodes = await repo.all()

        department_node = next(node for node in nodes if node.ad_path == "Отдел")
        assert [employee.username for employee in department_node.employees] == [
            "fired"
        ]  # фильтрация неактивных — забота сервиса, не репозитория


class TestDeleteGuard:
    async def test_restrict_blocks_node_with_children(
        self, repo: PhonebookNodeRepository, savepoint
    ) -> None:
        root = await repo.ensure_root_branch()
        await repo.ensure_path("Отдел", root)

        # parent_id — RESTRICT: у родителя остаются дети, БД не даёт удалить.
        # Сервис проверяет это заранее и отдаёт 409 без порчи транзакции.
        async with savepoint():
            with pytest.raises(IntegrityError):
                await repo.delete(root)

    async def test_node_with_employees_detaches_them(
        self, repo: PhonebookNodeRepository, employee_factory
    ) -> None:
        """FK сотрудников — SET NULL, поэтому проверка «непустого» узла —
        обязанность сервиса (409): на уровне БД удаление прошло бы молча,
        и сотрудники «выпали» бы из справочника."""
        root = await repo.ensure_root_branch()
        department = (await repo.ensure_path("Отдел", root))["Отдел"]
        employee = await employee_factory(username="a", node_id=department.id)

        await repo.delete(department)

        assert employee.node_id is None
        assert await repo.get(department.id) is None

    async def test_empty_node_is_deletable(
        self, repo: PhonebookNodeRepository
    ) -> None:
        root = await repo.ensure_root_branch()
        department = (await repo.ensure_path("Отдел", root))["Отдел"]

        await repo.delete(department)

        assert await repo.get(department.id) is None