"""Persistence adapter for local staff accounts."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import PageParams
from app.infrastructure.db.models import User, UserRole
from app.infrastructure.repositories.search import like_pattern


def normalize_login(login: str) -> str:
    """Logins are matched case-insensitively at the door but stored lower-case."""
    return login.strip().lower()


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, user_id: UUID) -> User | None:
        return await self._session.get(User, user_id)

    async def get_by_login(self, login: str) -> User | None:
        return await self._session.scalar(select(User).where(User.login == normalize_login(login)))

    async def increment_failed_attempts(self, user_id: UUID) -> int:
        """Атомарно увеличивает счётчик неудачных входов и возвращает новый.

        ``UPDATE ... RETURNING`` — параллельные попытки подбора не теряют
        инкремент (в отличие от записи через ORM-объект).
        """
        attempts = await self._session.scalar(
            update(User)
            .where(User.id == user_id)
            .values(failed_attempts=User.failed_attempts + 1)
            .returning(User.failed_attempts)
        )
        return int(attempts or 0)

    async def lock_until(self, user_id: UUID, until: datetime) -> None:
        """Временно блокирует учётную запись до указанного момента."""
        await self._session.execute(
            update(User).where(User.id == user_id).values(locked_until=until)
        )

    async def reset_login_failures(self, user_id: UUID) -> None:
        """Успешный вход: обнулить счётчик и снять блокировку."""
        await self._session.execute(
            update(User).where(User.id == user_id).values(failed_attempts=0, locked_until=None)
        )

    async def list_active_staff(self) -> list[User]:
        """Активные локальные учётные записи — кандидаты в исполнители."""
        rows = await self._session.scalars(
            select(User)
            .where(User.is_active.is_(True))
            .order_by(User.full_name, User.login)
        )
        return list(rows.all())

    async def list(
        self,
        q: str | None = None,
        page: int = 1,
        size: int = 20,
        *,
        role: UserRole | None = None,
        include_inactive: bool = True,
    ) -> tuple[list[User], int]:
        conditions: list[Any] = []
        if role is not None:
            conditions.append(User.role == role)
        if not include_inactive:
            conditions.append(User.is_active.is_(True))
        if q and q.strip():
            pattern = like_pattern(q)
            conditions.append(
                or_(
                    User.login.ilike(pattern),
                    User.full_name.ilike(pattern),
                    User.email.ilike(pattern),
                )
            )

        params = PageParams(page=page, size=size)
        params = PageParams(page=page, size=size)
        total = await self._session.scalar(
            select(func.count()).select_from(User).where(*conditions)
        )
        rows = await self._session.scalars(
            select(User)
            .where(*conditions)
            .order_by(User.full_name, User.login)
            .offset(params.offset)
            .limit(params.limit)
        )
        return list(rows.all()), int(total or 0)

    async def count_active_admins(self) -> int:
        """Guards the "last administrator cannot be removed" rule (step 17)."""
        total = await self._session.scalar(
            select(func.count())
            .select_from(User)
            .where(User.role == UserRole.ADMIN, User.is_active.is_(True))
        )
        return int(total or 0)

    async def add(self, user: User) -> User:
        user.login = normalize_login(user.login)
        self._session.add(user)
        await self._session.flush()
        return user

    async def save(self, user: User) -> User:
        user.login = normalize_login(user.login)
        await self._session.flush()
        return user
