"""Рабочее место ИТ-отдела: пул заявок, взятие в работу, закрытие, ответы.

Доступ — ``require_staff`` (инженер или администратор): заявитель получает 403 и
не видит чужие заявки. Ответы уведомлений ставятся после коммита сервиса.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Query, Request, status
from pydantic import TypeAdapter, ValidationError
from starlette.responses import Response

from app.api.deps import (
    PhonebookDep,
    StaffDep,
    TicketCreationDep,
    TicketMessagingDep,
    TicketQueriesDep,
    TicketWorkflowDep,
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
from app.infrastructure.db.models import Ticket, TicketStatus, User
from app.schemas import (
    DepartmentNode,
    EmployeeShort,
    MessageRead,
    Page,
    PhonebookEntry,
    TicketAssign,
    TicketClose,
    TicketCreate,
    TicketDetail,
    TicketRead,
    UserShort,
)
from app.services import notifications

router = APIRouter(prefix="/api/workspace", tags=["workspace"])

StatusFilter = Annotated[TicketStatus | None, Query(alias="status")]

#: employee_id приходит строкой из формы; TypeAdapter даёт 422 в формате Pydantic.
EmployeeIdField = TypeAdapter(UUID)


@router.get("/tickets", response_model=Page[TicketRead], summary="Общий пул заявок")
async def list_pool(
    principal: StaffDep,
    queries: TicketQueriesDep,
    status: StatusFilter = None,
    mine: bool = False,
    unassigned: bool = False,
    q: Annotated[
        str | None,
        Query(max_length=100, description="Номер, тема или заявитель (ФИО/логин)"),
    ] = None,
    category_id: Annotated[UUID | None, Query(description="Только эта категория")] = None,
    assignee_id: Annotated[
        UUID | None,
        Query(description="Очередь конкретного исполнителя; приоритетнее флага mine"),
    ] = None,
    sort: Annotated[
        Literal["created_desc", "created_asc", "updated_desc"],
        Query(description="Порядок выдачи; по умолчанию — новые сверху"),
    ] = "created_desc",
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[TicketRead]:
    params = PageParams(page=page, size=size)
    # Явный исполнитель важнее флага «мои»: иначе ссылка на чужую очередь
    # молча показывала бы свою.
    queue = assignee_id if assignee_id is not None else (principal.id if mine else None)
    items, total = await queries.list_workspace(
        status,
        params.page,
        params.size,
        assignee_id=queue,
        unassigned_only=unassigned,
        q=q,
        category_id=category_id,
        sort=sort,
    )
    return Page[TicketRead].build(
        [TicketRead.model_validate(item) for item in items], total, params
    )


@router.get(
    "/tickets/{ticket_id}",
    response_model=TicketDetail,
    summary="Карточка заявки",
    responses={304: {"description": "Карточка не изменилась: совпал If-None-Match"}},
)
async def get_ticket(
    ticket_id: UUID,
    request: Request,
    principal: StaffDep,
    queries: TicketQueriesDep,
) -> Response:
    """Карточка с ETag: опрос раз в 5 секунд отдаёт 304, если ничего не менялось."""
    ticket = await queries.get_workspace(ticket_id)
    return conditional_json(request, TicketDetail.model_validate(ticket).model_dump(mode="json"))


@router.post(
    "/tickets",
    response_model=TicketDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Создать заявку от имени сотрудника",
)
async def create_ticket_on_behalf(
    background_tasks: BackgroundTasks,
    principal: StaffDep,
    creation: TicketCreationDep,
    queries: TicketQueriesDep,
    employee_id: FormFields,
    subject: FormFields,
    description: FormFields,
    category_id: CategoryId,
    attachment: OptionalFile = None,
) -> Ticket:
    """Заявка от имени выбранного сотрудника.

    Форма идентична заявителю; ``actor`` переводит принципал инженера в
    колонки аудита, вложение привязывается к пользователю. Ответ — через
    ``get_workspace``: создатель не является заявителем этой заявки.
    """
    try:
        initiator_id = EmployeeIdField.validate_python(employee_id)
        data = TicketCreate.model_validate(
            {"subject": subject, "description": description, "category_id": category_id}
        )
    except ValidationError as exc:
        raise form_error(exc) from exc

    ticket = await creation.create(initiator_id, data, file_or_none(attachment), actor=principal)
    notifications.schedule_ticket_created(background_tasks, ticket.id)
    return await queries.get_workspace(ticket.id)


@router.get(
    "/initiators",
    response_model=list[EmployeeShort],
    summary="Кандидаты в инициаторы заявки",
)
async def list_initiators(
    principal: StaffDep,
    phonebook: PhonebookDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    employee_id: Annotated[
        UUID | None,
        Query(description="Карточка по идентификатору — прямая ссылка из справочника"),
    ] = None,
) -> list[EmployeeShort]:
    """Активные сотрудники для выбора инициатора.

    Служба справочника уже отфильтровала отключённые записи и svc-аккаунты;
    50 строк — потолок выпадающего списка, дальше добирается по мере ввода.

    ``employee_id`` возвращает ровно одну карточку: переход из справочника
    обязан выбрать именно того человека, а не первого тёзку из поиска по ФИО.
    """
    if employee_id is not None:
        employee = await phonebook.initiator(employee_id)
        return [EmployeeShort.model_validate(employee)] if employee else []
    items, _total = await phonebook.search(q, None, 1, 50)
    return [EmployeeShort.model_validate(employee) for employee in items]


@router.get(
    "/assignees",
    response_model=list[UserShort],
    summary="Кому можно передать заявку",
)
async def list_assignees(
    principal: StaffDep,
    workflow: TicketWorkflowDep,
) -> list[User]:
    """Активные инженеры и администраторы — кандидаты в исполнители."""
    return await workflow.list_assignees()


@router.post(
    "/tickets/{ticket_id}/assign",
    response_model=TicketDetail,
    summary="Передать другому исполнителю",
)
async def assign_ticket(
    ticket_id: UUID,
    data: TicketAssign,
    principal: StaffDep,
    workflow: TicketWorkflowDep,
    background_tasks: BackgroundTasks,
) -> Ticket:
    ticket = await workflow.assign(principal, ticket_id, data.assignee_id)
    notifications.schedule_assignment(background_tasks, ticket.id, ticket.assignee.id)
    return ticket


@router.post("/tickets/{ticket_id}/take", response_model=TicketDetail, summary="Взять в работу")
async def take_ticket(
    ticket_id: UUID,
    principal: StaffDep,
    workflow: TicketWorkflowDep,
    background_tasks: BackgroundTasks,
) -> Ticket:
    ticket = await workflow.take(principal, ticket_id)
    notifications.schedule_status_changed(
        background_tasks, ticket.id, TicketStatus.NEW, TicketStatus.IN_PROGRESS
    )
    return ticket


@router.post(
    "/tickets/{ticket_id}/waiting",
    response_model=TicketDetail,
    summary="Отложить: заявка ждёт заявителя",
    include_in_schema=False,
)
async def wait_for_applicant(
    ticket_id: UUID,
    principal: StaffDep,
    workflow: TicketWorkflowDep,
    background_tasks: BackgroundTasks,
) -> Ticket:
    """Исполнитель ответил и ждёт реакции заявителя.

    Заявка остаётся за исполнителем; ответ заявителя вернёт её в работу.
    Закрыть можно и из этого состояния — если ответа так и нет.
    """
    ticket = await workflow.wait_for_applicant(principal, ticket_id)
    notifications.schedule_status_changed(
        background_tasks, ticket.id, TicketStatus.IN_PROGRESS, TicketStatus.WAITING
    )
    return ticket


@router.post("/tickets/{ticket_id}/close", response_model=TicketDetail, summary="Закрыть заявку")
async def close_ticket(
    ticket_id: UUID,
    principal: StaffDep,
    workflow: TicketWorkflowDep,
    queries: TicketQueriesDep,
    background_tasks: BackgroundTasks,
    payload: TicketClose | None = None,
) -> Ticket:
    # Прежний статус читаем до мутации: закрыть можно и из waiting, и письмо
    # заявителю должно назвать реальный переход, а не всегда «из работы».
    previous = await queries.get_status(ticket_id)
    ticket = await workflow.close(
        principal, ticket_id, payload.worked_hours if payload else None
    )
    notifications.schedule_status_changed(
        background_tasks,
        ticket.id,
        previous if previous is not None else TicketStatus.IN_PROGRESS,
        TicketStatus.CLOSED,
    )
    return ticket


@router.post(
    "/tickets/{ticket_id}/messages",
    response_model=MessageRead,
    status_code=201,
    summary="Ответ исполнителя",
    description=(
        "Тело — JSON `{\"body\": \"...\"}` либо multipart-форма с полями `body` и "
        "необязательным `attachment`: инструкцию со скриншотом можно отправить "
        "тем же сообщением. Заголовок `Idempotency-Key` (UUID на попытку отправки) "
        "защищает от дублей при ретраях: повтор с тем же ключом отдаёт уже "
        "созданное сообщение."
    ),
)
async def answer(
    ticket_id: UUID,
    request: Request,
    principal: StaffDep,
    messaging: TicketMessagingDep,
    background_tasks: BackgroundTasks,
) -> MessageRead:
    data, attachment = await message_payload(request)
    key = getattr(request.state, "idempotency_key", None)
    message = await messaging.find_duplicate(principal, ticket_id, key)
    if message is None:
        message = await messaging.add_user_message(
            principal, ticket_id, data, attachment, idempotency_key=key
        )
        notifications.schedule_message(background_tasks, ticket_id, message.id)
    return MessageRead.model_validate(message)


@router.get(
    "/phonebook/departments",
    response_model=list[str],
    summary="Отделы для фильтра телефонного справочника",
)
async def phonebook_departments(
    principal: StaffDep,
    phonebook: PhonebookDep,
) -> list[str]:
    return await phonebook.departments()


@router.get(
    "/phonebook/tree",
    response_model=list[DepartmentNode],
    summary="Дерево отделов телефонного справочника",
)
async def phonebook_tree(
    principal: StaffDep,
    phonebook: PhonebookDep,
) -> list[DepartmentNode]:
    """Иерархия отделов из путей AD с числом сотрудников в поддереве."""
    return await phonebook.tree()


@router.get(
    "/phonebook",
    response_model=Page[PhonebookEntry],
    summary="Телефонный справочник",
)
async def phonebook(
    principal: StaffDep,
    phonebook: PhonebookDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    department: Annotated[str | None, Query(max_length=255)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 24,
) -> Page[PhonebookEntry]:
    """Активные сотрудники с контактами.

    Поиск и отдел фильтруются на сервере: справочник может быть на тысячи
    записей, и отдавать его целиком в браузер незачем.
    """
    params = PageParams(page=page, size=size)
    items, total = await phonebook.search(q, department, params.page, params.size)
    return Page[PhonebookEntry].build(
        [PhonebookEntry.model_validate(employee) for employee in items],
        total,
        params,
    )
