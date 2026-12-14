"""CategoryService и UserService: CRUD, уникальность и защита администратора."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, NotFound
from app.core.security import Principal, hash_password, verify_password
from app.infrastructure.db.models import Category, User, UserRole
from app.infrastructure.repositories.categories import CategoryRepository
from app.infrastructure.repositories.users import UserRepository
from app.schemas import CategoryCreate, CategoryUpdate, UserCreate, UserRead, UserUpdate
from app.services.categories import CategoryService
from app.services.users import UserService

PASSWORD = "quite-long-pass"


@pytest.fixture
def categories(session: AsyncSession, category_factory) -> CategoryService:
    return CategoryService(session, CategoryRepository(session))


@pytest.fixture
def users_service(session: AsyncSession) -> UserService:
    return UserService(session, UserRepository(session))


@pytest.fixture
def commits(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    state = {"count": 0}

    async def _counting_commit(*args: object, **kwargs: object) -> None:
        state["count"] += 1

    monkeypatch.setattr(session, "commit", _counting_commit)
    return state


def actor(user: User) -> Principal:
    return Principal(id=user.id, kind="user", role=user.role.value, name=user.full_name)


async def count_categories(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(Category)) or 0)


class TestCategoryCreate:
    async def test_creates_and_commits(
        self, categories: CategoryService, session: AsyncSession, commits: dict[str, int]
    ) -> None:
        created = await categories.create(CategoryCreate(name="  Сеть  ", description="  VPN  "))

        assert created.id is not None
        assert created.name == "Сеть"
        assert created.description == "VPN"
        assert created.is_active is True
        assert commits["count"] == 1
        assert await session.scalar(select(Category).where(Category.id == created.id)) is created

    async def test_blank_description_is_stored_as_null(self, categories: CategoryService) -> None:
        created = await categories.create(CategoryCreate(name="Печать", description="   "))
        assert created.description is None

    def test_blank_name_is_rejected_by_the_schema(self) -> None:
        """Пробельное имя — ошибка ввода (422 на HTTP), а не конфликт (409)."""
        with pytest.raises(ValidationError, match="Название не может быть пустым"):
            CategoryCreate(name="   ")

    async def test_blank_name_is_still_caught_by_the_service(
        self, categories: CategoryService, commits
    ) -> None:
        """Оборона второго эшелона: вызов, минуя схему (CLI, миграции данных)."""
        with pytest.raises(Conflict, match="не может быть пустым"):
            await categories.create(CategoryCreate.model_construct(name="   ", is_active=True))
        assert commits["count"] == 0

    async def test_duplicate_name_conflicts(
        self, categories: CategoryService, session: AsyncSession, category_factory, commits
    ) -> None:
        await category_factory(name="Оборудование")

        with pytest.raises(Conflict, match="уже существует"):
            await categories.create(CategoryCreate(name="Оборудование"))

        assert commits["count"] == 0
        assert await count_categories(session) == 1

    async def test_deactivated_category_still_blocks_the_name(
        self, categories: CategoryService, category_factory
    ) -> None:
        """Имя занято и после мягкого удаления: старые тикеты на него ссылаются."""
        await category_factory(name="Сеть", is_active=False)

        with pytest.raises(Conflict):
            await categories.create(CategoryCreate(name="Сеть"))

    async def test_race_is_mapped_to_conflict_and_transaction_survives(
        self,
        categories: CategoryService,
        session: AsyncSession,
        category_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Гонка: предпроверку обошёл второй запрос, UNIQUE поймал — SAVEPOINT спас транзакцию."""
        existing = await category_factory(name="Гонка")

        async def _blind(self: CategoryRepository, name: str) -> None:
            return None

        monkeypatch.setattr(CategoryRepository, "get_by_name", _blind)

        with pytest.raises(Conflict, match="уже существует"):
            await categories.create(CategoryCreate(name="Гонка"))

        # Транзакция жива: чтение после конфликта работает, исходная строка цела.
        found = await session.scalar(select(Category).where(Category.name == "Гонка"))
        assert found is existing
        assert await count_categories(session) == 1


class TestCategoryListAndUpdate:
    async def test_list_active_only(self, categories: CategoryService, category_factory) -> None:
        await category_factory(name="A1")
        await category_factory(name="A2")
        await category_factory(name="B1", is_active=False)

        active = await categories.list(active_only=True)
        every = await categories.list(active_only=False)

        assert [c.name for c in active] == ["A1", "A2"]
        assert len(every) == 3

    async def test_get_unknown_is_404(self, categories: CategoryService) -> None:
        import uuid

        with pytest.raises(NotFound):
            await categories.get(uuid.uuid4())

    async def test_update_fields(self, categories: CategoryService, category_factory) -> None:
        category = await category_factory(name="Старое", description="описание")

        updated = await categories.update(
            category.id, CategoryUpdate(name="  Новое  ", description=None, is_active=False)
        )

        assert updated.name == "Новое"
        assert updated.description is None
        assert updated.is_active is False

    async def test_rename_to_own_name_is_allowed(
        self, categories: CategoryService, category_factory
    ) -> None:
        category = await category_factory(name="Сеть")

        updated = await categories.update(category.id, CategoryUpdate(name="Сеть"))
        assert updated.id == category.id

    async def test_rename_to_existing_conflicts(
        self, categories: CategoryService, category_factory
    ) -> None:
        first = await category_factory(name="Первая")
        await category_factory(name="Вторая")

        with pytest.raises(Conflict, match="уже существует"):
            await categories.update(first.id, CategoryUpdate(name="Вторая"))

    async def test_empty_patch_is_rejected(
        self, categories: CategoryService, category_factory, commits
    ) -> None:
        category = await category_factory(name="Пусто")

        with pytest.raises(Conflict, match="хотя бы одно поле"):
            await categories.update(category.id, CategoryUpdate.model_validate({}))
        assert commits["count"] == 0

    async def test_blank_name_on_update_is_rejected(
        self, categories: CategoryService, category_factory
    ) -> None:
        category = await category_factory(name="Норм")

        with pytest.raises(ValidationError, match="Название не может быть пустым"):
            CategoryUpdate(name="   ")

        with pytest.raises(Conflict, match="не может быть пустым"):
            await categories.update(
                category.id, CategoryUpdate.model_construct(name="   ", is_active=None)
            )


class TestCategorySoftDelete:
    async def test_deactivate_keeps_the_row(
        self, categories: CategoryService, session: AsyncSession, category_factory, commits
    ) -> None:
        category = await category_factory(name="Устарела")

        result = await categories.deactivate(category.id)

        assert result.is_active is False
        assert await count_categories(session) == 1
        assert commits["count"] == 1

    async def test_deactivate_is_idempotent(
        self, categories: CategoryService, category_factory, commits
    ) -> None:
        category = await category_factory(name="Уже выключена", is_active=False)

        result = await categories.deactivate(category.id)

        assert result.is_active is False
        assert commits["count"] == 0

    async def test_deactivated_disappears_from_active_list(
        self, categories: CategoryService, category_factory
    ) -> None:
        category = await category_factory(name="Скрытая")
        await categories.deactivate(category.id)

        assert await categories.list(active_only=True) == []
        assert len(await categories.list(active_only=False)) == 1


class TestUserCreate:
    async def test_login_is_lowercased_and_password_hashed(
        self, users_service: UserService, commits: dict[str, int]
    ) -> None:
        created = await users_service.create(
            UserCreate(login="  Petrov.P  ", password=PASSWORD, full_name="  Пётр  ")
        )

        assert created.login == "petrov.p"
        assert created.full_name == "Пётр"
        assert created.role is UserRole.ENGINEER
        assert created.hashed_password != PASSWORD
        assert created.hashed_password.startswith("$2b$")
        assert verify_password(PASSWORD, created.hashed_password)
        assert commits["count"] == 1

    @pytest.mark.parametrize("duplicate", ["odmin", "ODMIN", " Odmin "])
    async def test_duplicate_login_conflicts(
        self, users_service: UserService, user_factory, duplicate: str, commits
    ) -> None:
        await user_factory(login="odmin", role=UserRole.ADMIN)

        with pytest.raises(Conflict, match="уже занят"):
            await users_service.create(
                UserCreate(login=duplicate, password=PASSWORD, full_name="Дубль")
            )
        assert commits["count"] == 0

    async def test_race_conflict_keeps_transaction_usable(
        self,
        users_service: UserService,
        session: AsyncSession,
        user_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await user_factory(login="eng")

        async def _blind(self: UserRepository, login: str) -> None:
            return None

        monkeypatch.setattr(UserRepository, "get_by_login", _blind)

        with pytest.raises(Conflict, match="уже занят"):
            await users_service.create(UserCreate(login="eng", password=PASSWORD, full_name="E"))

        assert await session.scalar(select(User).where(User.login == "eng")) is not None

    async def test_admin_role_can_be_created(
        self, users_service: UserService, user_factory
    ) -> None:
        admin = await users_service.create(
            UserCreate(login="second", password=PASSWORD, full_name="Второй", role=UserRole.ADMIN)
        )
        assert admin.role is UserRole.ADMIN


class TestUserList:
    async def test_filters_and_total(self, users_service: UserService, user_factory) -> None:
        await user_factory(login="a1", full_name="Альфа", role=UserRole.ADMIN)
        await user_factory(login="b1", full_name="Бета", role=UserRole.ENGINEER)
        await user_factory(
            login="b2", full_name="Бета Второй", role=UserRole.ENGINEER, is_active=False
        )

        everything, total = await users_service.list()
        engineers, engineers_total = await users_service.list(role=UserRole.ENGINEER)
        active_only, active_total = await users_service.list(include_inactive=False)
        searched, searched_total = await users_service.list(q="Бета В")

        assert (total, engineers_total, active_total, searched_total) == (3, 2, 2, 1)
        assert [u.login for u in searched] == ["b2"]

    async def test_pagination(self, users_service: UserService, user_factory) -> None:
        for index in range(5):
            await user_factory(login=f"u{index}", full_name=f"User {index}")

        items, total = await users_service.list(page=2, size=2)
        assert total == 5 and len(items) == 2


class TestUserUpdate:
    async def test_partial_update(self, users_service: UserService, user_factory, commits) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN, full_name="Первый")
        target = await user_factory(login="eng", full_name="Инженер", email="eng@corp.local")

        updated = await users_service.update(
            actor(admin), target.id, UserUpdate(full_name="Инженер Младший", email=None)
        )

        assert updated.full_name == "Инженер Младший"
        assert updated.email is None
        assert updated.role is UserRole.ENGINEER
        assert commits["count"] == 1

    async def test_password_change_via_update_invalidates_the_old_one(
        self, users_service: UserService, user_factory
    ) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)
        target = await user_factory(login="eng", hashed_password=hash_password(PASSWORD))
        old_hash = target.hashed_password

        updated = await users_service.update(
            actor(admin), target.id, UserUpdate(password="another-long-pass")
        )

        assert updated.hashed_password != old_hash
        assert verify_password("another-long-pass", updated.hashed_password)
        assert not verify_password(PASSWORD, updated.hashed_password)
        # Момент смены должен быть зафиксирован: по нему deps отклоняет
        # токены, выданные до смены пароля.
        assert updated.password_changed_at is not None
        assert updated.password_changed_at.microsecond == 0

    async def test_update_without_password_keeps_change_timestamp(
        self, users_service: UserService, user_factory
    ) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)
        target = await user_factory(login="eng", hashed_password=hash_password(PASSWORD))

        updated = await users_service.update(
            actor(admin), target.id, UserUpdate(full_name="Новое ФИО")
        )

        assert updated.password_changed_at is None

    async def test_unknown_user_is_404(self, users_service: UserService, user_factory) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)
        import uuid

        with pytest.raises(NotFound):
            await users_service.update(actor(admin), uuid.uuid4(), UserUpdate(full_name="X"))

    async def test_empty_patch_is_rejected(
        self, users_service: UserService, user_factory, commits
    ) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)

        with pytest.raises(Conflict, match="хотя бы одно поле"):
            await users_service.update(actor(admin), admin.id, UserUpdate.model_validate({}))
        assert commits["count"] == 0

    def test_blank_full_name_never_reaches_the_service(self) -> None:
        """Схема отсекает пробельное ФИО раньше (422), чем сервис (409)."""
        with pytest.raises(ValidationError, match="full_name"):
            UserUpdate(full_name="   ")


class TestLastAdminProtection:
    async def test_deactivating_the_only_admin_is_blocked(
        self, users_service: UserService, user_factory, commits
    ) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)

        with pytest.raises(Conflict, match="последнего активного администратора"):
            await users_service.update(actor(admin), admin.id, UserUpdate(is_active=False))
        assert commits["count"] == 0

    async def test_demoting_the_only_admin_is_blocked(
        self, users_service: UserService, user_factory
    ) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)

        with pytest.raises(Conflict, match="последнего активного администратора"):
            await users_service.update(actor(admin), admin.id, UserUpdate(role=UserRole.ENGINEER))

    async def test_inactive_admin_does_not_count_as_protection(
        self, users_service: UserService, user_factory
    ) -> None:
        active = await user_factory(login="odmin", role=UserRole.ADMIN)
        await user_factory(login="old_admin", role=UserRole.ADMIN, is_active=False)

        with pytest.raises(Conflict, match="последнего активного администратора"):
            await users_service.update(actor(active), active.id, UserUpdate(role=UserRole.ENGINEER))

    async def test_demoting_is_allowed_when_two_admins_are_active(
        self, users_service: UserService, user_factory
    ) -> None:
        first = await user_factory(login="odmin", role=UserRole.ADMIN)
        second = await user_factory(login="admin2", role=UserRole.ADMIN)

        demoted = await users_service.update(
            actor(first), second.id, UserUpdate(role=UserRole.ENGINEER)
        )
        assert demoted.role is UserRole.ENGINEER

    async def test_harmless_update_of_the_only_admin_is_allowed(
        self, users_service: UserService, user_factory
    ) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)

        updated = await users_service.update(
            actor(admin), admin.id, UserUpdate(full_name="Новое ФИО")
        )
        assert updated.full_name == "Новое ФИО"
        assert updated.role is UserRole.ADMIN and updated.is_active is True

    async def test_role_same_value_is_not_treated_as_demotion(
        self, users_service: UserService, user_factory
    ) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)

        updated = await users_service.update(
            actor(admin), admin.id, UserUpdate(role=UserRole.ADMIN)
        )
        assert updated.role is UserRole.ADMIN

    async def test_engineer_can_be_demoted_or_disabled_freely(
        self, users_service: UserService, user_factory
    ) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)
        engineer = await user_factory(login="eng", role=UserRole.ENGINEER)

        updated = await users_service.update(actor(admin), engineer.id, UserUpdate(is_active=False))
        assert updated.is_active is False


class TestSelfDeactivation:
    async def test_admin_cannot_disable_own_account_even_with_a_peer(
        self, users_service: UserService, user_factory
    ) -> None:
        first = await user_factory(login="odmin", role=UserRole.ADMIN)
        await user_factory(login="admin2", role=UserRole.ADMIN)

        with pytest.raises(Conflict, match="собственную учётную запись"):
            await users_service.update(actor(first), first.id, UserUpdate(is_active=False))

    async def test_another_admin_can_disable_the_first_one(
        self, users_service: UserService, user_factory
    ) -> None:
        first = await user_factory(login="odmin", role=UserRole.ADMIN)
        second = await user_factory(login="admin2", role=UserRole.ADMIN)

        updated = await users_service.update(actor(second), first.id, UserUpdate(is_active=False))
        assert updated.is_active is False

    async def test_self_guard_applies_only_to_staff_principals(
        self, users_service: UserService, user_factory
    ) -> None:
        """Самозапрет сравнивает только staff-принципалов.

        Маршрут и так закрыт ``require_admin``, но сервис не должен полагаться на
        то, что вызвали именно оттуда: employee-принципал с тем же id не «сам».
        """
        target = await user_factory(login="odmin", role=UserRole.ADMIN)
        await user_factory(login="admin2", role=UserRole.ADMIN)
        intruder = Principal(id=target.id, kind="employee", role="employee", name="Чужой")

        updated = await users_service.update(intruder, target.id, UserUpdate(is_active=False))
        assert updated.is_active is False


class TestSetPassword:
    async def test_sets_new_password(
        self, users_service: UserService, user_factory, commits
    ) -> None:
        user = await user_factory(login="eng", hashed_password=hash_password(PASSWORD))

        updated = await users_service.set_password(user.id, "brand-new-password")

        assert verify_password("brand-new-password", updated.hashed_password)
        assert updated.password_changed_at is not None
        assert commits["count"] == 1

    @pytest.mark.parametrize("password", ["", "short", "x" * 9])
    async def test_short_password_is_rejected(
        self, users_service: UserService, user_factory, password: str
    ) -> None:
        user = await user_factory(login="eng")

        with pytest.raises(Conflict, match="не короче 10"):
            await users_service.set_password(user.id, password)

    async def test_unknown_user_is_404(self, users_service: UserService) -> None:
        import uuid

        with pytest.raises(NotFound):
            await users_service.set_password(uuid.uuid4(), "quite-long-pass")


class TestNoPasswordExposure:
    async def test_read_schema_never_carries_a_password(
        self, users_service: UserService, user_factory
    ) -> None:
        created = await users_service.create(
            UserCreate(login="eng", password=PASSWORD, full_name="Инженер")
        )
        dumped = UserRead.model_validate(created).model_dump()

        assert "hashed_password" not in dumped
        assert PASSWORD not in str(dumped)
        assert created.hashed_password.startswith("$2b$")

    async def test_update_never_puts_a_hash_into_the_response(
        self, users_service: UserService, user_factory
    ) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN)
        target = await user_factory(login="eng", hashed_password=hash_password(PASSWORD))

        updated = await users_service.update(
            actor(admin), target.id, UserUpdate(password="new-long-pass")
        )
        dumped = UserRead.model_validate(updated).model_dump()

        assert "new-long-pass" not in str(dumped)
        assert "$2b$" not in str(dumped)
