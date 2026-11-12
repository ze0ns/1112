"""Обратная связь со страницы публичного справочника.

Справочник открыт всем без авторизации, поэтому у формы обратной связи нет
личности заявителя. Заявка всё равно попадает в общий конвейер Helpdesk:
от имени служебной учётной записи ``svc-feedback`` в категории
«Обратная связь». Служебная запись создаётся лениво, при первой отправке,
и не появляется в самом справочнике (фильтр ``svc-`` в репозитории).

Публичную форму обязан защищать троттлинг: без него страница превращается
в бесконечный генератор заявок для любого скрипта.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import RateLimited
from app.core.logging import get_logger
from app.infrastructure.db.models import Category, Employee, Ticket
from app.infrastructure.repositories.categories import CategoryRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.schemas.phonebook import FeedbackCreate
from app.schemas.ticket import TicketCreate
from app.services.tickets.creation import TicketCreationService

logger = get_logger(__name__)

#: Имя категории и логин служебного сотрудника стабильны: по ним панель ИТ
#: узнаёт письма от формы справочника.
FEEDBACK_CATEGORY_NAME = "Обратная связь"
SERVICE_EMPLOYEE_USERNAME = "svc-feedback"

#: Троттлинг: не больше N заявок за окно. Объём обратной связи по справочнику
#: мизерный, поэтому лимит общий (не на IP): его хватает от живых людей и он
#: не требует хранения адресов в БД.
FEEDBACK_WINDOW = timedelta(minutes=10)
FEEDBACK_WINDOW_LIMIT = 5

SUBJECT = "Обратная связь: телефонный справочник"


class PhonebookFeedbackService:
    def __init__(self, session: AsyncSession, creation: TicketCreationService) -> None:
        self._session = session
        self._creation = creation

    async def submit(self, payload: FeedbackCreate) -> Ticket:
        """Создать заявку от имени служебного сотрудника; вернуть её (id + номер)."""
        category = await self._ensure_category()
        employee = await self._ensure_service_employee()
        await self._ensure_not_flooded(employee.id)

        ticket = await self._creation.create(
            employee.id,
            TicketCreate(
                subject=SUBJECT,
                description=self._compose(payload),
                category_id=category.id,
            ),
        )
        logger.info(
            "phonebook feedback accepted: ticket=%s number=%s message_len=%s",
            ticket.id,
            ticket.number,
            len(payload.message),
        )
        return ticket

    async def _ensure_category(self) -> Category:
        categories = CategoryRepository(self._session)
        category = await categories.get_by_name(FEEDBACK_CATEGORY_NAME)
        if category is None:
            category = await categories.add(
                Category(
                    name=FEEDBACK_CATEGORY_NAME,
                    description="Сообщения из формы обратной связи телефонного справочника",
                )
            )
        return category

    async def _ensure_service_employee(self) -> Employee:
        employees = EmployeeRepository(self._session)
        employee = await employees.get_by_username(SERVICE_EMPLOYEE_USERNAME)
        if employee is None:
            employee = await employees.add(
                Employee(
                    username=SERVICE_EMPLOYEE_USERNAME,
                    last_name="Служебная запись",
                    first_name="",
                    # Активна, иначе TicketCreationService отвергнет заявку.
                    is_active=True,
                )
            )
        elif not employee.is_active:
            # Служебную учётку может отключить только человек (AD её не знает):
            # без реактивации форма молча перестанет работать.
            employee.is_active = True
        return employee

    async def _ensure_not_flooded(self, employee_id: UUID) -> None:
        threshold = datetime.now(UTC) - FEEDBACK_WINDOW
        count = int(
            await self._session.scalar(
                select(func.count())
                .select_from(Ticket)
                .where(Ticket.employee_id == employee_id, Ticket.created_at > threshold)
            )
            or 0
        )
        if count >= FEEDBACK_WINDOW_LIMIT:
            raise RateLimited(
                f"Слишком много обращений подряд: не больше {FEEDBACK_WINDOW_LIMIT} "
                f"за {FEEDBACK_WINDOW.seconds // 60} минут",
                headers={"Retry-After": str(FEEDBACK_WINDOW.seconds)},
            )

    @staticmethod
    def _compose(payload: FeedbackCreate) -> str:
        lines = [
            "Сообщение из формы обратной связи на странице телефонного справочника.",
            "",
        ]
        if payload.name:
            lines.append(f"Имя: {payload.name}")
        if payload.contact:
            lines.append(f"Контакт: {payload.contact}")
        if payload.name or payload.contact:
            lines.append("")
        lines.append("Сообщение:")
        lines.append(payload.message)
        return "\n".join(lines)
