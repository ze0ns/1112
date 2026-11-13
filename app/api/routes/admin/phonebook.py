"""Админ: структура телефонного справочника (узлы, порядок карточек).

Guard-а здесь нет намеренно: ``require_admin`` висит на агрегирующем
роутере ``/api/admin``, продублированный тип ``AdminDep`` — только для
опечаток в префиксе.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, UploadFile, status

from app.api.deps import AdminDep, PhonebookAdminDep, PhonebookOrgAdminDep
from app.infrastructure.db.models import PhonebookOrganization
from app.schemas.phonebook import (
    AdminNodeRead,
    EmployeeOrderRequest,
    NodeCreate,
    NodeUpdate,
    OrganizationHeader,
    OrganizationUpdate,
)
from app.services.org_logo import logo_url

router = APIRouter(prefix="/phonebook", tags=["admin"])


def _org_header(row: PhonebookOrganization) -> OrganizationHeader:
    """Шапка из строки БД; нужен админским ответам, чтобы показать результат.

    Логотип отдаётся ссылкой на публичный роут: диск наружу не раскрывается.
    """
    return OrganizationHeader(
        organization=row.name,
        phone=row.phone,
        email=row.email,
        site=row.site,
        address=row.address,
        logo_url=logo_url(row.name) if row.logo_path else None,
    )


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


@router.patch(
    "/organizations/{name:path}",
    response_model=OrganizationHeader,
    summary="Контакты шапки раздела справочника",
)
async def update_org_header(
    name: str,
    payload: OrganizationUpdate,
    principal: AdminDep,
    service: PhonebookOrgAdminDep,
) -> OrganizationHeader:
    """Раздел нельзя «создать» — только описать: его источником являются сотрудники.

    Раздела без живых карточек не существует (404); первая правка шапки
    создаёт строку ``phonebook_organizations``.
    """
    row = await service.update_header(name, payload)
    return _org_header(row)


@router.post(
    "/organizations/{name:path}/logo",
    response_model=OrganizationHeader,
    summary="Загрузить логотип шапки раздела",
)
async def upload_org_logo(
    name: str,
    principal: AdminDep,
    service: PhonebookOrgAdminDep,
    file: Annotated[UploadFile, File(description="PNG, JPEG или WebP, до 1 МиБ")],
) -> OrganizationHeader:
    """Логотип приходит multipart-полем ``file``; прежний файл удаляется."""
    row = await service.upload_logo(name, file)
    return _org_header(row)


@router.delete(
    "/organizations/{name:path}/logo",
    response_model=OrganizationHeader,
    summary="Удалить логотип шапки раздела",
)
async def delete_org_logo(
    name: str,
    principal: AdminDep,
    service: PhonebookOrgAdminDep,
) -> OrganizationHeader:
    """У раздела без логотипа — 404, чтобы повторный клик не выглядел успехом."""
    row = await service.remove_logo(name)
    return _org_header(row)
