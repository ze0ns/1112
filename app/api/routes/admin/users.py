"""Админ: локальные учётные записи ИТ-отдела.

Правила «последнего администратора» и «нельзя выключить себя» живёт в
``UserService``; маршрут только передаёт, кто действует.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import AdminDep, UserServiceDep
from app.core.pagination import PageParams
from app.infrastructure.db.models import User, UserRole
from app.schemas import Page, UserCreate, UserRead, UserUpdate

router = APIRouter(prefix="/users", tags=["admin"])


@router.get("", response_model=Page[UserRead], summary="Список учётных записей")
async def list_users(
    principal: AdminDep,
    service: UserServiceDep,
    q: str | None = None,
    role: UserRole | None = None,
    include_inactive: Annotated[bool, Query()] = True,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[UserRead]:
    params = PageParams(page=page, size=size)
    items, total = await service.list(
        q, params.page, params.size, role=role, include_inactive=include_inactive
    )
    return Page[UserRead].build([UserRead.model_validate(user) for user in items], total, params)


@router.post("", response_model=UserRead, status_code=201, summary="Создать инженера или админа")
async def create_user(payload: UserCreate, principal: AdminDep, service: UserServiceDep) -> User:
    return await service.create(payload)


@router.patch("/{user_id}", response_model=UserRead, summary="Изменить учётную запись")
async def update_user(
    user_id: UUID,
    payload: UserUpdate,
    principal: AdminDep,
    service: UserServiceDep,
) -> User:
    return await service.update(principal, user_id, payload)
