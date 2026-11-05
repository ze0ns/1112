"""Repository tests: local staff accounts (step 10 acceptance)."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import User, UserRole
from app.infrastructure.repositories.users import UserRepository, normalize_login


@pytest.fixture
def repo(session: AsyncSession) -> UserRepository:
    return UserRepository(session)


class TestLookup:
    async def test_get_by_id(self, repo: UserRepository, user_factory) -> None:
        user = await user_factory(login="eng1")
        assert await repo.get_by_id(user.id) is user

    async def test_get_by_login_is_case_insensitive(
        self, repo: UserRepository, user_factory
    ) -> None:
        await user_factory(login="eng1")
        assert await repo.get_by_login("Eng1") is not None
        assert await repo.get_by_login("  ENG1 ") is not None

    async def test_get_by_login_miss_returns_none(self, repo: UserRepository) -> None:
        assert await repo.get_by_login("ghost") is None

    async def test_add_normalizes_login(self, repo: UserRepository) -> None:
        created = await repo.add(
            User(login="  Admin2 ", hashed_password="x" * 60, full_name="A", role=UserRole.ADMIN)
        )
        assert created.login == "admin2"
        assert normalize_login("Admin2") == created.login

    async def test_duplicate_login_raises(
        self, repo: UserRepository, user_factory, savepoint
    ) -> None:
        await user_factory(login="dup")
        async with savepoint():
            with pytest.raises(IntegrityError):
                await repo.add(
                    User(
                        login="DUP",
                        hashed_password="x" * 60,
                        full_name="D",
                        role=UserRole.ENGINEER,
                    )
                )


class TestListing:
    async def test_list_returns_items_and_total(self, repo: UserRepository, user_factory) -> None:
        for index in range(4):
            await user_factory(login=f"u{index}", full_name=f"User {index}")
        items, total = await repo.list(page=2, size=3)
        assert total == 4 and len(items) == 1

    async def test_list_filters_by_role(self, repo: UserRepository, user_factory) -> None:
        await user_factory(login="a1", role=UserRole.ADMIN)
        await user_factory(login="e1", role=UserRole.ENGINEER)
        await user_factory(login="e2", role=UserRole.ENGINEER)

        admins, total = await repo.list(role=UserRole.ADMIN)
        assert total == 1 and admins[0].login == "a1"

    async def test_include_inactive_toggle(self, repo: UserRepository, user_factory) -> None:
        await user_factory(login="live")
        await user_factory(login="dead", is_active=False)

        _, total_all = await repo.list()
        _, total_active = await repo.list(include_inactive=False)
        assert total_all == 2 and total_active == 1

    async def test_search_matches_login_name_and_email(
        self, repo: UserRepository, user_factory
    ) -> None:
        await user_factory(login="petrov", full_name="Пётр", email="petrov@corp.local")
        await user_factory(login="sidorov", full_name="Сидор", email="sidorov@corp.local")

        for needle in ("petr", "Пётр", "petrov@corp"):
            items, total = await repo.list(q=needle)
            assert total == 1 and items[0].login == "petrov", needle

    async def test_wildcards_in_search_are_escaped(
        self, repo: UserRepository, user_factory
    ) -> None:
        await user_factory(login="plain")
        _, total = await repo.list(q="%")
        assert total == 0


class TestAdminCount:
    async def test_counts_only_active_admins(self, repo: UserRepository, user_factory) -> None:
        await user_factory(login="odmin", role=UserRole.ADMIN)
        await user_factory(login="admin2", role=UserRole.ADMIN, is_active=False)
        await user_factory(login="eng", role=UserRole.ENGINEER)

        assert await repo.count_active_admins() == 1

    async def test_zero_when_no_admins(self, repo: UserRepository) -> None:
        assert await repo.count_active_admins() == 0

    async def test_count_tracks_deactivation(self, repo: UserRepository, user_factory) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)
        assert await repo.count_active_admins() == 1

        admin.is_active = False
        await repo.save(admin)
        assert await repo.count_active_admins() == 0


class TestTransactionOwnership:
    async def test_never_commits(
        self,
        repo: UserRepository,
        session: AsyncSession,
        user_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _forbidden() -> None:
            raise AssertionError("repository must not commit")

        monkeypatch.setattr(session, "commit", _forbidden)
        user = await user_factory(login="noc")
        user.full_name = "Обновлено"
        await repo.save(user)
        await repo.list()
        await repo.count_active_admins()
