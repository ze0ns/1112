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

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.pagination import PageParams
from app.infrastructure.db.models import Ticket, TicketMessage, TicketStatus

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


class TicketRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, ticket_id: UUID) -> Ticket | None:
        """Scalar relations only: safe for permission checks, no chat history."""
        return await self._session.scalar(
            select(Ticket).where(Ticket.id == ticket_id).options(*SCALAR_LOADERS)
        )

    async def get_detail(self, ticket_id: UUID) -> Ticket | None:
        return await self._session.scalar(
            select(Ticket).where(Ticket.id == ticket_id).options(*DETAIL_LOADERS)
        )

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
    ) -> tuple[list[Ticket], int]:
        """Engineer pool across the whole company.

        ``assignee_id`` narrows the result to one engineer's queue,
        ``unassigned_only`` shows the fresh intake. Both are applied on top of
        the status filter; neither is combined implicitly.
        """
        conditions: list[Any] = []
        if status is not None:
            conditions.append(Ticket.status == status)
        if assignee_id is not None:
            conditions.append(Ticket.assignee_id == assignee_id)
        if unassigned_only:
            conditions.append(Ticket.assignee_id.is_(None))
        return await self._page(conditions, page, size)

    async def _page(self, conditions: list[Any], page: int, size: int) -> tuple[list[Ticket], int]:
        params = PageParams(page=page, size=size)
        filtered = select(Ticket).where(*conditions)

        total = await self._session.scalar(
            select(func.count()).select_from(filtered.order_by(None).subquery())
        )
        rows = await self._session.scalars(
            filtered.options(*SCALAR_LOADERS)
            .order_by(Ticket.created_at.desc(), Ticket.id.desc())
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
