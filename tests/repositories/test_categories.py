"""Repository tests: categories (step 10 acceptance)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import Category
from app.infrastructure.repositories.categories import CategoryRepository


@pytest.fixture
def repo(session: AsyncSession) -> CategoryRepository:
    return CategoryRepository(session)


class TestCrud:
    async def test_add_assigns_id_and_is_readable(
        self, repo: CategoryRepository, session: AsyncSession
    ) -> None:
        created = await repo.add(Category(name="Оборудование", description="Железо"))
        assert created.id is not None

        loaded = await repo.get(created.id)
        assert loaded is created
        assert loaded.description == "Железо"
        assert loaded.created_at is not None and loaded.updated_at is not None

    async def test_get_unknown_id_returns_none(self, repo: CategoryRepository) -> None:
        assert await repo.get(uuid.uuid4()) is None

    async def test_get_by_name_ignores_surrounding_spaces(
        self, repo: CategoryRepository, category_factory
    ) -> None:
        await category_factory(name="Сеть")
        assert (await repo.get_by_name("  Сеть  ")) is not None
        assert await repo.get_by_name("Прочее") is None

    async def test_save_persists_mutation(self, repo: CategoryRepository, category_factory) -> None:
        category = await category_factory(name="Доступы")
        category.is_active = False
        await repo.save(category)

        stored = await repo.get(category.id)
        assert stored is not None and stored.is_active is False

    async def test_duplicate_name_raises_integrity_error(
        self, repo: CategoryRepository, category_factory, savepoint
    ) -> None:
        await category_factory(name="Повтор")
        async with savepoint():
            with pytest.raises(IntegrityError):
                await repo.add(Category(name="Повтор"))


class TestList:
    async def test_active_only_filters_deactivated(
        self, repo: CategoryRepository, category_factory
    ) -> None:
        await category_factory(name="A1", is_active=True)
        await category_factory(name="A2", is_active=True)
        await category_factory(name="B1", is_active=False)

        active = await repo.list(active_only=True)
        everything = await repo.list(active_only=False)

        assert [c.name for c in active] == ["A1", "A2"]  # ordered by name
        assert len(everything) == 3

    async def test_returns_plain_list_not_tuple(self, repo: CategoryRepository) -> None:
        result = await repo.list()
        assert isinstance(result, list)


class TestTransactionOwnership:
    async def test_write_methods_never_commit(
        self, repo: CategoryRepository, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _forbidden() -> None:
            raise AssertionError("repository must not commit")

        monkeypatch.setattr(session, "commit", _forbidden)
        monkeypatch.setattr(session, "rollback", _forbidden)

        category = await repo.add(Category(name="Без коммита"))
        category.description = "изменено"
        await repo.save(category)
        await repo.list()
        await repo.get(category.id)
