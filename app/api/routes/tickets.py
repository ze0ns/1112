"""Заявки заявителя: создание, свой список, карточка, переписка, вложения.

Правила слоя: маршрут не содержит бизнес-логики — только разбор формы, вызов
сервиса и сериализацию. Уведомления ставятся **после** возврата сервиса, то
есть после коммита. Порядок объявления важен: ``/my`` обязан стоять раньше
``/{ticket_id}``, иначе «my» распознаётся как id и получит 422.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Query, Request, status
from pydantic import ValidationError
from starlette.responses import FileResponse, Response

from app.api.deps import (
    EmployeeDep,
    PrincipalDep,
    StorageDep,
    TicketCreationDep,
    TicketMessagingDep,
    TicketQueriesDep,
)
from app.api.etag import conditional_json
from app.api.form_helpers import (
    CategoryId,
    FormFields,
    OptionalFile,
    file_or_none,
    form_error,
    message_payload,
)
from app.core.pagination import PageParams
from app.infrastructure.db.models import Ticket, TicketStatus
from app.schemas import (
    MessageRead,
    Page,
    TicketCreate,
    TicketDetail,
    TicketRead,
)
from app.services import notifications

router = APIRouter(prefix="/api/tickets", tags=["tickets"])


@router.post(
    "",
    response_model=TicketDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Создать заявку с необязательным вложением",
)
async def create_ticket(
    background_tasks: BackgroundTasks,
    principal: EmployeeDep,
    creation: TicketCreationDep,
    queries: TicketQueriesDep,
    subject: FormFields,
    description: FormFields,
    category_id: CategoryId,
    attachment: OptionalFile = None,
) -> Ticket:
    try:
        data = TicketCreate.model_validate(
            {"subject": subject, "description": description, "category_id": category_id}
        )
    except ValidationError as exc:
        raise form_error(exc) from exc

    ticket = await creation.create(principal.id, data, file_or_none(attachment))
    notifications.schedule_ticket_created(background_tasks, ticket.id)
    return await queries.get_my(ticket.id, principal.id)


@router.get("/my", response_model=Page[TicketRead], summary="Мои заявки")
async def list_my_tickets(
    principal: EmployeeDep,
    queries: TicketQueriesDep,
    status_filter: Annotated[TicketStatus | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[TicketRead]:
    params = PageParams(page=page, size=size)
    items, total = await queries.list_my(principal.id, status_filter, params.page, params.size)
    return Page[TicketRead].build(
        [TicketRead.model_validate(item) for item in items], total, params
    )


@router.get(
    "/{ticket_id}",
    response_model=TicketDetail,
    summary="Карточка своей заявки",
    responses={304: {"description": "Карточка не изменилась: совпал If-None-Match"}},
)
async def get_ticket(
    ticket_id: UUID,
    request: Request,
    principal: EmployeeDep,
    queries: TicketQueriesDep,
) -> Response:
    """Карточка с ETag: опрос раз в 5 секунд отдаёт 304, если ничего не менялось."""
    ticket = await queries.get_my(ticket_id, principal.id)
    return conditional_json(request, TicketDetail.model_validate(ticket).model_dump(mode="json"))


@router.post(
    "/{ticket_id}/messages",
    response_model=MessageRead,
    status_code=status.HTTP_201_CREATED,
    summary="Сообщение заявителя (реанимирует закрытую заявку)",
    description=(
        "Тело — JSON `{\"body\": \"...\"}` либо multipart-форма с полями `body` и "
        "необязательным `attachment` (один файл, лимит и типы как при создании заявки). "
        "Заголовок `Idempotency-Key` (UUID на попытку отправки) защищает от дублей "
        "при ретраях: повтор с тем же ключом отдаёт уже созданное сообщение."
    ),
)
async def add_ticket_message(
    ticket_id: UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    principal: EmployeeDep,
    messaging: TicketMessagingDep,
) -> MessageRead:
    data, attachment = await message_payload(request)
    key = getattr(request.state, "idempotency_key", None)
    message = await messaging.find_duplicate(principal, ticket_id, key)
    if message is None:
        message = await messaging.add_employee_message(
            principal, ticket_id, data, attachment, idempotency_key=key
        )
        notifications.schedule_message(background_tasks, ticket_id, message.id)
    return MessageRead.model_validate(message)


@router.get(
    "/{ticket_id}/attachments/{attachment_id}",
    summary="Скачать вложение",
    response_class=FileResponse,
)
async def download_attachment(
    ticket_id: UUID,
    attachment_id: UUID,
    principal: PrincipalDep,
    queries: TicketQueriesDep,
    storage: StorageDep,
) -> FileResponse:
    """Отдаёт файл с оригинальным именем, но по сгенерированному пути.

    Заголовок ``Content-Disposition`` конструирует starlette: он экранирует
    кавычки, поэтому «имя с кавычкой» не подменит параметры заголовка.
    """
    attachment = await queries.get_attachment(principal, ticket_id, attachment_id)
    path = storage.resolve(attachment.stored_path)
    return FileResponse(path=path, media_type=attachment.content_type, filename=attachment.filename)
