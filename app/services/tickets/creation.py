"""Создание тикета вместе с вложением и аудитом.

Порядок действий важен: файл попадает на диск до записи в БД (нужен id тикета
для каталога), поэтому при любом сбое транзакции файл обязан быть удалён —
иначе на диске копятся сироты, о которых никто не знает.
"""

from __future__ import annotations

import contextlib
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, Forbidden, NotFound
from app.core.logging import get_logger
from app.core.security import Principal
from app.infrastructure.db.models import Ticket, TicketAttachment, TicketStatus
from app.infrastructure.db.models.enums import TicketAction
from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.categories import CategoryRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.storage.local import LocalFileStorage, StoredFile, UploadSource
from app.schemas import TicketCreate
from app.services.tickets.logs import actor_columns

logger = get_logger(__name__)

#: Каталог внутри хранилища. UUID тикета в имени пути исключает коллизии.
ATTACHMENT_SUBDIR = "tickets"


class TicketCreationService:
    def __init__(
        self,
        session: AsyncSession,
        tickets: TicketRepository,
        attachments: AttachmentRepository,
        logs: LogRepository,
        employees: EmployeeRepository,
        categories: CategoryRepository,
        storage: LocalFileStorage,
    ) -> None:
        self._session = session
        self._tickets = tickets
        self._attachments = attachments
        self._logs = logs
        self._employees = employees
        self._categories = categories
        self._storage = storage

    async def create(
        self,
        employee_id: UUID,
        data: TicketCreate,
        attachment: UploadSource | None = None,
        *,
        actor: Principal | None = None,
    ) -> Ticket:
        """Создать тикет, вложение и записи аудита одной транзакцией.

        ``actor=None`` — заявитель создаёт от себя (legacy): аудит ведётся
        от имени сотрудника-инициатора. Staff-принципал — заявка создана
        ИТ-отделом «от имени» инициатора; аудит и вложение привязаны к
        пользователю, а не к сотруднику.
        """
        employee = await self._employees.get_by_id(employee_id)
        if employee is None:
            raise NotFound("Сотрудник не найден")
        if not employee.is_active:
            raise Forbidden("Учётная запись сотрудника отключена")

        category = await self._categories.get(data.category_id)
        if category is None:
            raise NotFound("Категория не найдена")
        if not category.is_active:
            raise Conflict(f"Категория «{category.name}» отключена")

        # Аудит: кто фактически создаёт заявку. Legacy — сотрудник-инициатор,
        # staff — пользователь из Principal (колонки actor_* не смешиваются).
        if actor is None:
            audit_employee_id, audit_user_id = employee.id, None
            created_text = f"Тикет создан в категории «{category.name}»"
        else:
            audit_employee_id, audit_user_id = actor_columns(actor)
            created_text = f"Заявка создана ИТ-отделом от имени {employee.username}"

        # id генерируется до записи: он имя каталога под вложением.
        ticket_id = uuid4()
        subdir = f"{ATTACHMENT_SUBDIR}/{ticket_id}"
        stored: StoredFile | None = None

        try:
            if attachment is not None:
                # Отказ по размеру или MIME тоже обязан убрать каталог.
                stored = await self._storage.save(attachment, subdir)

            ticket = await self._tickets.add(
                Ticket(
                    id=ticket_id,
                    subject=data.subject,
                    description=data.description,
                    status=TicketStatus.NEW,
                    category_id=category.id,
                    employee_id=employee.id,
                    assignee_id=None,
                )
            )

            if stored is not None:
                await self._attachments.add(
                    TicketAttachment(
                        ticket_id=ticket.id,
                        message_id=None,
                        uploaded_by_employee_id=audit_employee_id,
                        uploaded_by_user_id=audit_user_id,
                        filename=stored.original_name,
                        stored_path=stored.relative_path,
                        content_type=stored.content_type,
                        size_bytes=stored.size,
                    )
                )

            await self._logs.add(
                ticket.id,
                TicketAction.CREATED,
                actor_employee_id=audit_employee_id,
                actor_user_id=audit_user_id,
                text=created_text,
                details={"category": category.name, "with_file": stored is not None},
            )
            if stored is not None:
                await self._logs.add(
                    ticket.id,
                    TicketAction.ATTACHMENT_ADDED,
                    actor_employee_id=audit_employee_id,
                    actor_user_id=audit_user_id,
                    text=f"Добавлен файл {stored.original_name}",
                    details={"size": stored.size, "content_type": stored.content_type},
                )

            await self._session.commit()
        except BaseException:
            await self._abort(stored, subdir)
            raise

        creator = (
            employee.username
            if actor is None
            else f"{actor.name} on behalf of {employee.username}"
        )
        logger.info(
            "ticket %s created by %s (attachment=%s)",
            ticket.id,
            creator,
            stored is not None,
        )
        return ticket

    async def _abort(self, stored: StoredFile | None, subdir: str) -> None:
        """Откатить транзакцию и стереть всё, что успело появиться на диске.

        Файл без записи в БД — сирота: его никто не найдёт и не удалит. Каталог
        без файла — мусор, который кодится на каждый неудачный запрос.
        """
        with contextlib.suppress(Exception):
            await self._session.rollback()
        if stored is not None:
            with contextlib.suppress(Exception):
                await self._storage.delete(stored.relative_path)
        with contextlib.suppress(Exception):
            self._storage.remove_empty_dir(subdir)
