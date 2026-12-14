"""Локальные учётные записи персонала.

Два правила, которые нельзя отдавать на откуп интерфейсу:

1. **Нельзя остаться без администратора.** Снятие роли или деактивация
   последнего активного ``admin`` блокируются (иначе система теряет точку
   настройки, а восстановить её можно только руками в БД).
2. **Нельзя выключить себя.** Даже когда администраторов двое: такой шаг обычно
   случайность, а разбираться придётся тому, кто остался.

Хэш пароля живёт только в колонке ``hashed_password`` и никогда не уходит в
схемы ответа.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, NotFound
from app.core.security import (
    MIN_PASSWORD_LENGTH,
    Principal,
    hash_password,
    password_change_timestamp,
)
from app.infrastructure.db.models import User, UserRole
from app.infrastructure.repositories.users import UserRepository, normalize_login
from app.schemas import UserCreate, UserUpdate
from app.services.unique import savepoint_as_conflict


class UserService:
    def __init__(self, session: AsyncSession, users: UserRepository) -> None:
        self._session = session
        self._users = users

    async def list(
        self,
        q: str | None = None,
        page: int = 1,
        size: int = 20,
        *,
        role: UserRole | None = None,
        include_inactive: bool = True,
    ) -> tuple[list[User], int]:
        return await self._users.list(q, page, size, role=role, include_inactive=include_inactive)

    async def get(self, user_id: UUID) -> User:
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise NotFound("Учётная запись не найдена")
        return user

    async def create(self, payload: UserCreate) -> User:
        login = normalize_login(payload.login)
        await self._ensure_login_free(login)

        user = User(
            login=login,
            hashed_password=hash_password(payload.password),
            full_name=payload.full_name.strip(),
            email=payload.email,
            role=payload.role,
            is_active=True,
            password_changed_at=password_change_timestamp(),
        )
        async with savepoint_as_conflict(self._session, f"Логин «{login}» уже занят"):
            await self._users.add(user)
        await self._session.commit()
        return user

    async def update(self, actor: Principal, user_id: UUID, payload: UserUpdate) -> User:
        user = await self.get(user_id)
        changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
        if not changes:
            raise Conflict("Нужно изменить хотя бы одно поле учётной записи")

        # Сначала «последний админ»: он даёт более существенную причину отказа,
        # чем самозапрет, и важен для целостности системы.
        await self._guard_last_admin(user, changes)
        self._guard_self_deactivation(actor, user, changes)

        if "full_name" in changes:
            name = (changes["full_name"] or "").strip()
            if not name:
                raise Conflict("ФИО не может быть пустым")
            user.full_name = name
        if "email" in changes:
            user.email = changes["email"]
        if "role" in changes and changes["role"] is not None:
            user.role = UserRole(changes["role"])
        if "is_active" in changes and changes["is_active"] is not None:
            user.is_active = bool(changes["is_active"])
        if changes.get("password"):
            user.hashed_password = hash_password(changes["password"])
            user.password_changed_at = password_change_timestamp()

        # login не обновляется, но SAVEPOINT страхует на случай нового уникального
        # столбца: конфликт обязан стать 409, а не 500 с убитой транзакцией.
        async with savepoint_as_conflict(self._session, "Изменение не применимо"):
            await self._users.save(user)
        await self._session.commit()
        return user

    async def set_password(self, user_id: UUID, password: str) -> User:
        user = await self.get(user_id)
        self._require_password_length(password)
        user.hashed_password = hash_password(password)
        user.password_changed_at = password_change_timestamp()
        await self._users.save(user)
        await self._session.commit()
        return user

    # -- защитные правила ------------------------------------------------
    def _guard_self_deactivation(
        self, actor: Principal, user: User, changes: dict[str, Any]
    ) -> None:
        wants_disable = changes.get("is_active") is False
        if wants_disable and actor.kind == "user" and actor.id == user.id:
            raise Conflict("Нельзя деактивировать собственную учётную запись")

    async def _guard_last_admin(self, user: User, changes: dict[str, Any]) -> None:
        """Нельзя оставить систему без активного администратора.

        Счётчик читается **до** записи: патч может одновременно понизить роль и
        выключить учётку, и тогда защищаться надо от обоих вариантов сразу.
        """
        if user.role is not UserRole.ADMIN or not user.is_active:
            return

        new_role = changes.get("role")
        loses_admin = new_role is not None and UserRole(new_role) is not UserRole.ADMIN
        loses_active = changes.get("is_active") is False
        if not (loses_admin or loses_active):
            return

        admins = await self._users.count_active_admins()
        if admins <= 1:
            reason = "деактивировать" if loses_active else "снять права у"
            raise Conflict(f"Нельзя {reason} последнего активного администратора")

    async def _ensure_login_free(self, login: str) -> None:
        if await self._users.get_by_login(login) is not None:
            raise Conflict(f"Логин «{login}» уже занят")

    @staticmethod
    def _require_password_length(password: str) -> None:
        if len(password or "") < MIN_PASSWORD_LENGTH:
            raise Conflict(f"Пароль должен быть не короче {MIN_PASSWORD_LENGTH} символов")
