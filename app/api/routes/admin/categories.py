"""Админ: справочник категорий.

В отличие от публичного ``GET /api/categories``, здесь видны и отключённые —
их надо куда-то возвращать. Удаление только мягкое: ``tickets.category_id``
ссылается с ``ON DELETE RESTRICT``.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter

from app.api.deps import AdminDep, CategoryServiceDep
from app.infrastructure.db.models import Category
from app.schemas import CategoryCreate, CategoryRead, CategoryUpdate

router = APIRouter(prefix="/categories", tags=["admin"])


@router.get("", response_model=list[CategoryRead], summary="Все категории, включая отключённые")
async def list_categories(principal: AdminDep, service: CategoryServiceDep) -> list[Category]:
    return await service.list(active_only=False)


@router.post("", response_model=CategoryRead, status_code=201, summary="Создать категорию")
async def create_category(
    payload: CategoryCreate, principal: AdminDep, service: CategoryServiceDep
) -> Category:
    return await service.create(payload)


@router.patch("/{category_id}", response_model=CategoryRead, summary="Изменить категорию")
async def update_category(
    category_id: UUID,
    payload: CategoryUpdate,
    principal: AdminDep,
    service: CategoryServiceDep,
) -> Category:
    return await service.update(category_id, payload)


@router.delete(
    "/{category_id}",
    response_model=CategoryRead,
    summary="Выключить категорию (мягкое удаление)",
)
async def deactivate_category(
    category_id: UUID, principal: AdminDep, service: CategoryServiceDep
) -> Category:
    return await service.deactivate(category_id)
