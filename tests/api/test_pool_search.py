"""Поиск и фильтры пула заявок (шаг 3 плана улучшений).

Инженер ищет «№128», «принтер» или «Иванова» — раньше для этого приходилось
листать страницы глазами. Здесь фиксируются контракты поиска, фильтров и
сортировки, а также то, что старые параметры не сломаны.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.core.security import create_access_token
from app.infrastructure.db.models import TicketStatus
from app.services.auth import principal_for_employee, principal_for_user


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def engineer_headers(engineer) -> dict[str, str]:
    return auth(create_access_token(principal_for_user(engineer)))


async def numbers(client: AsyncClient, headers: dict[str, str], query: str) -> list[int]:
    response = await client.get(f"/api/workspace/tickets?{query}", headers=headers)
    assert response.status_code == 200, response.text
    return [item["number"] for item in response.json()["items"]]


class TestPoolSearch:
    async def test_search_by_number_with_and_without_prefix(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee
    ) -> None:
        wanted = await ticket_factory(employee=employee, subject="Принтер")
        await ticket_factory(employee=employee, subject="Другая тема")

        plain = await numbers(api_client, engineer_headers, f"q={wanted.number}")
        prefixed = await numbers(api_client, engineer_headers, f"q=№{wanted.number}")

        assert plain == [wanted.number]
        assert prefixed == [wanted.number]

    async def test_search_by_subject(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee
    ) -> None:
        wanted = await ticket_factory(employee=employee, subject="Не печатает принтер на 3 этаже")
        await ticket_factory(employee=employee, subject="Забыл пароль от почты")

        found = await numbers(api_client, engineer_headers, "q=принтер")

        assert found == [wanted.number]

    async def test_search_by_applicant_name_and_login(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee_factory
    ) -> None:
        person = await employee_factory(
            username="petrov", first_name="Пётр", last_name="Петров"
        )
        other = await employee_factory(username="sidorov", first_name="Сидор", last_name="Сидоров")
        wanted = await ticket_factory(employee=person, subject="Тема раз")
        await ticket_factory(employee=other, subject="Тема два")

        by_name = await numbers(api_client, engineer_headers, "q=Петров")
        by_login = await numbers(api_client, engineer_headers, "q=petrov")

        assert by_name == [wanted.number]
        assert by_login == [wanted.number]

    async def test_search_tolerates_wrong_keyboard_layout(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee_factory
    ) -> None:
        person = await employee_factory(username="petrov", first_name="Пётр", last_name="Петров")
        wanted = await ticket_factory(employee=person)

        # «gtnhjd» — это «петров», набранное латиницей на русской раскладке.
        found = await numbers(api_client, engineer_headers, "q=gtnhjd")

        assert found == [wanted.number]

    async def test_wildcards_are_escaped(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee
    ) -> None:
        await ticket_factory(employee=employee, subject="Обычная тема")

        response = await api_client.get("/api/workspace/tickets?q=%25", headers=engineer_headers)

        assert response.status_code == 200
        # «%» не должен превращаться в «показать всё».
        assert response.json()["items"] == []

    async def test_search_combines_with_status(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee
    ) -> None:
        closed = await ticket_factory(
            employee=employee, subject="Принтер закрыт", status=TicketStatus.CLOSED
        )
        await ticket_factory(employee=employee, subject="Принтер новый")

        found = await numbers(api_client, engineer_headers, "q=Принтер&status=closed")

        assert found == [closed.number]

    async def test_blank_query_is_ignored(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee
    ) -> None:
        await ticket_factory(employee=employee)

        found = await numbers(api_client, engineer_headers, "q=%20%20")

        assert len(found) == 1


class TestPoolFilters:
    async def test_category_filter(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee, category_factory
    ) -> None:
        network = await category_factory(name="Сеть")
        hardware = await category_factory(name="Железо")
        wanted = await ticket_factory(employee=employee, category=network)
        await ticket_factory(employee=employee, category=hardware)

        found = await numbers(api_client, engineer_headers, f"category_id={network.id}")

        assert found == [wanted.number]

    async def test_assignee_filter_and_precedence_over_mine(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee, engineer,
        user_factory,
    ) -> None:
        colleague = await user_factory(login="colleague")
        mine = await ticket_factory(
            employee=employee, status=TicketStatus.IN_PROGRESS, assignee_id=engineer.id
        )
        theirs = await ticket_factory(
            employee=employee, status=TicketStatus.IN_PROGRESS, assignee_id=colleague.id
        )

        by_id = await numbers(api_client, engineer_headers, f"assignee_id={colleague.id}")
        # Явный исполнитель важнее флага mine: ссылка на чужую очередь честная.
        both = await numbers(
            api_client, engineer_headers, f"assignee_id={colleague.id}&mine=true"
        )
        own = await numbers(api_client, engineer_headers, "mine=true")

        assert by_id == [theirs.number]
        assert both == [theirs.number]
        assert own == [mine.number]

    async def test_unassigned_filter_still_works(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee, engineer
    ) -> None:
        free = await ticket_factory(employee=employee)
        await ticket_factory(
            employee=employee, status=TicketStatus.IN_PROGRESS, assignee_id=engineer.id
        )

        found = await numbers(api_client, engineer_headers, "unassigned=true")

        assert found == [free.number]

    async def test_sort_oldest_first(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee, session
    ) -> None:
        from datetime import UTC, datetime, timedelta

        first = await ticket_factory(employee=employee, subject="Первая")
        second = await ticket_factory(employee=employee, subject="Вторая")
        # created_at — это now() транзакции: без явных значений обе заявки
        # получили бы одинаковое время, и порядок решал бы случайный UUID.
        first.created_at = datetime.now(UTC) - timedelta(hours=1)
        await session.flush()

        newest = await numbers(api_client, engineer_headers, "sort=created_desc")
        oldest = await numbers(api_client, engineer_headers, "sort=created_asc")

        assert newest[0] == second.number
        assert oldest[0] == first.number

    async def test_sort_by_update(
        self, api_client: AsyncClient, engineer_headers, ticket_factory, employee, session
    ) -> None:
        from datetime import UTC, datetime, timedelta

        older = await ticket_factory(employee=employee, subject="Давно обновлена")
        newer = await ticket_factory(employee=employee, subject="Недавно обновлена")
        older.updated_at = datetime.now(UTC) - timedelta(days=2)
        await session.flush()

        found = await numbers(api_client, engineer_headers, "sort=updated_desc")

        assert found[0] == newer.number

    async def test_unknown_sort_is_422(
        self, api_client: AsyncClient, engineer_headers
    ) -> None:
        response = await api_client.get(
            "/api/workspace/tickets?sort=random", headers=engineer_headers
        )

        assert response.status_code == 422

    async def test_overlong_query_is_422(
        self, api_client: AsyncClient, engineer_headers
    ) -> None:
        response = await api_client.get(
            "/api/workspace/tickets?q=" + "я" * 101, headers=engineer_headers
        )

        assert response.status_code == 422

    async def test_applicant_cannot_use_the_pool(
        self, api_client: AsyncClient, employee
    ) -> None:
        response = await api_client.get(
            "/api/workspace/tickets?q=принтер",
            headers=auth(create_access_token(principal_for_employee(employee))),
        )

        assert response.status_code == 403
