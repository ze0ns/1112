"""Переписка в тикете: сообщение и необязательное вложение к нему.

Сообщение — единственная причина, по которой закрытый тикет возвращается в
работу, и делает это только заявитель. Инженер обязан сначала взять тикет,
иначе он пишет в «мёртвую» заявку, а статус при этом не меняется самовольно.

Строка тикета блокируется ``FOR UPDATE``: иначе параллельные «закрыть» и
«ответить» породили бы ``in_progress`` тикет с выставленным ``closed_at``.

Вложение к сообщению живёт по тем же правилам, что и вложение заявки: файл
пишется до записи в БД, а при любом сбое транзакции удаляется вместе с
каталогом — иначе на диске копятся сироты (см. ``TicketCreationService``).
"""

from __future__ import annotations

import contextlib
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, Forbidden, NotFound
from app.core.logging import get_logger
from app.core.security import Principal
from app.infrastructure.db.models import (
    Ticket,
    TicketAction,
    TicketAttachment,
    TicketMessage,
    TicketStatus,
)
from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.storage.local import LocalFileStorage, StoredFile, UploadSource
from app.schemas import MessageCreate
from app.services.tickets.creation import ATTACHMENT_SUBDIR
from app.services.tickets.logs import actor_columns, add_log

logger = get_logger(__name__)


class TicketMessageService:
    def __init__(
        self,
        session: AsyncSession,
        tickets: TicketRepository,
        messages: MessageRepository,
        logs: LogRepository,
        attachments: AttachmentRepository,
        storage: LocalFileStorage,
    ) -> None:
        self._session = session
        self._tickets = tickets
        self._messages = messages
        self._logs = logs
        self._attachments = attachments
        self._storage = storage

    async def add_employee_message(
        self,
        actor: Principal,
        ticket_id: UUID,
        data: MessageCreate,
        attachment: UploadSource | None = None,
    ) -> TicketMessage:
        """Ответ заявителя. Закрытый тикет при этом реанимируется."""
        ticket = await self._locked(ticket_id)
        if ticket.employee_id != actor.id:
            raise NotFound("Тикет не найден")

        reopened = ticket.status is TicketStatus.CLOSED
        if reopened:
            ticket.status = TicketStatus.IN_PROGRESS
            ticket.closed_at = None

        return await self._post(
            ticket,
            data,
            actor=actor,
            attachment=attachment,
            reopened=reopened,
            text=f"Сообщение заявителя: {actor.name}",
            details={"reopened": reopened},
        )

    async def add_user_message(
        self,
        actor: Principal,
        ticket_id: UUID,
        data: MessageCreate,
        attachment: UploadSource | None = None,
    ) -> TicketMessage:
        """Ответ инженера или администратора. Статус не трогает."""
        ticket = await self._locked(ticket_id)
        self._guard_staff_can_write(actor, ticket)

        return await self._post(
            ticket,
            data,
            actor=actor,
            attachment=attachment,
            reopened=False,
            text=f"Ответ исполнителя: {actor.name}",
            details=None,
        )

    # -- служебное -------------------------------------------------------
    async def _post(
        self,
        ticket: Ticket,
        data: MessageCreate,
        *,
        actor: Principal,
        attachment: UploadSource | None,
        reopened: bool,
        text: str,
        details: dict[str, Any] | None,
    ) -> TicketMessage:
        """Сообщение, вложение и аудит одной транзакцией.

        ``message_id`` генерируется заранее: он имя каталога под файлом, как и
        ``ticket_id`` при создании заявки.
        """
        author_employee_id, author_user_id = actor_columns(actor)
        message_id = uuid4()
        subdir = f"{ATTACHMENT_SUBDIR}/{ticket.id}/messages/{message_id}"
        stored: StoredFile | None = None

        try:
            if attachment is not None:
                # Отказ по размеру или MIME тоже обязан убрать каталог.
                stored = await self._storage.save(attachment, subdir)

            created = await self._messages.add(
                TicketMessage(
                    id=message_id,
                    ticket_id=ticket.id,
                    author_employee_id=author_employee_id,
                    author_user_id=author_user_id,
                    body=data.body,
                )
            )
            if stored is not None:
                await self._attachments.add(
                    TicketAttachment(
                        ticket_id=ticket.id,
                        message_id=message_id,
                        uploaded_by_employee_id=author_employee_id,
                        uploaded_by_user_id=author_user_id,
                        filename=stored.original_name,
                        stored_path=stored.relative_path,
                        content_type=stored.content_type,
                        size_bytes=stored.size,
                    )
                )

            if reopened:
                # Порядок зафиксирован планом: сначала REOPENED, затем MESSAGE_ADDED.
                await add_log(
                    self._logs,
                    ticket.id,
                    TicketAction.REOPENED,
                    actor=actor,
                    text="Тикет возвращён в работу сообщением заявителя",
                    details={
                        "from": TicketStatus.CLOSED.value,
                        "to": TicketStatus.IN_PROGRESS.value,
                    },
                )
            await add_log(
                self._logs,
                ticket.id,
                TicketAction.MESSAGE_ADDED,
                actor=actor,
                text=text,
                details=details,
            )
            if stored is not None:
                await add_log(
                    self._logs,
                    ticket.id,
                    TicketAction.ATTACHMENT_ADDED,
                    actor=actor,
                    text=f"Добавлен файл {stored.original_name}",
                    details={
                        "size": stored.size,
                        "content_type": stored.content_type,
                        "message_id": str(message_id),
                    },
                )

            await self._session.commit()
        except BaseException:
            await self._abort(stored, subdir)
            raise

        # Связи (автор, вложения) обязаны быть загружены: сериализация в
        # async-контексте не умеет поднимать их лениво. refresh — чтобы только что
        # добавленное вложение не потерялось в уже инициализированной коллекции.
        posted = await self._messages.get_loaded(created.id, refresh=True)
        assert posted is not None  # pragma: no cover - только что создан
        logger.info(
            "ticket %s message %s by %s (attachment=%s, reopened=%s)",
            ticket.id,
            posted.id,
            actor.name,
            stored is not None,
            reopened,
        )
        return posted

    async def _abort(self, stored: StoredFile | None, subdir: str) -> None:
        """Откатить транзакцию и стереть файл, который успел появиться на диске."""
        with contextlib.suppress(Exception):
            await self._session.rollback()
        if stored is not None:
            with contextlib.suppress(Exception):
                await self._storage.delete(stored.relative_path)
        with contextlib.suppress(Exception):
            self._storage.remove_empty_dir(subdir)

    async def _locked(self, ticket_id: UUID) -> Ticket:
        ticket = await self._tickets.get_for_update(ticket_id)
        if ticket is None:
            raise NotFound("Тикет не найден")
        return ticket

    @staticmethod
    def _guard_staff_can_write(actor: Principal, ticket: Ticket) -> None:
        """Инженер — только по взятому им тикету, администратор — по любому."""
        if actor.kind != "user":
            raise Forbidden("Действие доступно только сотрудникам ИТ-отдела")

        if actor.is_admin:
            return

        if ticket.assignee_id != actor.id:
            raise Forbidden("Ответ возможен только по взятому в работу тикету")

        if ticket.status is TicketStatus.NEW:
            raise Conflict("Сначала возьмите тикет в работу")
        if ticket.status is TicketStatus.CLOSED:
            raise Conflict("Тикет закрыт: возобновить переписку может только заявитель")
