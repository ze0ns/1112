"""Persistence adapter for ticket chat messages."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.infrastructure.db.models import TicketMessage

#: Both author kinds and the files are loaded up front: rendering a chat means
#: touching ``author_employee``/``author_user``/``attachments`` for every row.
MESSAGE_LOADERS = (
    selectinload(TicketMessage.author_employee),
    selectinload(TicketMessage.author_user),
    selectinload(TicketMessage.attachments),
)


class MessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, message_id: UUID) -> TicketMessage | None:
        return await self._session.get(TicketMessage, message_id)

    async def get_loaded(
        self, message_id: UUID, *, refresh: bool = False
    ) -> TicketMessage | None:
        """Сообщение вместе с авторами и вложениями.

        После ``flush()`` объект лежит в identity map без связей, а обращение к
        ``author_employee`` в async-контексте дало бы ``MissingGreenlet`` — то
        есть 500 вместо ответа. Поэтому сериализуем только так.

        ``refresh=True`` (``populate_existing``) нужен сразу после записи:
        коллекция вложений у только что созданного сообщения уже считается
        загруженной и пустой, а обычный ``selectinload`` её не перезаписывает —
        ответ ушёл бы без только что приложенного файла.
        """
        query = (
            select(TicketMessage)
            .where(TicketMessage.id == message_id)
            .options(*MESSAGE_LOADERS)
        )
        if refresh:
            query = query.execution_options(populate_existing=True)
        return await self._session.scalar(query)

    async def list_by_ticket(self, ticket_id: UUID) -> list[TicketMessage]:
        """Chat history in insertion order, with authors and files preloaded.

        Ordering uses ``seq``, not ``created_at``: rows written by the same
        request share one transaction timestamp, so ``created_at`` alone cannot
        tell which message came first.


        ``ticket`` is not loaded: the caller already holds the ticket, and the
        reverse relationship is ``lazy="raise"`` by design.
        """
        rows = await self._session.scalars(
            select(TicketMessage)
            .where(TicketMessage.ticket_id == ticket_id)
            .options(*MESSAGE_LOADERS)
            .order_by(TicketMessage.seq)
        )
        return list(rows.all())

    async def add(self, message: TicketMessage) -> TicketMessage:
        self._session.add(message)
        await self._session.flush()
        return message

    async def save(self, message: TicketMessage) -> TicketMessage:
        await self._session.flush()
        return message
