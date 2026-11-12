"""Админ: структура телефонного справочника (узлы, порядок карточек).

Guard-а здесь нет намеренно: ``require_admin`` висит на агрегирующем
роутере ``/api/admin``, продублированный тип ``AdminDep`` — только для
опечаток в префиксе.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status

from app.api.deps import AdminDep, PhonebookAdminDep
from app.schemas.phonebook import (
    AdminNodeRead,
    EmployeeOrderRequest,
    NodeCreate,
    NodeUpdate,
)

router = APIRouter(prefix="/phonebook", tags=["admin"])


@router.get(
    "/nodes",
    response_model=list[AdminNodeRead],
    summary="Плоский список узлов со счётчиками",
)
async def list_nodes(
    principal: AdminDep,
    service: PhonebookAdminDep,
) -> list[AdminNodeRead]:
    """Структура справочника: AD-узлы (``is_mapped``) и ручные вперемешку.

    Счётчики — прямые, по самому узлу: решение об удалении принимается
    по его содержимому, а не по всему поддереву.
    """
    return await service.list_nodes()


@router.post(
    "/nodes",
    response_model=AdminNodeRead,
    status_code=status.HTTP_201_CREATED,
    summary="Создать филиал или подразделение",
)
async def create_node(
    payload: NodeCreate,
    principal: AdminDep,
    service: PhonebookAdminDep,
) -> AdminNodeRead:
    """Узел, созданный вручную, синхронизация не переименует и не удалит."""
    return await service.create(payload)


@router.patch(
    "/nodes/{node_id}",
    response_model=AdminNodeRead,
    summary="Переименовать, перенести, править контакты и порядок узла",
)
async def update_node(
    node_id: UUID,
    payload: NodeUpdate,
    principal: AdminDep,
    service: PhonebookAdminDep,
) -> AdminNodeRead:
    """Перенос узла проверяет циклы: поддерево не может стать собственным родителем."""
    return await service.update(node_id, payload)


@router.delete(
    "/nodes/{node_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Удалить пустой узел",
)
async def delete_node(
    node_id: UUID,
    principal: AdminDep,
    service: PhonebookAdminDep,
) -> None:
    """Непустой узел защищён 409: сначала перенесите людей и дочерние узлы."""
    await service.delete(node_id)


@router.post(
    "/nodes/{node_id}/employees/order",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Задать ручной порядок сотрудников узла",
)
async def order_employees(
    node_id: UUID,
    payload: EmployeeOrderRequest,
    principal: AdminDep,
    service: PhonebookAdminDep,
) -> None:
    """Порядок применяется целиком: чужие идентификаторы — 409, а не частичный результат."""
    await service.order_employees(node_id, payload.employee_ids)
