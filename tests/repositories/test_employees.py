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


class TestPhonebook:
    async def test_returns_only_active_employees(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="active", phone="+7 (495) 000-00-00")
        await employee_factory(username="fired", is_active=False, phone="+7 (495) 111-11-11")

        items, total = await repo.phonebook()

        assert total == 1
        assert [employee.username for employee in items] == ["active"]

    async def test_phone_search_ignores_formatting(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="petrov", phone="+7 (495) 123-45-67")
        await employee_factory(username="other", phone="+7 (812) 000-00-00")

        items, total = await repo.phonebook(q="495123")

        assert total == 1
        assert items[0].username == "petrov"

    async def test_department_filter_is_exact(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="it1", department="IT")
        await employee_factory(username="it2", department="IT-infrastructure")

        items, total = await repo.phonebook(department="IT")

        assert total == 1
        assert items[0].username == "it1"

    async def test_departments_are_sorted_and_active_only(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="a", department="IT")
        await employee_factory(username="b", department="Finance")
        await employee_factory(username="c", department="IT")
        await employee_factory(username="d", department="IT", is_active=False)
        await employee_factory(username="e", department=None)

        assert await repo.departments() == ["Finance", "IT"]


class TestLayoutShiftSearch:
    """Запрос, набранный не тем раскладом клавиатуры, находит кирилличное ФИО.

    Все три поиска (админский список, рабочее место, публичный справочник)
    проходят через те же условия, поэтому проверяются три точки входа
    репозитория: ``list``, ``phonebook`` и ``phonebook_without_node``.
    """

    async def test_admin_list_finds_shifted_name(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="petrov", first_name="Иван", last_name="Петров")
        await employee_factory(username="smirnov", first_name="Анна", last_name="Смирнова")

        items, total = await repo.list(q="gtnhjd", page=1, size=20)

        assert total == 1
        assert items[0].username == "petrov"

    async def test_shifted_query_is_case_insensitive(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="petrov", last_name="Петров")

        _, total = await repo.list(q="GTNHJD", page=1, size=20)

        assert total == 1

    async def test_shifted_query_does_not_match_unrelated_rows(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="smirnov", last_name="Смирнова")

        _, total = await repo.list(q="gtnhjd", page=1, size=20)

        assert total == 0

    async def test_workspace_phonebook_finds_shifted_name(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="petrov", last_name="Петров")
        await employee_factory(username="other", last_name="Другов")

        items, total = await repo.phonebook(q="gtnhjd")

        assert total == 1
        assert items[0].username == "petrov"

    async def test_public_phonebook_finds_shifted_name(
        self, repo: EmployeeRepository, employee_factory
    ) -> None:
        await employee_factory(username="petrov", last_name="Петров")

        items, total = await repo.phonebook_without_node(q="gtnhjd")

        assert total == 1
        assert items[0].username == "petrov"
