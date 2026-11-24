"""Вложения в сообщениях переписки (шаг 1 плана улучшений).

Раньше файл можно было приложить только при создании заявки: чтобы дослать
скриншот, заявитель заводил новую заявку. Здесь фиксируется новый контракт —
multipart с ``body`` и ``attachment`` — и то, что старый JSON-контракт жив.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.infrastructure.db.models import TicketAction, TicketStatus
from app.infrastructure.repositories.logs import LogRepository
from app.services.auth import principal_for_employee, principal_for_user

PNG = b"\x89PNG\r\n\x1a\n" + b"msg-payload" * 32


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def applicant_headers(employee) -> dict[str, str]:
    return auth(create_access_token(principal_for_employee(employee)))


def staff_headers(user) -> dict[str, str]:
    return auth(create_access_token(principal_for_user(user)))


async def post_message(
    client: AsyncClient,
    path: str,
    headers: dict[str, str],
    body: str,
    file: tuple | None = None,
):
    kwargs = {"files": {"attachment": file}} if file is not None else {}
    return await client.post(path, headers=headers, data={"body": body}, **kwargs)


@pytest.fixture(autouse=True)
def _no_real_notifications(mail_outbox: SimpleNamespace) -> SimpleNamespace:
    """Письма не уходят в прод: фоновая задача открыла бы свою сессию на боевом движке."""
    return mail_outbox


@pytest.fixture
async def own_ticket(ticket_factory, employee):
    """Заявка заявителя: он может писать в неё в любом статусе."""
    return await ticket_factory(employee=employee, subject="Принтер молчит")


@pytest.fixture
async def taken_ticket(ticket_factory, employee, engineer):
    """Заявка в работе у этого инженера — он может отвечать."""
    return await ticket_factory(
        employee=employee,
        status=TicketStatus.IN_PROGRESS,
        assignee_id=engineer.id,
    )


class TestMessageAttachments:
    async def test_applicant_attaches_a_file(
        self,
        api_client: AsyncClient,
        own_ticket,
        employee,
        storage,
        mail_outbox: SimpleNamespace,
    ) -> None:
        response = await post_message(
            api_client,
            f"/api/tickets/{own_ticket.id}/messages",
            applicant_headers(employee),
            "Скриншот ошибки во вложении",
            ("screen.png", PNG, "image/png"),
        )

        assert response.status_code == 201, response.text
        message = response.json()
        assert message["body"] == "Скриншот ошибки во вложении"
        assert len(message["attachments"]) == 1
        attachment = message["attachments"][0]
        assert attachment["filename"] == "screen.png"
        assert attachment["size_bytes"] == len(PNG)

        download = await api_client.get(
            f"/api/tickets/{own_ticket.id}/attachments/{attachment['id']}",
            headers=applicant_headers(employee),
        )
        assert download.status_code == 200
        assert download.content == PNG
        # Письмо о сообщении ставится ровно один раз, как и раньше.
        assert len(mail_outbox.message) == 1

    async def test_engineer_attaches_a_file(
        self, api_client: AsyncClient, taken_ticket, engineer, employee, storage
    ) -> None:
        response = await post_message(
            api_client,
            f"/api/workspace/tickets/{taken_ticket.id}/messages",
            staff_headers(engineer),
            "Инструкция со скриншотом",
            ("howto.png", PNG, "image/png"),
        )

        assert response.status_code == 201, response.text
        attachment = response.json()["attachments"][0]
        # Заявитель скачивает файл ответа по своему маршруту.
        download = await api_client.get(
            f"/api/tickets/{taken_ticket.id}/attachments/{attachment['id']}",
            headers=applicant_headers(employee),
        )
        assert download.status_code == 200
        assert download.content == PNG

    async def test_message_file_is_not_duplicated_in_ticket_attachments(
        self, api_client: AsyncClient, own_ticket, employee, storage
    ) -> None:
        posted = await post_message(
            api_client,
            f"/api/tickets/{own_ticket.id}/messages",
            applicant_headers(employee),
            "Файл только в переписке",
            ("chat.png", PNG, "image/png"),
        )
        assert posted.status_code == 201

        detail = await api_client.get(
            f"/api/tickets/{own_ticket.id}", headers=applicant_headers(employee)
        )
        body = detail.json()
        # Общий список вложений заявки не дублирует файл из пузыря сообщения.
        assert body["attachments"] == []
        assert [a["filename"] for a in body["messages"][0]["attachments"]] == ["chat.png"]

    async def test_json_contract_is_unchanged(
        self, api_client: AsyncClient, own_ticket, employee, mail_outbox: SimpleNamespace
    ) -> None:
        response = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages",
            headers=applicant_headers(employee),
            json={"body": "Просто текст"},
        )

        assert response.status_code == 201
        assert response.json()["attachments"] == []

    async def test_multipart_without_file_is_a_plain_message(
        self, api_client: AsyncClient, own_ticket, employee
    ) -> None:
        response = await post_message(
            api_client,
            f"/api/tickets/{own_ticket.id}/messages",
            applicant_headers(employee),
            "Форма без файла",
        )

        assert response.status_code == 201
        assert response.json()["attachments"] == []

    async def test_blank_body_is_422_in_both_formats(
        self, api_client: AsyncClient, own_ticket, employee
    ) -> None:
        headers = applicant_headers(employee)
        path = f"/api/tickets/{own_ticket.id}/messages"

        form = await post_message(api_client, path, headers, "   ")
        json_response = await api_client.post(path, headers=headers, json={"body": "  "})

        assert form.status_code == 422
        assert json_response.status_code == 422

    async def test_forbidden_mime_leaves_no_orphan(
        self, api_client: AsyncClient, own_ticket, employee, storage
    ) -> None:
        response = await post_message(
            api_client,
            f"/api/tickets/{own_ticket.id}/messages",
            applicant_headers(employee),
            "Попробуем exe",
            ("virus.png", b"MZ" + b"\x00" * 64, "application/x-msdownload"),
        )

        assert response.status_code == 415
        # Ни файла, ни каталога сообщения на диске остаться не должно.
        assert not any(item.is_file() for item in Path(storage.root).rglob("*"))

    async def test_attachment_reopens_closed_ticket(
        self, api_client: AsyncClient, ticket_factory, employee
    ) -> None:
        ticket = await ticket_factory(employee=employee, status=TicketStatus.CLOSED)

        response = await post_message(
            api_client,
            f"/api/tickets/{ticket.id}/messages",
            applicant_headers(employee),
            "Не помогло, вот новый лог",
            ("log.png", PNG, "image/png"),
        )
        assert response.status_code == 201

        # Карточка читается впервые: коллекции сообщений и вложений не загружены,
        # поэтому expire_all() не нужен (он бы оставил принципала «пыльным»).
        detail = await api_client.get(
            f"/api/tickets/{ticket.id}", headers=applicant_headers(employee)
        )
        body = detail.json()
        assert body["status"] == TicketStatus.IN_PROGRESS.value
        actions = [log["action"] for log in body["logs"]]
        # Порядок аудита прежний: REOPENED → MESSAGE_ADDED, файл — следом.
        assert actions.index(TicketAction.REOPENED.value) < actions.index(
            TicketAction.MESSAGE_ADDED.value
        )
        assert TicketAction.ATTACHMENT_ADDED.value in actions
        assert len(body["messages"][0]["attachments"]) == 1

    async def test_audit_records_the_attachment(
        self, api_client: AsyncClient, own_ticket, employee, session: AsyncSession
    ) -> None:
        response = await post_message(
            api_client,
            f"/api/tickets/{own_ticket.id}/messages",
            applicant_headers(employee),
            "Файл к сообщению",
            ("doc.png", PNG, "image/png"),
        )
        assert response.status_code == 201

        rows = await LogRepository(session).list_by_ticket(own_ticket.id)
        added = [row for row in rows if row.action is TicketAction.ATTACHMENT_ADDED]
        assert len(added) == 1
        assert added[0].details["message_id"] == response.json()["id"]
        assert added[0].actor_employee_id == employee.id

    async def test_foreign_engineer_still_forbidden(
        self, api_client: AsyncClient, taken_ticket, user_factory
    ) -> None:
        stranger = await user_factory(login="stranger-eng")

        response = await post_message(
            api_client,
            f"/api/workspace/tickets/{taken_ticket.id}/messages",
            staff_headers(stranger),
            "Чужая заявка",
            ("x.png", PNG, "image/png"),
        )

        assert response.status_code == 403
