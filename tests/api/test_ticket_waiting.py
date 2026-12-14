"""Статус ``waiting`` — «заявка ждёт заявителя» (P1, шаги 1–4).

Инженер ответил и ждёт реакции: заявка остаётся за ним, но не висит «в работе».
Здесь зафиксированы переходы, права, аудит и письма, а также то, что ответ
заявителя оживляет отложенную заявку без записи ``REOPENED``.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, Forbidden, NotFound
from app.core.security import create_access_token
from app.infrastructure.db.models import TicketAction, TicketStatus
from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.idempotency import MessageIdempotencyRepository
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.repositories.users import UserRepository
from app.schemas import MessageCreate
from app.services.auth import principal_for_employee, principal_for_user
from app.services.tickets.messaging import TicketMessageService
from app.services.tickets.workflow import TicketWorkflowService


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def _intercept_mail(mail_outbox):
    """Письма не уходят в боевую БД: задание перехватывается на границе очереди."""
    return mail_outbox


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


@pytest.fixture
async def in_progress(session: AsyncSession, ticket_factory, employee_factory, engineer):
    author = await employee_factory(username="waiting-author")
    ticket = await ticket_factory(
        employee=author, assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
    )
    return ticket, author, engineer


@pytest.fixture
async def waiting_ticket(workflow: TicketWorkflowService, in_progress):
    ticket, author, engineer = in_progress
    await workflow.wait_for_applicant(principal_for_user(engineer), ticket.id)
    return ticket, author, engineer


async def actions(session: AsyncSession, ticket_id: UUID) -> list[TicketAction]:
    rows = await LogRepository(session).list_by_ticket(ticket_id)
    return [row.action for row in rows]


class TestWaitTransition:
    async def test_assignee_marks_waiting(
        self, workflow: TicketWorkflowService, session: AsyncSession, in_progress, commits
    ) -> None:
        ticket, _author, engineer = in_progress

        result = await workflow.wait_for_applicant(principal_for_user(engineer), ticket.id)

        assert result.status is TicketStatus.WAITING
        # Исполнитель сохраняется: ответ заявителя вернёт заявку ему же.
        assert result.assignee_id == engineer.id
        assert result.closed_at is None
        assert commits["count"] == 1

        logs = await LogRepository(session).list_by_ticket(ticket.id)
        assert [row.action for row in logs] == [TicketAction.STATUS_CHANGED]
        assert logs[-1].details == {"from": "in_progress", "to": "waiting"}

    async def test_admin_may_mark_anyones_ticket(
        self, workflow: TicketWorkflowService, in_progress, admin
    ) -> None:
        ticket, _author, _engineer = in_progress

        result = await workflow.wait_for_applicant(principal_for_user(admin), ticket.id)

        assert result.status is TicketStatus.WAITING

    async def test_stranger_engineer_is_forbidden(
        self, workflow: TicketWorkflowService, in_progress, user_factory
    ) -> None:
        ticket, _author, _engineer = in_progress
        stranger = await user_factory(login="waiting-stranger")

        with pytest.raises(Forbidden):
            await workflow.wait_for_applicant(principal_for_user(stranger), ticket.id)

    async def test_employee_cannot_mark_waiting(
        self, workflow: TicketWorkflowService, in_progress
    ) -> None:
        ticket, author, _engineer = in_progress

        with pytest.raises(Forbidden):
            await workflow.wait_for_applicant(principal_for_employee(author), ticket.id)

    async def test_new_ticket_is_conflict(
        self, workflow: TicketWorkflowService, ticket_factory, admin
    ) -> None:
        ticket = await ticket_factory(status=TicketStatus.NEW)

        with pytest.raises(Conflict, match="в работе"):
            await workflow.wait_for_applicant(principal_for_user(admin), ticket.id)

    async def test_closed_ticket_is_conflict(
        self, workflow: TicketWorkflowService, ticket_factory, engineer, admin
    ) -> None:
        ticket = await ticket_factory(status=TicketStatus.CLOSED, assignee_id=engineer.id)

        with pytest.raises(Conflict, match="Закрытую"):
            await workflow.wait_for_applicant(principal_for_user(admin), ticket.id)

    async def test_repeated_wait_is_conflict(
        self, workflow: TicketWorkflowService, waiting_ticket, engineer
    ) -> None:
        ticket, _author, _engineer = waiting_ticket

        with pytest.raises(Conflict, match="уже ждёт"):
            await workflow.wait_for_applicant(principal_for_user(engineer), ticket.id)

    async def test_unknown_ticket_is_404(
        self, workflow: TicketWorkflowService, engineer
    ) -> None:
        with pytest.raises(NotFound):
            await workflow.wait_for_applicant(principal_for_user(engineer), uuid4())


class TestCloseFromWaiting:
    async def test_assignee_closes_waiting_ticket(
        self, workflow: TicketWorkflowService, waiting_ticket, engineer
    ) -> None:
        ticket, _author, _engineer = waiting_ticket

        result = await workflow.close(
            principal_for_user(engineer), ticket.id, worked_hours=Decimal("0.5")
        )

        assert result.status is TicketStatus.CLOSED
        assert result.closed_at is not None
        assert result.worked_hours == Decimal("0.50")

    async def test_stranger_still_cannot_close(
        self, workflow: TicketWorkflowService, waiting_ticket, user_factory
    ) -> None:
        ticket, _author, _engineer = waiting_ticket
        stranger = await user_factory(login="close-stranger")

        with pytest.raises(Forbidden):
            await workflow.close(principal_for_user(stranger), ticket.id)


class TestWaitingMessages:
    async def test_applicant_reply_resumes_without_reopened(
        self,
        messaging: TicketMessageService,
        session: AsyncSession,
        waiting_ticket,
        engineer,
    ) -> None:
        ticket, author, _engineer = waiting_ticket

        await messaging.add_employee_message(
            principal_for_employee(author), ticket.id, MessageCreate(body="Вот скриншот")
        )

        assert ticket.status is TicketStatus.IN_PROGRESS
        assert ticket.closed_at is None
        assert ticket.assignee_id == engineer.id
        assert await actions(session, ticket.id) == [
            TicketAction.STATUS_CHANGED,
            TicketAction.STATUS_CHANGED,
            TicketAction.MESSAGE_ADDED,
        ]
        logs = await LogRepository(session).list_by_ticket(ticket.id)
        assert logs[1].details == {"from": "waiting", "to": "in_progress"}
        assert logs[2].details == {"reopened": False, "resumed": True}

    async def test_staff_reply_keeps_waiting(
        self, messaging: TicketMessageService, session: AsyncSession, waiting_ticket, engineer
    ) -> None:
        ticket, _author, _engineer = waiting_ticket

        await messaging.add_user_message(
            principal_for_user(engineer), ticket.id, MessageCreate(body="Напоминаю про ответ")
        )

        assert ticket.status is TicketStatus.WAITING
        assert await actions(session, ticket.id) == [
            TicketAction.STATUS_CHANGED,
            TicketAction.MESSAGE_ADDED,
        ]

    async def test_closed_reply_still_reopens(
        self,
        messaging: TicketMessageService,
        session: AsyncSession,
        ticket_factory,
        employee_factory,
        engineer,
    ) -> None:
        author = await employee_factory(username="reopener")
        ticket = await ticket_factory(
            employee=author, status=TicketStatus.CLOSED, assignee_id=engineer.id
        )

        await messaging.add_employee_message(
            principal_for_employee(author), ticket.id, MessageCreate(body="Снова сломалось")
        )

        assert ticket.status is TicketStatus.IN_PROGRESS
        assert await actions(session, ticket.id) == [
            TicketAction.REOPENED,
            TicketAction.MESSAGE_ADDED,
        ]


class TestWaitingApi:
    @pytest.fixture
    def engineer_headers(self, engineer) -> dict[str, str]:
        return auth(create_access_token(principal_for_user(engineer)))

    @pytest.fixture
    def employee_headers(self, employee) -> dict[str, str]:
        return auth(create_access_token(principal_for_employee(employee)))

    async def test_endpoint_marks_waiting_and_notifies(
        self,
        api_client: AsyncClient,
        engineer_headers,
        ticket_factory,
        employee,
        engineer,
        mail_outbox,
    ) -> None:
        ticket = await ticket_factory(
            employee=employee, assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        response = await api_client.post(
            f"/api/workspace/tickets/{ticket.id}/waiting", headers=engineer_headers
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "waiting"
        assert body["assignee_id"] == str(engineer.id)
        assert mail_outbox.status == [(str(ticket.id), "in_progress", "waiting")]

    async def test_new_ticket_is_409(
        self, api_client: AsyncClient, ticket_factory, employee, admin
    ) -> None:
        ticket = await ticket_factory(employee=employee, status=TicketStatus.NEW)

        response = await api_client.post(
            f"/api/workspace/tickets/{ticket.id}/waiting",
            headers=auth(create_access_token(principal_for_user(admin))),
        )

        assert response.status_code == 409

    async def test_stranger_engineer_is_403(
        self, api_client: AsyncClient, ticket_factory, employee, engineer, user_factory
    ) -> None:
        ticket = await ticket_factory(
            employee=employee, assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )
        stranger = await user_factory(login="api-stranger")

        response = await api_client.post(
            f"/api/workspace/tickets/{ticket.id}/waiting",
            headers=auth(create_access_token(principal_for_user(stranger))),
        )

        assert response.status_code == 403

    async def test_applicant_cannot_use_the_endpoint(
        self, api_client: AsyncClient, employee_headers, ticket_factory, employee, engineer
    ) -> None:
        ticket = await ticket_factory(
            employee=employee, assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        response = await api_client.post(
            f"/api/workspace/tickets/{ticket.id}/waiting", headers=employee_headers
        )

        assert response.status_code == 403

    async def test_unknown_ticket_is_404(
        self, api_client: AsyncClient, engineer_headers
    ) -> None:
        response = await api_client.post(
            f"/api/workspace/tickets/{uuid4()}/waiting", headers=engineer_headers
        )

        assert response.status_code == 404

    async def test_close_from_waiting_reports_the_real_transition(
        self,
        api_client: AsyncClient,
        engineer_headers,
        ticket_factory,
        employee,
        engineer,
        mail_outbox,
    ) -> None:
        ticket = await ticket_factory(
            employee=employee, assignee_id=engineer.id, status=TicketStatus.WAITING
        )

        response = await api_client.post(
            f"/api/workspace/tickets/{ticket.id}/close",
            headers=engineer_headers,
            json={"worked_hours": 1.5},
        )

        assert response.status_code == 200, response.text
        assert response.json()["status"] == "closed"
        assert mail_outbox.status == [(str(ticket.id), "waiting", "closed")]

    async def test_pool_filters_by_waiting(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee, engineer
    ) -> None:
        wanted = await ticket_factory(
            employee=employee, assignee_id=engineer.id, status=TicketStatus.WAITING
        )
        await ticket_factory(employee=employee, status=TicketStatus.IN_PROGRESS)

        response = await api_client.get(
            "/api/workspace/tickets?status=waiting", headers=engineer_headers
        )

        assert response.status_code == 200
        assert [item["id"] for item in response.json()["items"]] == [str(wanted.id)]

    async def test_applicant_sees_waiting_status(
        self, api_client: AsyncClient, employee_headers, ticket_factory, employee, engineer
    ) -> None:
        ticket = await ticket_factory(
            employee=employee, assignee_id=engineer.id, status=TicketStatus.WAITING
        )

        card = await api_client.get(f"/api/tickets/{ticket.id}", headers=employee_headers)

        assert card.status_code == 200
        assert card.json()["status"] == "waiting"

    async def test_applicant_message_resumes_waiting(
        self,
        api_client: AsyncClient,
        employee_headers,
        engineer_headers,
        ticket_factory,
        employee,
        engineer,
    ) -> None:
        ticket = await ticket_factory(
            employee=employee, assignee_id=engineer.id, status=TicketStatus.WAITING
        )

        reply = await api_client.post(
            f"/api/tickets/{ticket.id}/messages",
            headers=employee_headers,
            json={"body": "Ответ заявителя"},
        )
        assert reply.status_code == 201, reply.text

        after = await api_client.get(
            f"/api/workspace/tickets/{ticket.id}", headers=engineer_headers
        )
        assert after.json()["status"] == "in_progress"
        assert [entry["action"] for entry in after.json()["logs"]] == [
            "status_changed",
            "message_added",
        ]