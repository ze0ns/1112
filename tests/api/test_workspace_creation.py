"""Staff создаёт заявку от имени сотрудника (workspace).

Контракт шагов D1–D3: ``POST /api/workspace/tickets`` — форма идентична
заявителю, но аудит и вложение привязаны к пользователу staff (колонки
actor_*), ответ отдаётся через ``get_workspace``. ``GET /api/workspace/initiators``
— кандидаты из службы справочника: только активные сотрудники, без svc-аккаунтов.

Заявителя-маршрут ``POST /api/tickets`` здесь не трогается: его покрывает
test_e2e.py, regression-проверка — зелёный прогон всего набора.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.infrastructure.db.models import (
    TicketAction,
    TicketAttachment,
    TicketLog,
)
from app.services.auth import principal_for_employee, principal_for_user

PNG = b"\x89PNG\r\n\x1a\n" + b"ws-payload" * 32


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def engineer_headers(engineer):
    """JWT инженера из fixture: токен валиден, запись перечитывается из БД."""
    return auth(create_access_token(principal_for_user(engineer)))


async def create_on_behalf(
    api_client: AsyncClient,
    headers: dict[str, str],
    employee_id: UUID,
    category_id: UUID,
    subject: str = "Не работает Wi-Fi",
    description: str = "Клиенты жалуются на потерю соединения.",
    attachment: tuple | None = None,
) -> int:
    data = {
        "employee_id": str(employee_id),
        "subject": subject,
        "description": description,
        "category_id": str(category_id),
    }
    kwargs = {"files": {"attachment": attachment}} if attachment is not None else {}
    response = await api_client.post("/api/workspace/tickets", headers=headers, data=data, **kwargs)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_engineer_creates_ticket_on_behalf(
    api_client: AsyncClient,
    session: AsyncSession,
    engineer,
    engineer_headers: dict[str, str],
    employee_factory,
    category_factory,
    mail_outbox,
) -> None:
    initiator = await employee_factory(
        username="ws-initiator", first_name="Мария", last_name="Морозова"
    )
    category = await category_factory(name="WS: сеть")

    body = await create_on_behalf(
        api_client,
        engineer_headers,
        initiator.id,
        category.id,
        attachment=("wifi.png", PNG, "image/png"),
    )
    ticket_id = body["id"]

    # Ответ через get_workspace: данные инициатора, человекочитаемый номер.
    assert body["status"] == "new"
    assert isinstance(body["number"], int) and body["number"] > 0
    assert body["employee"]["username"] == initiator.username
    assert body["description"] == "Клиенты жалуются на потерю соединения."

    # Аудит: CREATED + ATTACHMENT_ADDED, staff-текст, вложение в ответе.
    logs = body["logs"]
    assert [log["action"] for log in logs] == [
        TicketAction.CREATED.value,
        TicketAction.ATTACHMENT_ADDED.value,
    ]
    assert logs[0]["text"] == f"Заявка создана ИТ-отделом от имени {initiator.username}"
    assert body["attachments"][0]["filename"] == "wifi.png"

    # D2: колонки actor — инженер в user-колонке, employee-колонка пуста.
    log_query = select(TicketLog).where(TicketLog.ticket_id == ticket_id)
    log_rows = (await session.scalars(log_query)).all()
    assert len(log_rows) == 2
    for row in log_rows:
        assert row.actor_user_id == engineer.id
        assert row.actor_employee_id is None

    # D5: вложение привязано к пользователю, а не к сотруднику.
    attachment_query = select(TicketAttachment).where(TicketAttachment.ticket_id == ticket_id)
    attachments = (await session.scalars(attachment_query)).all()
    assert len(attachments) == 1
    assert attachments[0].uploaded_by_user_id == engineer.id
    assert attachments[0].uploaded_by_employee_id is None

    # Письмо о новой заявке поставлено после коммита.
    assert mail_outbox.created == [(ticket_id,)]


@pytest.mark.asyncio
async def test_pool_shows_new_ticket_with_initiator(
    api_client: AsyncClient,
    engineer_headers: dict[str, str],
    employee_factory,
    category_factory,
    mail_outbox,
) -> None:
    initiator = await employee_factory(username="ws-pool", first_name="Олег", last_name="Крылов")
    category = await category_factory(name="WS: пул")

    # Без файла: пустое поле формы не ломает создание.
    body = await create_on_behalf(api_client, engineer_headers, initiator.id, category.id)
    assert body["attachments"] == []

    pool = await api_client.get("/api/workspace/tickets", headers=engineer_headers)
    assert pool.status_code == 200
    items = pool.json()["items"]
    assert pool.json()["total"] == 1
    assert items[0]["id"] == body["id"]
    assert items[0]["employee"]["username"] == initiator.username


@pytest.mark.asyncio
async def test_applicant_cannot_create_or_list_initiators(
    api_client: AsyncClient,
    employee_factory,
    category_factory,
) -> None:
    applicant = await employee_factory(username="ws-applicant")
    category = await category_factory(name="WS: доступ")
    headers = auth(create_access_token(principal_for_employee(applicant)))

    response = await api_client.post(
        "/api/workspace/tickets",
        headers=headers,
        data={
            "employee_id": str(applicant.id),
            "subject": "Своя заявка",
            "description": "Заявителю в workspace не положено",
            "category_id": str(category.id),
        },
    )
    assert response.status_code == 403

    initiators = await api_client.get("/api/workspace/initiators", headers=headers)
    assert initiators.status_code == 403


@pytest.mark.asyncio
async def test_invalid_employee_id_is_422(
    api_client: AsyncClient,
    engineer_headers: dict[str, str],
    category_factory,
) -> None:
    category = await category_factory(name="WS: валидация")

    response = await api_client.post(
        "/api/workspace/tickets",
        headers=engineer_headers,
        data={
            "employee_id": "not-a-uuid",
            "subject": "Невалидный инициатор",
            "description": "Строка вместо UUID",
            "category_id": str(category.id),
        },
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_unknown_employee_is_404(
    api_client: AsyncClient,
    engineer_headers: dict[str, str],
    category_factory,
) -> None:
    category = await category_factory(name="WS: 404")

    response = await api_client.post(
        "/api/workspace/tickets",
        headers=engineer_headers,
        data={
            "employee_id": str(uuid4()),
            "subject": "Неизвестный сотрудник",
            "description": "UUID существует не в БД",
            "category_id": str(category.id),
        },
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_inactive_initiator_is_403(
    api_client: AsyncClient,
    engineer_headers: dict[str, str],
    employee_factory,
    category_factory,
) -> None:
    initiator = await employee_factory(username="ws-inactive", is_active=False)
    category = await category_factory(name="WS: 403")

    response = await api_client.post(
        "/api/workspace/tickets",
        headers=engineer_headers,
        data={
            "employee_id": str(initiator.id),
            "subject": "Отключённый сотрудник",
            "description": "Заявка от имени неактивной записи",
            "category_id": str(category.id),
        },
    )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_blank_subject_is_422(
    api_client: AsyncClient,
    engineer_headers: dict[str, str],
    employee_factory,
    category_factory,
) -> None:
    initiator = await employee_factory(username="ws-blank")
    category = await category_factory(name="WS: пустая тема")

    response = await api_client.post(
        "/api/workspace/tickets",
        headers=engineer_headers,
        data={
            "employee_id": str(initiator.id),
            "subject": "   ",
            "description": "Тема из пробелов отклоняется схемой TicketCreate",
            "category_id": str(category.id),
        },
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_initiators_lists_active_employees_only(
    api_client: AsyncClient,
    engineer_headers: dict[str, str],
    employee_factory,
) -> None:
    active = await employee_factory(username="ws-active", first_name="Анна", last_name="Смирнова")
    inactive = await employee_factory(username="ws-off", is_active=False)
    service = await employee_factory(username="svc-feedback", is_active=True)

    response = await api_client.get("/api/workspace/initiators", headers=engineer_headers)
    assert response.status_code == 200
    items = response.json()
    usernames = [item["username"] for item in items]
    assert active.username in usernames
    assert inactive.username not in usernames
    assert service.username not in usernames

    # Контракт EmployeeShort: пять полей плюс computed display_name.
    active_item = next(item for item in items if item["username"] == active.username)
    assert set(active_item) == {
        "id",
        "username",
        "first_name",
        "last_name",
        "middle_name",
        "display_name",
    }
    assert active_item["display_name"] == "Смирнова Анна"


@pytest.mark.asyncio
async def test_initiators_filter_by_query(
    api_client: AsyncClient,
    engineer_headers: dict[str, str],
    employee_factory,
) -> None:
    await employee_factory(username="ws-filter-a", first_name="Гриша", last_name="Гречнев")
    await employee_factory(username="ws-filter-b", first_name="Дима", last_name="Козлов")

    response = await api_client.get(
        "/api/workspace/initiators", headers=engineer_headers, params={"q": "Гриша"}
    )
    assert response.status_code == 200
    assert [item["username"] for item in response.json()] == ["ws-filter-a"]


@pytest.mark.asyncio
async def test_initiators_by_employee_id_returns_that_card(
    api_client: AsyncClient,
    engineer_headers: dict[str, str],
    employee_factory,
) -> None:
    """Прямая ссылка из справочника: карточка по ``id``, а не первый тёзка."""
    first = await employee_factory(username="twin1", first_name="Иван", last_name="Иванов")
    await employee_factory(username="twin2", first_name="Иван", last_name="Иванов")

    response = await api_client.get(
        "/api/workspace/initiators",
        headers=engineer_headers,
        params={"employee_id": str(first.id)},
    )

    assert response.status_code == 200
    items = response.json()
    assert [item["username"] for item in items] == ["twin1"]
    assert items[0]["id"] == str(first.id)
    assert items[0]["display_name"] == "Иванов Иван"


@pytest.mark.asyncio
async def test_initiators_by_employee_id_ignores_unavailable_people(
    api_client: AsyncClient,
    engineer_headers: dict[str, str],
    employee_factory,
) -> None:
    """Скрытая карточка и служебная учётка не становятся инициаторами по ссылке."""
    inactive = await employee_factory(username="ws-twin-off", is_active=False)
    service = await employee_factory(username="svc-linked")

    for employee in (inactive, service):
        response = await api_client.get(
            "/api/workspace/initiators",
            headers=engineer_headers,
            params={"employee_id": str(employee.id)},
        )
        assert response.status_code == 200
        assert response.json() == []


@pytest.mark.asyncio
async def test_initiators_by_unknown_employee_id_is_empty_list(
    api_client: AsyncClient, engineer_headers: dict[str, str]
) -> None:
    response = await api_client.get(
        "/api/workspace/initiators",
        headers=engineer_headers,
        params={"employee_id": str(uuid4())},
    )

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.asyncio
async def test_initiators_by_employee_id_requires_staff(
    api_client: AsyncClient, employee
) -> None:
    """Заявитель не пользуется формой staff — и не получает чужие карточки."""
    response = await api_client.get(
        "/api/workspace/initiators",
        headers=auth(create_access_token(principal_for_employee(employee))),
        params={"employee_id": str(employee.id)},
    )

    assert response.status_code == 403
