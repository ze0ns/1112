"""Обратная связь со страницы справочника: заявка в общем конвейере Helpdesk.

Форма открыта всем, поэтому проверяются вещи, которые ломаются дорого:

* заявка создаётся от служебной учётки и видна инженеру в рабочем пуле;
* категория и служебный сотрудник создаются один раз, повторные отправки
  не плодят дубликаты;
* троттлинг отвечает 429 с ``Retry-After``, а не просто ошибкой;
* служебная учётка не появляется в публичном справочнике.
"""

from __future__ import annotations

from uuid import UUID

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.infrastructure.db.models import Category, Employee, Ticket, User
from app.services.auth import principal_for_user


def bearer(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_user(user))}"}


def feedback_payload(**overrides: object) -> dict:
    data: dict = {
        "name": "Пётр Петров",
        "contact": "+7 (495) 111-22-33",
        "message": "Добрый день! У Иванова Ивана устарел добавочный номер.",
    }
    data.update(overrides)
    return data


async def create_feedback(client: AsyncClient, **overrides: object):
    return await client.post("/api/phonebook/feedback", json=feedback_payload(**overrides))


class TestFeedbackContract:
    async def test_anonymous_can_submit(
        self, api_client: AsyncClient, mail_outbox: object
    ) -> None:
        response = await create_feedback(api_client)

        assert response.status_code == 201
        body = response.json()
        assert body["ticket_id"]
        assert isinstance(body["number"], int) and body["number"] >= 1

    async def test_message_is_required_and_meaningful(
        self, api_client: AsyncClient
    ) -> None:
        response = await create_feedback(api_client, message="коротко")

        assert response.status_code == 422

    async def test_ticket_lands_in_feedback_category(
        self, api_client: AsyncClient, session: AsyncSession, mail_outbox: object
    ) -> None:
        await create_feedback(api_client)

        category = await session.scalar(
            select(Category).where(Category.name == "Обратная связь")
        )
        employee = await session.scalar(
            select(Employee).where(Employee.username == "svc-feedback")
        )
        assert category is not None and category.is_active
        assert employee is not None and employee.is_active

    async def test_repeated_submissions_do_not_duplicate_service_data(
        self, api_client: AsyncClient, session: AsyncSession, mail_outbox: object
    ) -> None:
        for _ in range(2):
            assert (await create_feedback(api_client)).status_code == 201

        employees = (
            await session.scalars(select(Employee).where(Employee.username == "svc-feedback"))
        ).all()
        categories = (
            await session.scalars(select(Category).where(Category.name == "Обратная связь"))
        ).all()
        assert len(employees) == 1
        assert len(categories) == 1

    async def test_description_carries_message_and_contact(
        self, api_client: AsyncClient, session: AsyncSession, mail_outbox: object
    ) -> None:
        await create_feedback(api_client)

        from app.infrastructure.db.models import Ticket

        ticket = await session.scalar(select(Ticket).order_by(Ticket.created_at.desc()))
        assert ticket is not None
        assert "Иванова Ивана" in ticket.description
        assert "+7 (495) 111-22-33" in ticket.description
        assert "Пётр Петров" in ticket.description


    async def test_inactive_service_account_is_reactivated(
        self, api_client: AsyncClient, session: AsyncSession, mail_outbox: object
    ) -> None:
        """Служебную учётку отключил человек — форма обязана снова работать."""
        first = await create_feedback(api_client)
        assert first.status_code == 201

        employee = await session.scalar(
            select(Employee).where(Employee.username == "svc-feedback")
        )
        employee.is_active = False
        # Без commit: тест живёт во внешней транзакции conftest, а API-запрос
        # идёт через ту же сессию — автотлаш применит изменение.

        second = await create_feedback(api_client)

        assert second.status_code == 201
        employee = await session.scalar(
            select(Employee).where(Employee.username == "svc-feedback")
        )
        assert employee.is_active is True


class TestCardContext:
    """Кнопка «сообщить об ошибке» на карточке: инженер видит, о какой записи речь."""

    async def test_card_id_prefixes_the_description(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        employee_factory,
        mail_outbox: object,
    ) -> None:
        card = await employee_factory(
            username="card1",
            last_name="Иванова",
            first_name="Мария",
            department="Секретариат",
            organization="Альфа",
        )
        created = await create_feedback(api_client, card_id=str(card.id))
        assert created.status_code == 201

        ticket = await session.get(Ticket, created.json()["ticket_id"])
        assert ticket is not None
        assert "Карточка: Иванова Мария" in ticket.description
        assert "отдел: Секретариат" in ticket.description
        assert "организация: Альфа" in ticket.description

    async def test_card_without_department_uses_placeholders(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        employee_factory,
        mail_outbox: object,
    ) -> None:
        card = await employee_factory(username="card2", last_name="Свободов")
        created = await create_feedback(api_client, card_id=str(card.id))
        assert created.status_code == 201

        ticket = await session.get(Ticket, created.json()["ticket_id"])
        assert ticket is not None
        assert "отдел: Без отдела" in ticket.description
        assert "организация: Без организации" in ticket.description

    async def test_unknown_card_is_skipped_silently(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        mail_outbox: object,
    ) -> None:
        created = await create_feedback(api_client, card_id=str(UUID(int=1)))
        assert created.status_code == 201

        ticket = await session.get(Ticket, created.json()["ticket_id"])
        assert ticket is not None
        assert "Карточка:" not in ticket.description


class TestThrottle:
    async def test_fifth_submission_is_429_with_retry_after(
        self, api_client: AsyncClient, mail_outbox: object
    ) -> None:
        from app.services.phonebook_feedback import FEEDBACK_WINDOW_LIMIT

        for _ in range(FEEDBACK_WINDOW_LIMIT):
            assert (await create_feedback(api_client)).status_code == 201

        response = await create_feedback(api_client)

        assert response.status_code == 429
        assert response.json()["detail"]
        assert int(response.headers["Retry-After"]) > 0


class TestServiceAccountIsHidden:
    async def test_svc_feedback_is_absent_from_public_phonebook(
        self, api_client: AsyncClient, mail_outbox: object
    ) -> None:
        await create_feedback(api_client)

        entries = (await api_client.get("/api/phonebook/entries")).json()
        assert entries["total"] == 0

        unassigned = (
            await api_client.get("/api/phonebook/entries", params={"unassigned": "true"})
        ).json()
        assert unassigned["total"] == 0

    async def test_engineer_sees_feedback_in_workspace_pool(
        self, api_client: AsyncClient, engineer: User, mail_outbox: object
    ) -> None:
        created = (await create_feedback(api_client)).json()

        pool = await api_client.get(
            "/api/workspace/tickets", headers=bearer(engineer)
        )

        assert pool.status_code == 200
        ids = [item["id"] for item in pool.json()["items"]]
        assert created["ticket_id"] in ids


class TestPublicVisibility:
    async def test_regular_employees_stay_visible(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        person = await employee_factory(username="ivanov", department="ИТ")

        entries = (await api_client.get("/api/phonebook/entries")).json()

        assert entries["total"] == 1
        assert entries["items"][0]["id"] == str(person.id)
