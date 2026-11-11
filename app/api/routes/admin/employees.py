"""Админ: справочник сотрудников и запуск синхронизации с AD.

Синхронизация — единственная админская операция, которая уходит в фон целиком:
обход каталога на тысячах записей не должен висеть в HTTP-запросе. Ответ — 202,
результат и причина сбоя читаются из ``ad_configuration`` (``GET /config/ldap``).
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Query

from app.api.deps import AdminDep, EmployeeSyncDep
from app.core.pagination import PageParams
from app.infrastructure.db.models import Employee
from app.schemas import EmployeeRead, EmployeeUpdate, Page, SyncAccepted
from app.workers import jobs

router = APIRouter(prefix="/employees", tags=["admin"])


@router.get("", response_model=Page[EmployeeRead], summary="Сотрудники из справочника AD")
async def list_employees(
    principal: AdminDep,
    service: EmployeeSyncDep,
    q: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[EmployeeRead]:
    params = PageParams(page=page, size=size)
    items, total = await service.list_directory(q, params.page, params.size)
    return Page[EmployeeRead].build(
        [EmployeeRead.model_validate(employee) for employee in items], total, params
    )


@router.patch(
    "/{employee_id}",
    response_model=EmployeeRead,
    summary="Изменить карточку сотрудника вручную",
)
async def update_employee(
    employee_id: UUID,
    data: EmployeeUpdate,
    principal: AdminDep,
    service: EmployeeSyncDep,
) -> Employee:
    """Правка карточки администратором.

    Поля, которых нет в теле, не меняются; изменённые «закрепляются» за
    карточкой и перестают перезаписываться синхронизацией с AD.
    """
    return await service.update_employee(employee_id, data, actor=principal.name)


@router.post(
    "/{employee_id}/reset-manual",
    response_model=EmployeeRead,
    summary="Вернуть поля карточки под управление AD",
)
async def reset_employee_manual_fields(
    employee_id: UUID,
    principal: AdminDep,
    service: EmployeeSyncDep,
) -> Employee:
    """Снять ручные правки: следующий проход каталога обновит поля снова."""
    return await service.reset_manual(employee_id, actor=principal.name)


@router.post(
    "/sync",
    response_model=SyncAccepted,
    status_code=202,
    summary="Запустить синхронизацию справочника с Active Directory",
)
async def sync_employees(
    principal: AdminDep,
    background_tasks: BackgroundTasks,
) -> SyncAccepted:
    """Задание открывает собственную сессию: request-сессия к этому моменту закрыта."""
    background_tasks.add_task(jobs.run_employee_sync)
    return SyncAccepted()
