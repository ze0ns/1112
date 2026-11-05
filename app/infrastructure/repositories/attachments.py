"""Persistence adapter for ticket attachments.

Only metadata lives here: the bytes are on disk (step 14) and ``stored_path``
is the pointer into it.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import TicketAttachment


class AttachmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, attachment_id: UUID) -> TicketAttachment | None:
        """Bare row: the download route checks access via ``ticket_id`` itself."""
        return await self._session.get(TicketAttachment, attachment_id)

    async def get_by_stored_path(self, stored_path: str) -> TicketAttachment | None:
        return await self._session.scalar(
            select(TicketAttachment).where(TicketAttachment.stored_path == stored_path)
        )

    async def list_by_ticket(self, ticket_id: UUID) -> list[TicketAttachment]:
        rows = await self._session.scalars(
            select(TicketAttachment)
            .where(TicketAttachment.ticket_id == ticket_id)
            .order_by(TicketAttachment.created_at, TicketAttachment.id)
        )
        return list(rows.all())

    async def add(self, attachment: TicketAttachment) -> TicketAttachment:
        self._session.add(attachment)
        await self._session.flush()
        return attachment

    async def save(self, attachment: TicketAttachment) -> TicketAttachment:
        await self._session.flush()
        return attachment
