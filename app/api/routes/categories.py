"""Справочник категорий для форм заявки."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import CategoryServiceDep, PrincipalDep
from app.infrastructure.db.models import Category
from app.schemas import CategoryRead

router = APIRouter(prefix="/api/categories", tags=["categories"])


@router.get(
    "",
    response_model=list[CategoryRead],
    summary="Активные категории",
    description="Отдаёт только активные: отключенные остаются в истории тикетов.",
)
async def list_categories(principal: PrincipalDep, service: CategoryServiceDep) -> list[Category]:
    return await service.list(active_only=True)
