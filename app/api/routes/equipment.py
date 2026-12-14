"""«Моё оборудование» заявителя: КЕ, закреплённые за его учётной записью в CMDB.

Email берётся из учётной записи самого заявителя (SSO-вход), а не из параметров
запроса: посмотреть чужое оборудование через этот эндпоинт нельзя в принципе.
Данные приходят из CMDB сервисным токеном (см. ``CmdbClient``); при этом
фильтр интеграционного контракта работает только по формальной ссылке
``CI.employee_id`` — КЕ с текстовым ответственным в этот канал не попадают.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.deps import CmdbClientDep, EmployeeDep, SessionDep
from app.core.exceptions import NotFound
from app.infrastructure.repositories.employees import EmployeeRepository
from app.schemas import EquipmentItem, Page

router = APIRouter(prefix="/api/me", tags=["me"])


@router.get(
    "/equipment",
    response_model=Page[EquipmentItem],
    summary="Оборудование, закреплённое за текущим сотрудником (CMDB)",
)
async def my_equipment(
    employee: EmployeeDep,
    session: SessionDep,
    cmdb: CmdbClientDep,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
) -> Page[EquipmentItem]:
    """Страница КЕ сотрудника; ``404`` — нет email в профиле или сотрудника нет в CMDB."""
    person = await EmployeeRepository(session).get_by_id(employee.id)
    email = (person.email or "").strip() if person is not None else ""
    if not email:
        raise NotFound(
            "В вашем профиле не указан адрес электронной почты — "
            "попросите ИТ-отдел заполнить его в справочнике"
        )

    payload = await cmdb.list_equipment(email, page=page, page_size=page_size)
    items = [EquipmentItem.model_validate(row) for row in payload.get("items", [])]
    return Page[EquipmentItem](
        items=items,
        total=int(payload.get("total", len(items))),
        page=int(payload.get("page", page)),
        size=int(payload.get("page_size", page_size)),
    )