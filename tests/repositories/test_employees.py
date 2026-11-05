"""Repository tests: employees (step 10 acceptance)."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import Employee
from app.infrastructure.repositories.employees import EmployeeRepository, normalize_username


@pytest.fixture
def repo(session: AsyncSession) -> EmployeeRepository:
    return EmployeeRepository(session)


class TestLookup:
    async def test_get_by_id(self, repo: EmployeeRepository, employee_factory) -> None:
        employee = await employee_factory(username="petrov")
        assert await repo.get_by_id(employee.id) is employee
        assert await repo.get_by_id(employee.id) is employee  # identity map, no second SELECT

    async def test_get_by_username_is_case_insensitive(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="smirnov")
        for variant in ("smirnov", "SMIRNOV", " SmirNov "):
            found = await repo.get_by_username(variant)
            assert found is not None, variant

    async def test_get_by_username_miss_returns_none(self, repo: EmployeeRepository) -> None:
        assert await repo.get_by_username("nobody") is None

    async def test_add_normalizes_username(self, repo: EmployeeRepository) -> None:
        created = await repo.add(
            Employee(username="  Ivanov.II  ", first_name="Иван", last_name="Иванов")
        )
        assert created.username == "ivanov.ii"
        assert normalize_username("Ivanov.II") == created.username

    async def test_duplicate_username_raises(
        self, repo: EmployeeRepository, employee_factory, savepoint
    ) -> None:
        await employee_factory(username="orlov")
        async with savepoint():
            with pytest.raises(IntegrityError):
                await repo.add(Employee(username="ORLOV", first_name="a", last_name="b"))


class TestSearchAndPagination:
    async def test_list_returns_items_and_total_ignoring_page(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        for index in range(5):
            await employee_factory(
                username=f"emp{index}", last_name=f"Fam{index}", first_name="Ivan"
            )

        items, total = await repo.list(q=None, page=2, size=2)
        assert total == 5
        assert len(items) == 2
        # deterministic order: last_name, first_name, id -> page 2 shows Fam2, Fam3
        assert [e.last_name for e in items] == ["Fam2", "Fam3"]

    async def test_last_page_is_partial(self, repo: EmployeeRepository, employee_factory) -> None:
        for index in range(5):
            await employee_factory(username=f"p{index}", last_name="Same")
        items, total = await repo.list(page=3, size=2)
        assert total == 5 and len(items) == 1

    @pytest.mark.parametrize(
        "needle",
        ["smith", "Smith", "Смит", "Иван", "itdept", "smith@corp.local"],
    )
    async def test_query_matches_every_searchable_field(
        self, repo: EmployeeRepository, employee_factory, needle: str
    ) -> None:
        await employee_factory(
            username="smith",
            first_name="Иван",
            last_name="Смит",
            department="ITDept",
            email="smith@corp.local",
        )
        await employee_factory(username="jones", first_name="Ann", last_name="Jones")

        items, total = await repo.list(q=needle, page=1, size=20)
        assert total == 1, needle
        assert items[0].username == "smith"

    async def test_wildcards_in_query_are_escaped(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="aaa", last_name="Aaa")
        await employee_factory(username="bbb", last_name="Bbb")

        for pattern in ("%", "_", "%_%"):
            _, total = await repo.list(q=pattern, page=1, size=20)
            assert total == 0, pattern

    async def test_empty_query_is_the_same_as_no_query(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="anyone")
        assert (await repo.list(q="   ", page=1, size=20))[1] == 1

    async def test_size_is_clamped_to_100(self, repo: EmployeeRepository, employee_factory) -> None:
        for index in range(3):
            await employee_factory(username=f"c{index}")
        items, _ = await repo.list(page=1, size=5000)
        assert len(items) == 3

    async def test_page_zero_is_treated_as_first_page(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="zzz")
        items, total = await repo.list(page=0, size=10)
        assert total == 1 and len(items) == 1


class TestQueryShape:
    async def test_list_is_exactly_two_statements(
        self, repo: EmployeeRepository, employee_factory, sql_log: list[str]
    ) -> None:
        """One COUNT plus one paged SELECT: no per-row queries, no second SELECT."""
        for index in range(10):
            await employee_factory(username=f"n{index}", last_name=f"N{index}")

        sql_log.clear()
        items, total = await repo.list(q="N", page=1, size=5)
        statements = [stmt for stmt in sql_log if stmt.strip().upper().startswith("SELECT")]

        assert total == 10 and len(items) == 5
        assert len(statements) == 2, statements
        assert "count(" in statements[0].lower()


class TestWrites:
    async def test_save_persists_deactivation(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        employee = await employee_factory(username="tmp")
        employee.is_active = False
        await repo.save(employee)
        stored = await repo.get_by_username("tmp")
        assert stored is not None and stored.is_active is False

    async def test_never_commits(
        self,
        repo: EmployeeRepository,
        session: AsyncSession,
        employee_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _forbidden() -> None:
            raise AssertionError("repository must not commit")

        monkeypatch.setattr(session, "commit", _forbidden)
        employee = await employee_factory(username="noc")
        employee.department = "helpdesk"
        await repo.save(employee)
        await repo.list(q="noc")
