"""Публичный телефонный справочник: доступен всем без авторизации.

Справочник не содержит персональных данных сверх рабочих контактов, поэтому
эндпоинты намеренно не требуют JWT: страница открывается с любого рабочего
места, в том числе без входа в хелпдеск.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Query
from fastapi.responses import FileResponse

from app.api.deps import PhonebookDep, PhonebookFeedbackDep, StorageDep
from app.core.exceptions import NotFound
from app.core.pagination import PageParams
from app.schemas import Page
from app.schemas.phonebook import (
    FeedbackAccepted,
    FeedbackCreate,
    PublicEntry,
    PublicNode,
    PublicOrgPage,
    PublicSection,
)
from app.services import notifications
from app.services.org_logo import LOGO_MIME_BY_EXTENSION

router = APIRouter(prefix="/api/phonebook", tags=["phonebook"])


@router.get(
    "/sections",
    response_model=list[PublicSection],
    summary="Разделы справочника: организации с числом сотрудников",
)
async def phonebook_sections(phonebook: PhonebookDep) -> list[PublicSection]:
    """Вкладки публичной страницы: значения поля «организация».

    Порядок — А-Я; раздел «Без организации» (``organization: null``)
    всегда последний. Служебные учётки в счётчики не попадают.
    """
    return await phonebook.sections()


@router.get(
    "/page",
    response_model=PublicOrgPage,
    summary="Экран раздела: шапка и карточки по отделам",
)
async def phonebook_org_page(
    phonebook: PhonebookDep,
    organization: Annotated[
        str,
        Query(
            max_length=255,
            description="Значение «организации»; пустая строка — «Без организации»",
        ),
    ],
) -> PublicOrgPage:
    """Сотрудники раздела одним ответом: группы по «отделу» без пагинации.

    Порядок внутри экрана: отделы А-Я («Без отдела» последним), карточки —
    сначала «порядок 1–100» (виден только админам), затем по алфавиту.
    Пустой ``organization`` — раздел «Без организации».
    """
    return await phonebook.org_page(organization or None)


@router.get(
    "/organizations/{name:path}/logo",
    summary="Логотип шапки раздела",
    response_class=FileResponse,
)
async def organization_logo(
    name: str, phonebook: PhonebookDep, storage: StorageDep
) -> FileResponse:
    """Файл из хранилища; путь наружу не раскрывается, отдаётся только содержимое.

    Кэш на сутки: логотип меняется редко, а страница публичная и тяжёлая
    от иконок, поэтому браузер имеет право не ходить второй раз.
    """
    row = await phonebook.organization_row(name)
    if row is None or not row.logo_path:
        raise NotFound("У раздела нет логотипа")
    path = storage.resolve(row.logo_path)
    media_type = LOGO_MIME_BY_EXTENSION.get(Path(row.logo_path).suffix, "image/png")
    return FileResponse(
        path=path,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get(
    "/tree",
    response_model=list[PublicNode],
    summary="Дерево справочника с числом сотрудников",
)
async def phonebook_tree(phonebook: PhonebookDep) -> list[PublicNode]:
    """Структура филиалов и отделов, редактируемая администратором.

    Счётчик узла включает всё его поддерево; узел «Без отдела» приходит
    последним с ``id: null``.
    """
    return await phonebook.public_tree()


@router.get(
    "/entries",
    response_model=Page[PublicEntry],
    summary="Карточки сотрудников справочника",
)
async def phonebook_entries(
    phonebook: PhonebookDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    node_id: Annotated[UUID | None, Query(description="Узел дерева вместе с поддеревом")] = None,
    unassigned: Annotated[bool, Query(description="Только сотрудники без отдела")] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Page[PublicEntry]:
    """Активные сотрудники с контактами.

    Без фильтров — весь справочник; с ``node_id`` — узел и всё его
    поддерево; с ``unassigned`` — карточки «Без отдела».
    """
    params = PageParams(page=page, size=size)
    items, total = await phonebook.public_entries(
        q, node_id, unassigned, params.page, params.size
    )
    return Page[PublicEntry].build(
        [PublicEntry.model_validate(employee) for employee in items],
        total,
        params,
    )


@router.post(
    "/feedback",
    response_model=FeedbackAccepted,
    status_code=201,
    summary="Обратная связь по справочнику",
)
async def submit_feedback(
    payload: FeedbackCreate,
    background_tasks: BackgroundTasks,
    service: PhonebookFeedbackDep,
) -> FeedbackAccepted:
    """Заявка уходит в общий конвейер Helpdesk от имени ``svc-feedback``.

    Форма открыта всем, поэтому частота ограничена на сервере (429 с
    ``Retry-After``), а не доверием браузеру.
    """
    ticket = await service.submit(payload)
    notifications.schedule_ticket_created(background_tasks, ticket.id)
    return FeedbackAccepted(ticket_id=ticket.id, number=ticket.number)
