"""End-to-end: один пользовательский сценарий через реальный ``create_app()``.

Проверяется вся цепочка, которую видит человек: SSO-вход заявителя, заявка с
файлом, вход инженера, общий пул, взятие в работу, ответ, закрытие и реанимация
сообщением заявителя. Отдельно фиксируются записи аудита и поставленные в
очередь письма.

Почему сценарные ожидания проверяются на финальной карточке: сервисы работают
в одной тестовой транзакции, поэтому объект тикета живёт в identity map между
запросами. ``session.expire_all()`` перед чтением даёт API загрузить историю
заново — так тест проверяет ответ, а не закэшированные коллекции.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import hash_password
from app.infrastructure.db.models import (
    Employee,
    TicketAction,
    TicketStatus,
    User,
    UserRole,
)

PASSWORD = "e2e-engineer-pass"
PNG = b"\x89PNG\r\n\x1a\n" + b"e2e-payload" * 32


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def sso_login(client: AsyncClient, employee: Employee) -> str:
    response = await client.get("/api/auth/sso", headers={settings.sso_header: employee.username})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


async def local_login(client: AsyncClient, user: User) -> str:
    response = await client.post(
        "/api/auth/login",
        data={"username": user.login, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def actions(detail: dict) -> list[str]:
    return [log["action"] for log in detail["logs"]]


@pytest.mark.asyncio
async def test_complete_helpdesk_scenario(
    api_client: AsyncClient,
    session: AsyncSession,
    employee_factory,
    user_factory,
    category_factory,
    mail_outbox: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Окружение не должно зависеть от .env разработчика: SSO разрешён вне
    # production, а общий секрет прокси в тесте не задан.
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "sso_shared_secret", None)

    applicant = await employee_factory(
        username="e2e-applicant",
        first_name="Пётр",
        last_name="Петров",
        email="petrov@corp.local",
    )
    engineer = await user_factory(
        login="e2e-engineer",
        full_name="Инженер Поддержки",
        hashed_password=hash_password(PASSWORD),
        role=UserRole.ENGINEER,
    )
    category = await category_factory(name="E2E: оборудование")

    # 1. Заявитель входит через SSO и видит свою роль.
    employee_token = await sso_login(api_client, applicant)
    headers_employee = auth(employee_token)

    me = await api_client.get("/api/auth/me", headers=headers_employee)
    assert me.status_code == 200
    assert me.json() == {
        "id": str(applicant.id),
        "kind": "employee",
        "role": "employee",
        "name": "Петров Пётр",
        # Конвертер PDF выдаётся адресно — по умолчанию его нет.
        "can_convert_pdf": False,
    }

    # 2. Создание заявки с вложением: файл сохраняется, аудит пишется сразу.
    created = await api_client.post(
        "/api/tickets",
        headers=headers_employee,
        data={
            "subject": "Не включается монитор",
            "description": "Индикатор питания не горит, кабель проверен.",
            "category_id": str(category.id),
        },
        files={"attachment": ("screen.png", PNG, "image/png")},
    )
    assert created.status_code == 201, created.text
    ticket = created.json()
    ticket_id = ticket["id"]
    assert ticket["status"] == TicketStatus.NEW.value
    assert ticket["category"]["id"] == str(category.id)
    assert ticket["employee"]["username"] == applicant.username
    assert ticket["assignee"] is None
    assert actions(ticket) == [
        TicketAction.CREATED.value,
        TicketAction.ATTACHMENT_ADDED.value,
    ]

    attachment = ticket["attachments"][0]
    assert attachment["filename"] == "screen.png"
    assert attachment["content_type"] == "image/png"
    assert attachment["size_bytes"] == len(PNG)
    assert mail_outbox.created == [(ticket_id,)]

    # 3. Вложение скачивается владельцем байт-в-байт.
    download = await api_client.get(
        f"/api/tickets/{ticket_id}/attachments/{attachment['id']}",
        headers=headers_employee,
    )
    assert download.status_code == 200
    assert download.content == PNG
    assert download.headers["content-type"].startswith("image/png")

    # 4. Заявка видна в истории заявителя.
    mine = await api_client.get("/api/tickets/my", headers=headers_employee)
    assert mine.status_code == 200
    assert mine.json()["total"] == 1
    assert mine.json()["items"][0]["id"] == ticket_id

    # 5. Инженер входит локально и видит заявку в общем пуле.
    staff_token = await local_login(api_client, engineer)
    headers_staff = auth(staff_token)

    staff_me = await api_client.get("/api/auth/me", headers=headers_staff)
    assert staff_me.status_code == 200
    assert staff_me.json()["kind"] == "user"
    assert staff_me.json()["role"] == UserRole.ENGINEER.value

    pool = await api_client.get("/api/workspace/tickets", headers=headers_staff)
    assert pool.status_code == 200
    assert pool.json()["total"] == 1
    assert pool.json()["items"][0]["id"] == ticket_id

    # 6. Взятие в работу: статус, исполнитель и письмо о смене статуса.
    taken = await api_client.post(f"/api/workspace/tickets/{ticket_id}/take", headers=headers_staff)
    assert taken.status_code == 200, taken.text
    taken_body = taken.json()
    assert taken_body["status"] == TicketStatus.IN_PROGRESS.value
    assert taken_body["assignee"]["login"] == engineer.login
    assert taken_body["closed_at"] is None
    assert mail_outbox.status[-1] == (
        ticket_id,
        TicketStatus.NEW.value,
        TicketStatus.IN_PROGRESS.value,
    )

    # 7. Ответ инженера: автор — локальная учётная запись, письмо поставлено.
    answer_text = "Замена кабеля питания, выезжаю."
    answer = await api_client.post(
        f"/api/workspace/tickets/{ticket_id}/messages",
        headers=headers_staff,
        json={"body": answer_text},
    )
    assert answer.status_code == 201, answer.text
    answer_body = answer.json()
    assert answer_body["author_kind"] == "user"
    assert answer_body["author_name"] == engineer.full_name
    assert answer_body["body"] == answer_text
    assert mail_outbox.message[-1] == (ticket_id, answer_body["id"])

    session.expire_all()
    after_answer = await api_client.get(f"/api/tickets/{ticket_id}", headers=headers_employee)
    assert after_answer.status_code == 200
    assert after_answer.json()["status"] == TicketStatus.IN_PROGRESS.value
    assert [message["body"] for message in after_answer.json()["messages"]] == [answer_text]

    # 8. Закрытие: только исполнитель, фиксируется closed_at и письмо.
    closed = await api_client.post(
        f"/api/workspace/tickets/{ticket_id}/close", headers=headers_staff
    )
    assert closed.status_code == 200, closed.text
    closed_body = closed.json()
    assert closed_body["status"] == TicketStatus.CLOSED.value
    assert closed_body["closed_at"] is not None
    assert mail_outbox.status[-1] == (
        ticket_id,
        TicketStatus.IN_PROGRESS.value,
        TicketStatus.CLOSED.value,
    )

    # 9. Заявитель реанимирует заявку сообщением: closed -> in_progress,
    #    closed_at очищается, в аудите сначала REOPENED, затем MESSAGE_ADDED.
    reopen_text = "Проблема вернулась после замены кабеля."
    reopened = await api_client.post(
        f"/api/tickets/{ticket_id}/messages",
        headers=headers_employee,
        json={"body": reopen_text},
    )
    assert reopened.status_code == 201, reopened.text
    reopened_body = reopened.json()
    assert reopened_body["author_kind"] == "employee"
    assert reopened_body["author_name"] == "Петров Пётр"
    assert reopened_body["body"] == reopen_text
    assert mail_outbox.message[-1] == (ticket_id, reopened_body["id"])

    session.expire_all()
    final = await api_client.get(f"/api/tickets/{ticket_id}", headers=headers_employee)
    assert final.status_code == 200, final.text
    final_body = final.json()

    assert final_body["status"] == TicketStatus.IN_PROGRESS.value
    assert final_body["closed_at"] is None
    assert final_body["assignee"]["login"] == engineer.login
    assert [message["body"] for message in final_body["messages"]] == [
        answer_text,
        reopen_text,
    ]
    assert actions(final_body) == [
        TicketAction.CREATED.value,
        TicketAction.ATTACHMENT_ADDED.value,
        TicketAction.ASSIGNED.value,
        TicketAction.STATUS_CHANGED.value,
        TicketAction.MESSAGE_ADDED.value,
        TicketAction.STATUS_CHANGED.value,
        TicketAction.REOPENED.value,
        TicketAction.MESSAGE_ADDED.value,
    ]
    assert "возвращён в работу" in final_body["logs"][-2]["text"]

    # 10. Поставленные письма: создание, ответ инженера, две смены статуса,
    #     сообщение заявителя. Ни одно задание не ушло в реальную БД/SMTP.
    assert len(mail_outbox.created) == 1
    assert len(mail_outbox.status) == 2
    assert len(mail_outbox.message) == 2
