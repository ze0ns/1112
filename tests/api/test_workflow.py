"""Workflow и переписка: переходы статусов, права и аудит.

Отдельный тест на **настоящем движке с коммитами** проверяет гонку двух
инженеров за один тикет: проигравший обязан получить 409, а не второго
исполнителя.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.exceptions import Conflict, Forbidden, NotFound
from app.infrastructure.db.models import (
    Employee,
    Ticket,
    TicketAction,
    TicketLog,
    TicketStatus,
    User,
)
from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.idempotency import MessageIdempotencyRepository
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.repositories.users import UserRepository
from app.schemas import MessageCreate, MessageRead
from app.services.auth import principal_for_employee, principal_for_user
from app.services.tickets.logs import actor_columns, add_log
from app.services.tickets.messaging import TicketMessageService
from app.services.tickets.workflow import TicketWorkflowService


@pytest.fixture
def workflow(session: AsyncSession) -> TicketWorkflowService:
    return TicketWorkflowService(
        session, TicketRepository(session), LogRepository(session), UserRepository(session)
    )


@pytest.fixture
def messaging(session: AsyncSession, storage) -> TicketMessageService:
    return TicketMessageService(
        session,
        TicketRepository(session),
        MessageRepository(session),
        LogRepository(session),
        AttachmentRepository(session),
        storage,
        MessageIdempotencyRepository(session),
    )


async def actions(session: AsyncSession, ticket_id: UUID) -> list[TicketAction]:
    rows = await LogRepository(session).list_by_ticket(ticket_id)
    return [row.action for row in rows]


async def message_bodies(session: AsyncSession, ticket_id: UUID) -> list[str]:
    rows = await MessageRepository(session).list_by_ticket(ticket_id)
    return [row.body for row in rows]


@pytest.fixture
async def in_progress(session: AsyncSession, ticket_factory, employee_factory, engineer):
    """Тикет, уже взятый этим инженером в работу."""
    author = await employee_factory(username="author")
    ticket = await ticket_factory(
        employee=author, assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
    )
    return ticket, author, engineer


class TestTake:
    async def test_happy_path(
        self,
        workflow: TicketWorkflowService,
        session: AsyncSession,
        ticket_factory,
        engineer,
        commits,
    ) -> None:
        ticket = await ticket_factory()

        result = await workflow.take(principal_for_user(engineer), ticket.id)

        assert result.status is TicketStatus.IN_PROGRESS
        assert result.assignee_id == engineer.id
        assert result.closed_at is None
        assert await actions(session, ticket.id) == [
            TicketAction.ASSIGNED,
            TicketAction.STATUS_CHANGED,
        ]
        assert commits["count"] == 1

    async def test_detail_is_returned_with_assignee(
        self, workflow: TicketWorkflowService, ticket_factory, engineer
    ) -> None:
        ticket = await ticket_factory()

        result = await workflow.take(principal_for_user(engineer), ticket.id)

        assert result.assignee is not None and result.assignee.login == engineer.login
        assert len(result.logs) == 2

    async def test_repeated_take_by_the_same_engineer_is_409(
        self,
        workflow: TicketWorkflowService,
        session: AsyncSession,
        ticket_factory,
        engineer,
        commits,
    ) -> None:
        ticket = await ticket_factory()
        actor = principal_for_user(engineer)
        await workflow.take(actor, ticket.id)
        commits["count"] = 0

        with pytest.raises(Conflict, match="уже взят"):
            await workflow.take(actor, ticket.id)
        assert commits["count"] == 0

    async def test_take_by_another_engineer_is_409(
        self, workflow: TicketWorkflowService, ticket_factory, engineer, user_factory
    ) -> None:
        ticket = await ticket_factory()
        await workflow.take(principal_for_user(engineer), ticket.id)
        rival = await user_factory(login="rival")

        with pytest.raises(Conflict, match="уже взят"):
            await workflow.take(principal_for_user(rival), ticket.id)

    async def test_closed_ticket_cannot_be_taken(
        self, workflow: TicketWorkflowService, ticket_factory, engineer
    ) -> None:
        ticket = await ticket_factory(status=TicketStatus.CLOSED, assignee_id=engineer.id)

        with pytest.raises(Conflict, match="Закрытый"):
            await workflow.take(principal_for_user(engineer), ticket.id)

    async def test_employee_cannot_take(
        self,
        workflow: TicketWorkflowService,
        session: AsyncSession,
        ticket_factory,
        employee_factory,
        commits,
    ) -> None:
        ticket = await ticket_factory()
        applicant = await employee_factory(username="curious")

        with pytest.raises(Forbidden):
            await workflow.take(principal_for_employee(applicant), ticket.id)
        assert await actions(session, ticket.id) == []
        assert commits["count"] == 0

    async def test_unknown_ticket_is_404(self, workflow: TicketWorkflowService, engineer) -> None:
        import uuid

        with pytest.raises(NotFound):
            await workflow.take(principal_for_user(engineer), uuid.uuid4())


class TestClose:
    async def test_assignee_closes(
        self, workflow: TicketWorkflowService, session: AsyncSession, in_progress, commits
    ) -> None:
        ticket, _author, engineer = in_progress

        result = await workflow.close(principal_for_user(engineer), ticket.id)

        assert result.status is TicketStatus.CLOSED
        assert result.closed_at is not None
        assert (
            result.closed_at.tzinfo is not None
            and result.closed_at.utcoffset().total_seconds() == 0
        )
        assert result.worked_hours is None
        assert await actions(session, ticket.id) == [TicketAction.STATUS_CHANGED]
        assert commits["count"] == 1

    async def test_close_records_worked_hours(
        self, workflow: TicketWorkflowService, session: AsyncSession, in_progress, commits
    ) -> None:
        """Исполнитель при закрытии указывает отработанные часы."""
        ticket, _author, engineer = in_progress

        result = await workflow.close(
            principal_for_user(engineer), ticket.id, worked_hours=Decimal("1.5")
        )

        assert result.status is TicketStatus.CLOSED
        assert result.worked_hours == Decimal("1.50")
        rows = await LogRepository(session).list_by_ticket(ticket.id)
        assert rows[-1].details == {
            "from": "in_progress",
            "to": "closed",
            "worked_hours": "1.5",
        }
        assert commits["count"] == 1

    async def test_close_without_hours_keeps_previous_value(
        self,
        workflow: TicketWorkflowService,
        messaging: TicketMessageService,
        in_progress,
    ) -> None:
        """Переоткрытие и повторное закрытие без часов не теряет значение."""
        ticket, author, engineer = in_progress

        await workflow.close(principal_for_user(engineer), ticket.id, Decimal("2"))
        await messaging.add_employee_message(
            principal_for_employee(author), ticket.id, MessageCreate(body="Снова сломалось")
        )
        result = await workflow.close(principal_for_user(engineer), ticket.id)

        assert result.worked_hours == Decimal("2.00")

    async def test_stranger_engineer_cannot_close(
        self, workflow: TicketWorkflowService, in_progress, user_factory
    ) -> None:
        ticket, _author, _engineer = in_progress
        stranger = await user_factory(login="stranger")

        with pytest.raises(Forbidden):
            await workflow.close(principal_for_user(stranger), ticket.id)

    async def test_admin_can_close_anyone(
        self, workflow: TicketWorkflowService, in_progress, admin
    ) -> None:
        ticket, _author, _engineer = in_progress

        result = await workflow.close(principal_for_user(admin), ticket.id)
        assert result.status is TicketStatus.CLOSED

    async def test_admin_still_needs_in_progress(
        self, workflow: TicketWorkflowService, ticket_factory, admin
    ) -> None:
        ticket = await ticket_factory(status=TicketStatus.NEW)

        with pytest.raises(Conflict, match="в работе"):
            await workflow.close(principal_for_user(admin), ticket.id)

    async def test_new_unassigned_ticket_is_403_for_engineer(
        self, workflow: TicketWorkflowService, ticket_factory, engineer
    ) -> None:
        ticket = await ticket_factory(status=TicketStatus.NEW)

        with pytest.raises(Forbidden):
            await workflow.close(principal_for_user(engineer), ticket.id)

    async def test_double_close_is_409(
        self, workflow: TicketWorkflowService, in_progress, engineer
    ) -> None:
        ticket, _author, _engineer = in_progress
        actor = principal_for_user(engineer)
        await workflow.close(actor, ticket.id)

        with pytest.raises(Conflict, match="уже закрыт"):
            await workflow.close(actor, ticket.id)


class TestEmployeeMessages:
    async def test_message_on_open_ticket(
        self, messaging: TicketMessageService, session: AsyncSession, in_progress, commits
    ) -> None:
        ticket, author, _engineer = in_progress

        message = await messaging.add_employee_message(
            principal_for_employee(author), ticket.id, MessageCreate(body="Дополнительные детали")
        )

        assert message.author_employee_id == author.id
        assert ticket.status is TicketStatus.IN_PROGRESS  # статус не менялся
        assert await message_bodies(session, ticket.id) == ["Дополнительные детали"]
        assert await actions(session, ticket.id) == [TicketAction.MESSAGE_ADDED]
        assert commits["count"] == 1

    async def test_message_reopens_closed_ticket(
        self,
        messaging: TicketMessageService,
        session: AsyncSession,
        ticket_factory,
        employee_factory,
        engineer,
    ) -> None:
        author = await employee_factory(username="opener")
        ticket = await ticket_factory(
            employee=author, status=TicketStatus.CLOSED, assignee_id=engineer.id, closed_at=None
        )

        await messaging.add_employee_message(
            principal_for_employee(author), ticket.id, MessageCreate(body="Снова сломалось")
        )

        assert ticket.status is TicketStatus.IN_PROGRESS
        assert ticket.closed_at is None
        assert await actions(session, ticket.id) == [
            TicketAction.REOPENED,
            TicketAction.MESSAGE_ADDED,
        ]
        # Исполнитель сохраняется: реанимация не снимает назначение.
        assert ticket.assignee_id == engineer.id

    async def test_new_ticket_stays_new(
        self, messaging: TicketMessageService, ticket_factory, employee_factory
    ) -> None:
        author = await employee_factory(username="first")
        ticket = await ticket_factory(employee=author, status=TicketStatus.NEW)

        await messaging.add_employee_message(
            principal_for_employee(author), ticket.id, MessageCreate(body="уточнение")
        )
        assert ticket.status is TicketStatus.NEW

    async def test_stranger_employee_gets_404(
        self,
        messaging: TicketMessageService,
        session: AsyncSession,
        ticket_factory,
        employee_factory,
        commits,
    ) -> None:
        author = await employee_factory(username="owner")
        stranger = await employee_factory(username="intruder")
        ticket = await ticket_factory(employee=author)

        with pytest.raises(NotFound):
            await messaging.add_employee_message(
                principal_for_employee(stranger), ticket.id, MessageCreate(body="чужое")
            )
        assert await message_bodies(session, ticket.id) == []
        assert commits["count"] == 0

    async def test_detail_carries_the_message_with_author(
        self, messaging: TicketMessageService, in_progress
    ) -> None:
        ticket, author, _engineer = in_progress

        message = await messaging.add_employee_message(
            principal_for_employee(author), ticket.id, MessageCreate(body="привет")
        )

        # author_kind/author_name — производные поля схемы, а не атрибуты модели
        # author_kind/author_name — производные поля схемы; они работают,
        # только потому что сервис отдаёт сообщение с загруженными связями.
        rendered = MessageRead.model_validate(message)
        assert rendered.author_kind == "employee"
        assert rendered.author_name == f"{author.last_name} {author.first_name}"
        assert rendered.attachments == []

    async def test_staff_actor_is_rejected_on_employee_path(
        self, messaging: TicketMessageService, in_progress, engineer
    ) -> None:
        ticket, _author, _engineer = in_progress
        with pytest.raises(NotFound):
            await messaging.add_employee_message(
                principal_for_user(engineer), ticket.id, MessageCreate(body="x")
            )


class TestStaffMessages:
    async def test_assignee_answers(
        self, messaging: TicketMessageService, session: AsyncSession, in_progress, engineer, commits
    ) -> None:
        ticket, _author, _engineer = in_progress

        message = await messaging.add_user_message(
            principal_for_user(engineer), ticket.id, MessageCreate(body="Проверьте кабель")
        )

        assert message.author_user_id == engineer.id
        assert ticket.status is TicketStatus.IN_PROGRESS
        assert await actions(session, ticket.id) == [TicketAction.MESSAGE_ADDED]
        assert commits["count"] == 1

    async def test_non_assignee_engineer_is_403(
        self, messaging: TicketMessageService, in_progress, user_factory
    ) -> None:
        ticket, _author, _engineer = in_progress
        rival = await user_factory(login="rival")

        with pytest.raises(Forbidden):
            await messaging.add_user_message(
                principal_for_user(rival), ticket.id, MessageCreate(body="x")
            )

    async def test_assignee_must_take_a_new_ticket_first(
        self, messaging: TicketMessageService, ticket_factory, engineer
    ) -> None:
        ticket = await ticket_factory(assignee_id=engineer.id, status=TicketStatus.NEW)

        with pytest.raises(Conflict, match="возьмите тикет в работу"):
            await messaging.add_user_message(
                principal_for_user(engineer), ticket.id, MessageCreate(body="x")
            )

    async def test_engineer_cannot_answer_a_closed_ticket(
        self, messaging: TicketMessageService, ticket_factory, engineer
    ) -> None:
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.CLOSED, closed_at=None
        )

        with pytest.raises(Conflict, match="закрыт"):
            await messaging.add_user_message(
                principal_for_user(engineer), ticket.id, MessageCreate(body="x")
            )

    async def test_admin_may_answer_anything(
        self, messaging: TicketMessageService, ticket_factory, admin
    ) -> None:
        fresh = await ticket_factory(status=TicketStatus.NEW)
        closed = await ticket_factory(status=TicketStatus.CLOSED, closed_at=None)

        await messaging.add_user_message(
            principal_for_user(admin), fresh.id, MessageCreate(body="a")
        )
        message = await messaging.add_user_message(
            principal_for_user(admin), closed.id, MessageCreate(body="b")
        )

        assert message.author_user_id == admin.id
        assert closed.status is TicketStatus.CLOSED  # staff не реанимирует

    async def test_employee_actor_is_rejected_on_staff_path(
        self, messaging: TicketMessageService, in_progress, employee_factory
    ) -> None:
        ticket, _author, _engineer = in_progress
        applicant = await employee_factory(username="sneaky")

        with pytest.raises(Forbidden):
            await messaging.add_user_message(
                principal_for_employee(applicant), ticket.id, MessageCreate(body="x")
            )


class TestAuditMapping:
    async def test_employee_action_fills_employee_column(
        self, messaging: TicketMessageService, session: AsyncSession, in_progress
    ) -> None:
        ticket, author, _engineer = in_progress
        await messaging.add_employee_message(
            principal_for_employee(author), ticket.id, MessageCreate(body="x")
        )

        row = await session.scalar(select(TicketLog).where(TicketLog.ticket_id == ticket.id))
        assert row is not None
        assert row.actor_employee_id == author.id
        assert row.actor_user_id is None

    async def test_staff_action_fills_user_column(
        self, messaging: TicketMessageService, session: AsyncSession, in_progress, engineer
    ) -> None:
        ticket, _author, _engineer = in_progress
        await messaging.add_user_message(
            principal_for_user(engineer), ticket.id, MessageCreate(body="x")
        )

        row = await session.scalar(select(TicketLog).where(TicketLog.ticket_id == ticket.id))
        assert row is not None
        assert row.actor_user_id == engineer.id
        assert row.actor_employee_id is None

    def test_actor_columns_split(self, employee_factory, user_factory) -> None:
        emp_id, usr_id = UUID(int=1), UUID(int=2)
        assert actor_columns(_P(emp_id, "employee")) == (emp_id, None)
        assert actor_columns(_P(usr_id, "user")) == (None, usr_id)
        assert actor_columns(None) == (None, None)

    async def test_long_text_is_truncated_to_column_size(
        self, session: AsyncSession, ticket_factory
    ) -> None:
        ticket = await ticket_factory()

        log = await add_log(
            LogRepository(session),
            ticket.id,
            TicketAction.STATUS_CHANGED,
            text="д" * 600,
        )

        assert len(log.text) == 500


def _P(actor_id: UUID, kind: str) -> Any:
    from app.core.security import Principal

    return Principal(
        id=actor_id, kind=kind, role="employee" if kind == "employee" else "engineer", name="N"
    )


class TestConcurrentTake:
    """Два инженера, один тикет: один побеждает, второй получает 409."""

    @pytest.fixture
    async def real_factory(
        self, test_database_url: str
    ) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
        engine = create_async_engine(test_database_url)
        try:
            yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        finally:
            async with engine.begin() as connection:
                for table in (
                    "ticket_logs",
                    "ticket_messages",
                    "ticket_attachments",
                    "tickets",
                    "categories",
                    "employees",
                    "users",
                ):
                    await connection.execute(text(f"TRUNCATE {table} CASCADE"))
            await engine.dispose()

    async def test_only_one_engineer_wins(
        self, real_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        from app.infrastructure.db.models import Category, UserRole
        from app.infrastructure.repositories.categories import CategoryRepository
        from app.infrastructure.repositories.employees import EmployeeRepository

        async with real_factory() as setup:
            category = await CategoryRepository(setup).add(Category(name="Кат"))
            author = await EmployeeRepository(setup).add(
                Employee(username="author", first_name="А", last_name="Б", is_active=True)
            )
            first = await UserRepository(setup).add(
                User(
                    login="first",
                    hashed_password="x" * 60,
                    full_name="Первый",
                    role=UserRole.ENGINEER,
                )
            )
            second = await UserRepository(setup).add(
                User(
                    login="second",
                    hashed_password="x" * 60,
                    full_name="Второй",
                    role=UserRole.ENGINEER,
                )
            )
            repo = TicketRepository(setup)
            ticket = await repo.add(
                Ticket(
                    subject="Гонка",
                    description="Два инженера",
                    status=TicketStatus.NEW,
                    category_id=category.id,
                    employee_id=author.id,
                )
            )
            ticket_id, first_id, second_id = ticket.id, first.id, second.id
            await setup.commit()

        async def _take(user_id: UUID, login: str) -> str:
            from app.core.security import Principal

            async with real_factory() as session:
                service = TicketWorkflowService(
                    session,
                    TicketRepository(session),
                    LogRepository(session),
                    UserRepository(session),
                )
                actor = Principal(id=user_id, kind="user", role="engineer", name=login)
                try:
                    await service.take(actor, ticket_id)
                    return "won"
                except Conflict:
                    return "conflict"

        outcomes = await asyncio.gather(_take(first_id, "first"), _take(second_id, "second"))

        assert sorted(outcomes) == ["conflict", "won"]

        async with real_factory() as check:
            stored = await check.get(Ticket, ticket_id)
            assignees = await check.scalars(
                select(TicketLog).where(
                    TicketLog.ticket_id == ticket_id, TicketLog.action == TicketAction.ASSIGNED
                )
            )
        assert stored is not None
        assert stored.status is TicketStatus.IN_PROGRESS
        assert stored.assignee_id in {first_id, second_id}
        assert len(list(assignees)) == 1
