"""Persistence adapter for tickets.

Loading policy (see step 6): scalar relations are always eager, the
``messages``/``attachments``/``logs`` collections are ``lazy="raise"`` in the
model, so **every read has to name its loaders explicitly**. ``get`` and the
list queries load only the scalars — a pool page must not drag the whole chat
history — while ``get_detail`` loads everything the ticket card renders.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.pagination import PageParams
from app.infrastructure.db.models import Employee, Ticket, TicketMessage, TicketStatus
from app.infrastructure.repositories.search import (
    ILIKE_ESCAPE,
    layout_shift,
    like_pattern,
)

SCALAR_LOADERS: tuple[Any, ...] = (
    selectinload(Ticket.category),
    selectinload(Ticket.employee),
    selectinload(Ticket.assignee),
)

DETAIL_LOADERS: tuple[Any, ...] = (
    *SCALAR_LOADERS,
    selectinload(Ticket.messages).selectinload(TicketMessage.author_employee),
    selectinload(Ticket.messages).selectinload(TicketMessage.author_user),
    selectinload(Ticket.messages).selectinload(TicketMessage.attachments),
    selectinload(Ticket.attachments),
    selectinload(Ticket.logs),
)

#: Поля поиска по пулу. Описание намеренно не ищем: на длинных текстах это
#: seq scan по всей таблице, а инженер ищет номер, тему или человека.
POOL_SEARCH_FIELDS = (
    Ticket.subject,
    Employee.last_name,
    Employee.first_name,
    Employee.username,
)

#: Сортировки пула. Ключи — контракт API, порядок по id разрешает ничьи
#: (одинаковый created_at у заявок одной транзакции).
POOL_ORDERS: dict[str, tuple[Any, ...]] = {
    "created_desc": (Ticket.created_at.desc(), Ticket.id.desc()),
    "created_asc": (Ticket.created_at.asc(), Ticket.id.asc()),
    "updated_desc": (Ticket.updated_at.desc(), Ticket.id.desc()),
}


def pool_search_conditions(query: str) -> list[Any]:
    """Условия поиска: номер, тема, ФИО и логин заявителя.

    Как и в справочнике, учитывается второй расклад клавиатуры: «gtnhjd»
    находит «Петров». Числовой запрос дополнительно сравнивается с номером
    заявки — «№12» и «12» должны открывать одну и ту же заявку.
    """
    text = query.strip()
    patterns = [like_pattern(text)]
    shifted = layout_shift(text)
    if shifted is not None:
        patterns.append(like_pattern(shifted))

    matches: list[Any] = [
        field.ilike(pattern, escape=ILIKE_ESCAPE)
        for pattern in patterns
        for field in POOL_SEARCH_FIELDS
    ]
    number = text.lstrip("№#").strip()
    if number.isdigit():
        matches.append(Ticket.number == int(number))
    return [or_(*matches)]


class TicketRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, ticket_id: UUID) -> Ticket | None:
        """Scalar relations only: safe for permission checks, no chat history."""
        return await self._session.scalar(
            select(Ticket).where(Ticket.id == ticket_id).options(*SCALAR_LOADERS)
        )

    async def get_detail(self, ticket_id: UUID) -> Ticket | None:
        """Карточка целиком, всегда из базы.

        ``populate_existing`` обязателен: если тикет уже лежит в identity map
        с загруженными коллекциями (например, карточку читали до записи нового
        сообщения), обычный ``selectinload`` их не перезаписывает — ответ ушёл
        бы без только что добавленного сообщения, а ETag совпал бы с прежним и
        клиент получил бы 304 вместо обновления.
        """
        return await self._session.scalar(
            select(Ticket)
            .where(Ticket.id == ticket_id)
            .options(*DETAIL_LOADERS)
            .execution_options(populate_existing=True)
        )

    async def get_status(self, ticket_id: UUID) -> TicketStatus | None:
        """Только статус, без связей и истории.

        Нужно маршруту закрытия: письмо заявителю обязано назвать прежний
        статус честно (``in_progress`` или ``waiting``), а перечитывать ради
        этого всю карточку незачем.
        """
        return await self._session.scalar(select(Ticket.status).where(Ticket.id == ticket_id))

    async def get_for_update(self, ticket_id: UUID) -> Ticket | None:
        """Lock the row for the ``take``/``close`` transaction.

        ``FOR UPDATE`` is issued against ``tickets`` only; the eager loaders run
        as separate statements, which is exactly why the scalar relations must
        not be joined here.
        """
        return await self._session.scalar(
            select(Ticket).where(Ticket.id == ticket_id).options(*SCALAR_LOADERS).with_for_update()
        )

    async def list_for_employee(
        self,
        employee_id: UUID,
        status: TicketStatus | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[Ticket], int]:
        """Requester history: only their own tickets."""
        conditions: list[Any] = [Ticket.employee_id == employee_id]
        if status is not None:
            conditions.append(Ticket.status == status)
        return await self._page(conditions, page, size)

    async def list_for_workspace(
        self,
        status: TicketStatus | None = None,
        page: int = 1,
        size: int = 20,
        *,
        assignee_id: UUID | None = None,
        unassigned_only: bool = False,
        q: str | None = None,
        category_id: UUID | None = None,
        sort: str = "created_desc",
    ) -> tuple[list[Ticket], int]:
        """Engineer pool across the whole company.

        ``assignee_id`` narrows the result to one engineer's queue,
        ``unassigned_only`` shows the fresh intake. Both are applied on top of
        the status filter; neither is combined implicitly.

        ``q`` ищет по номеру, теме и заявителю (см. ``pool_search_conditions``),
        ``category_id`` сужает пул категорией, ``sort`` выбирает порядок. Поиск
        по заявителю требует join — он добавляется только когда есть запрос,
        чтобы обычный пул не менял план выполнения.
        """
        conditions: list[Any] = []
        if status is not None:
            conditions.append(Ticket.status == status)
        if assignee_id is not None:
            conditions.append(Ticket.assignee_id == assignee_id)
        if unassigned_only:
            conditions.append(Ticket.assignee_id.is_(None))
        if category_id is not None:
            conditions.append(Ticket.category_id == category_id)

        search = bool(q and q.strip())
        if search:
            conditions.extend(pool_search_conditions(q or ""))

        return await self._page(
            conditions,
            page,
            size,
            join_employee=search,
            order=POOL_ORDERS.get(sort, POOL_ORDERS["created_desc"]),
        )

    async def _page(
        self,
        conditions: list[Any],
        page: int,
        size: int,
        *,
        join_employee: bool = False,
        order: tuple[Any, ...] | None = None,
    ) -> tuple[list[Ticket], int]:
        params = PageParams(page=page, size=size)
        filtered = select(Ticket).where(*conditions)
        if join_employee:
            filtered = filtered.join(Employee, Ticket.employee_id == Employee.id)
        order_by = order or POOL_ORDERS["created_desc"]

        total = await self._session.scalar(
            select(func.count()).select_from(filtered.order_by(None).subquery())
        )
        rows = await self._session.scalars(
            filtered.options(*SCALAR_LOADERS)
            .order_by(*order_by)
            .offset(params.offset)
            .limit(params.limit)
        )
        return list(rows.all()), int(total or 0)

    async def add(self, ticket: Ticket) -> Ticket:
        self._session.add(ticket)
        await self._session.flush()
        return ticket

    async def save(self, ticket: Ticket) -> Ticket:
        await self._session.flush()
        return ticket
