"""Передача заявки другому исполнителю и ``assignee_id`` в контракте.

Причина отдельного файла: ошибка «окно ответа не активно» возникла не в
правах, а в схеме ответа — ``TicketRead`` не отдавал ``assignee_id``, хотя
фронтенд сравнивает именно его. Поэтому контракт проверяется здесь же, рядом
с правами на переназначение.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, Forbidden, NotFound
from app.core.security import create_access_token
from app.infrastructure.db.models import TicketAction, TicketStatus, User
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.repositories.users import UserRepository
from app.services.auth import principal_for_employee, principal_for_user
from app.services.tickets.workflow import TicketWorkflowService


@pytest.fixture
def workflow(session: AsyncSession) -> TicketWorkflowService:
    return TicketWorkflowService(
        session,
        TicketRepository(session),
        LogRepository(session),
        UserRepository(session),
    )


def auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_user(user))}"}


def employee_auth(employee) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_employee(employee))}"}


async def actions(session: AsyncSession, ticket_id: UUID) -> list[TicketAction]:
    rows = await LogRepository(session).list_by_ticket(ticket_id)
    return [row.action for row in rows]


class TestAssigneeContract:
    async def test_detail_exposes_assignee_id(
        self,
        api_client: AsyncClient,
        ticket_factory,
        engineer: User,
    ) -> None:
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        response = await api_client.get(
            f"/api/workspace/tickets/{ticket.id}", headers=auth(engineer)
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["assignee_id"] == str(engineer.id)
        assert payload["assignee"]["id"] == str(engineer.id)

    async def test_list_exposes_assignee_id(
        self,
        api_client: AsyncClient,
        ticket_factory,
        engineer: User,
    ) -> None:
        await ticket_factory(assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS)

        response = await api_client.get("/api/workspace/tickets", headers=auth(engineer))

        assert response.status_code == 200
        assert response.json()["items"][0]["assignee_id"] == str(engineer.id)


class TestAssignService:
    async def test_assignee_transfers_own_ticket(
        self,
        workflow: TicketWorkflowService,
        session: AsyncSession,
        ticket_factory,
        engineer: User,
        user_factory,
        commits,
    ) -> None:
        other = await user_factory(login="other", full_name="Other Engineer")
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        result = await workflow.assign(principal_for_user(engineer), ticket.id, other.id)

        assert result.assignee_id == other.id
        assert result.status is TicketStatus.IN_PROGRESS
        assert await actions(session, ticket.id) == [TicketAction.ASSIGNED]
        assert commits["count"] == 1

    async def test_stranger_engineer_cannot_transfer(
        self,
        workflow: TicketWorkflowService,
        ticket_factory,
        engineer: User,
        user_factory,
    ) -> None:
        stranger = await user_factory(login="stranger")
        other = await user_factory(login="other")
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        with pytest.raises(Forbidden, match="только её исполнитель"):
            await workflow.assign(principal_for_user(stranger), ticket.id, other.id)

    async def test_admin_transfers_any_ticket(
        self,
        workflow: TicketWorkflowService,
        ticket_factory,
        engineer: User,
        admin: User,
        user_factory,
    ) -> None:
        other = await user_factory(login="other")
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        result = await workflow.assign(principal_for_user(admin), ticket.id, other.id)

        assert result.assignee_id == other.id

    async def test_closed_ticket_cannot_be_transferred(
        self,
        workflow: TicketWorkflowService,
        ticket_factory,
        engineer: User,
        user_factory,
    ) -> None:
        other = await user_factory(login="other")
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.CLOSED
        )

        with pytest.raises(Conflict, match="Закрытую"):
            await workflow.assign(principal_for_user(engineer), ticket.id, other.id)

    async def test_engineer_cannot_assign_unclaimed_ticket(
        self,
        workflow: TicketWorkflowService,
        ticket_factory,
        engineer: User,
        user_factory,
    ) -> None:
        other = await user_factory(login="other")
        ticket = await ticket_factory(status=TicketStatus.NEW)

        with pytest.raises(Forbidden, match="возьмите"):
            await workflow.assign(principal_for_user(engineer), ticket.id, other.id)

    async def test_admin_assignment_of_new_ticket_starts_work(
        self,
        workflow: TicketWorkflowService,
        session: AsyncSession,
        ticket_factory,
        admin: User,
        engineer: User,
        commits,
    ) -> None:
        ticket = await ticket_factory(status=TicketStatus.NEW)

        result = await workflow.assign(principal_for_user(admin), ticket.id, engineer.id)

        assert result.status is TicketStatus.IN_PROGRESS
        assert result.assignee_id == engineer.id
        assert await actions(session, ticket.id) == [
            TicketAction.ASSIGNED,
            TicketAction.STATUS_CHANGED,
        ]
        assert commits["count"] == 1

    async def test_inactive_target_is_rejected(
        self,
        workflow: TicketWorkflowService,
        ticket_factory,
        engineer: User,
        user_factory,
    ) -> None:
        inactive = await user_factory(login="inactive", is_active=False)
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        with pytest.raises(Conflict, match="отключена"):
            await workflow.assign(
                principal_for_user(engineer), ticket.id, inactive.id
            )

    async def test_unknown_target_is_404(
        self,
        workflow: TicketWorkflowService,
        ticket_factory,
        engineer: User,
    ) -> None:
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        with pytest.raises(NotFound):
            await workflow.assign(principal_for_user(engineer), ticket.id, uuid4())

    async def test_same_assignee_is_idempotent(
        self,
        workflow: TicketWorkflowService,
        session: AsyncSession,
        ticket_factory,
        engineer: User,
        commits,
    ) -> None:
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        result = await workflow.assign(
            principal_for_user(engineer), ticket.id, engineer.id
        )

        assert result.assignee_id == engineer.id
        assert await actions(session, ticket.id) == []
        assert commits["count"] == 0

    async def test_applicant_cannot_transfer(
        self,
        workflow: TicketWorkflowService,
        ticket_factory,
        engineer: User,
        employee_factory,
        user_factory,
    ) -> None:
        applicant = await employee_factory(username="applicant")
        other = await user_factory(login="other")
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        with pytest.raises(Forbidden):
            await workflow.assign(
                principal_for_employee(applicant), ticket.id, other.id
            )

    async def test_list_assignees_excludes_inactive(
        self,
        workflow: TicketWorkflowService,
        engineer: User,
        user_factory,
    ) -> None:
        await user_factory(login="inactive", is_active=False)

        items = await workflow.list_assignees()

        logins = {user.login for user in items}
        assert engineer.login in logins
        assert "inactive" not in logins


class TestAssignApi:
    async def test_assignee_transfers_ticket(
        self,
        api_client: AsyncClient,
        ticket_factory,
        engineer: User,
        user_factory,
    ) -> None:
        other = await user_factory(login="other")
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        response = await api_client.post(
            f"/api/workspace/tickets/{ticket.id}/assign",
            json={"assignee_id": str(other.id)},
            headers=auth(engineer),
        )

        assert response.status_code == 200
        assert response.json()["assignee_id"] == str(other.id)

    async def test_assignment_schedules_notification(
        self,
        api_client: AsyncClient,
        ticket_factory,
        engineer: User,
        user_factory,
        mail_outbox,
    ) -> None:
        other = await user_factory(login="notify-target")
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        response = await api_client.post(
            f"/api/workspace/tickets/{ticket.id}/assign",
            json={"assignee_id": str(other.id)},
            headers=auth(engineer),
        )

        assert response.status_code == 200
        assert (str(ticket.id), str(other.id)) in mail_outbox.assignment

    async def test_extra_fields_are_rejected(
        self,
        api_client: AsyncClient,
        ticket_factory,
        engineer: User,
        user_factory,
    ) -> None:
        other = await user_factory(login="other")
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )

        response = await api_client.post(
            f"/api/workspace/tickets/{ticket.id}/assign",
            json={"assignee_id": str(other.id), "status": "closed"},
            headers=auth(engineer),
        )

        assert response.status_code == 422

    async def test_assignees_available_to_staff(
        self,
        api_client: AsyncClient,
        engineer: User,
        user_factory,
    ) -> None:
        await user_factory(login="inactive", is_active=False)

        response = await api_client.get(
            "/api/workspace/assignees", headers=auth(engineer)
        )

        assert response.status_code == 200
        logins = {item["login"] for item in response.json()}
        assert engineer.login in logins
        assert "inactive" not in logins

    async def test_applicant_gets_403(
        self,
        api_client: AsyncClient,
        ticket_factory,
        engineer: User,
        employee_factory,
    ) -> None:
        applicant = await employee_factory(username="applicant")
        ticket = await ticket_factory(
            assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )
        headers = employee_auth(applicant)

        list_response = await api_client.get(
            "/api/workspace/assignees", headers=headers
        )
        assign_response = await api_client.post(
            f"/api/workspace/tickets/{ticket.id}/assign",
            json={"assignee_id": str(engineer.id)},
            headers=headers,
        )

        assert list_response.status_code == 403
        assert assign_response.status_code == 403
