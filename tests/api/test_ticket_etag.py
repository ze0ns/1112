"""ETag/304 на карточках заявок (P1, шаг 6).

Опрос каждые 5 секунд почти всегда получает тот же JSON. Контракт: сервер
всегда отдаёт ``ETag``, а при совпадении ``If-None-Match`` — пустой ``304``.
Любое изменение карточки (сообщение, статус, часы) обязано менять метку.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.api.etag import if_none_match_matches, payload_etag
from app.core.security import create_access_token
from app.infrastructure.db.models import TicketStatus
from app.services.auth import principal_for_employee, principal_for_user


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def _intercept_mail(mail_outbox):
    """Письма не уходят в боевую БД: задание перехватывается на границе очереди."""
    return mail_outbox


@pytest.fixture
def engineer_headers(engineer) -> dict[str, str]:
    return auth(create_access_token(principal_for_user(engineer)))


@pytest.fixture
def employee_headers(employee) -> dict[str, str]:
    return auth(create_access_token(principal_for_employee(employee)))


@pytest.fixture
async def owned_ticket(ticket_factory, employee, engineer):
    return await ticket_factory(
        employee=employee, assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
    )


class TestEtagHelpers:
    def test_etag_is_quoted_and_stable(self) -> None:
        first = payload_etag({"b": 1, "a": "текст"})
        second = payload_etag({"a": "текст", "b": 1})

        assert first == second
        assert first.startswith('"') and first.endswith('"')

    def test_etag_changes_with_payload(self) -> None:
        assert payload_etag({"a": 1}) != payload_etag({"a": 2})

    @pytest.mark.parametrize(
        "header",
        ['"abc"', 'W/"abc"', '"other", "abc"', ' "abc" , "other" ', "*", '"abc", W/"def"'],
    )
    def test_matching_headers(self, header: str) -> None:
        assert if_none_match_matches(header, '"abc"') is True

    @pytest.mark.parametrize("header", [None, "", '"other"', 'W/"other"', '"abc'])
    def test_non_matching_headers(self, header: str | None) -> None:
        assert if_none_match_matches(header, '"abc"') is False


class TestWorkspaceCard:
    async def test_first_response_carries_etag(
        self, api_client: AsyncClient, engineer_headers, owned_ticket
    ) -> None:
        response = await api_client.get(
            f"/api/workspace/tickets/{owned_ticket.id}", headers=engineer_headers
        )

        assert response.status_code == 200
        assert response.headers["etag"].startswith('"')
        assert response.headers["cache-control"] == "private, no-cache"
        assert response.json()["id"] == str(owned_ticket.id)

    async def test_repeated_request_is_304_without_body(
        self, api_client: AsyncClient, engineer_headers, owned_ticket
    ) -> None:
        path = f"/api/workspace/tickets/{owned_ticket.id}"
        first = await api_client.get(path, headers=engineer_headers)
        etag = first.headers["etag"]

        second = await api_client.get(path, headers={**engineer_headers, "If-None-Match": etag})

        assert second.status_code == 304
        assert second.content == b""
        assert second.headers["etag"] == etag

    async def test_weak_and_list_validators_are_accepted(
        self, api_client: AsyncClient, engineer_headers, owned_ticket
    ) -> None:
        path = f"/api/workspace/tickets/{owned_ticket.id}"
        etag = (await api_client.get(path, headers=engineer_headers)).headers["etag"]

        for value in (f"W/{etag}", f'"stale", {etag}', "*"):
            response = await api_client.get(
                path, headers={**engineer_headers, "If-None-Match": value}
            )
            assert response.status_code == 304, value

    async def test_stale_etag_gets_full_body(
        self, api_client: AsyncClient, engineer_headers, owned_ticket
    ) -> None:
        response = await api_client.get(
            f"/api/workspace/tickets/{owned_ticket.id}",
            headers={**engineer_headers, "If-None-Match": '"stale"'},
        )

        assert response.status_code == 200
        assert response.json()["id"] == str(owned_ticket.id)

    async def test_new_message_changes_etag(
        self, api_client: AsyncClient, engineer_headers, owned_ticket
    ) -> None:
        path = f"/api/workspace/tickets/{owned_ticket.id}"
        etag = (await api_client.get(path, headers=engineer_headers)).headers["etag"]

        posted = await api_client.post(
            f"{path}/messages", headers=engineer_headers, json={"body": "Проверьте почту"}
        )
        assert posted.status_code == 201

        again = await api_client.get(path, headers={**engineer_headers, "If-None-Match": etag})

        assert again.status_code == 200
        assert again.headers["etag"] != etag
        assert [item["body"] for item in again.json()["messages"]] == ["Проверьте почту"]

    async def test_status_change_changes_etag(
        self, api_client: AsyncClient, engineer_headers, owned_ticket
    ) -> None:
        path = f"/api/workspace/tickets/{owned_ticket.id}"
        etag = (await api_client.get(path, headers=engineer_headers)).headers["etag"]

        await api_client.post(f"{path}/waiting", headers=engineer_headers)
        again = await api_client.get(path, headers={**engineer_headers, "If-None-Match": etag})

        assert again.status_code == 200
        assert again.json()["status"] == "waiting"

    async def test_unknown_ticket_is_still_404(
        self, api_client: AsyncClient, engineer_headers, owned_ticket
    ) -> None:
        from uuid import uuid4

        response = await api_client.get(
            f"/api/workspace/tickets/{uuid4()}",
            headers={**engineer_headers, "If-None-Match": '"anything"'},
        )

        assert response.status_code == 404


class TestApplicantCard:
    async def test_repeated_request_is_304(
        self, api_client: AsyncClient, employee_headers, owned_ticket
    ) -> None:
        path = f"/api/tickets/{owned_ticket.id}"
        first = await api_client.get(path, headers=employee_headers)
        assert first.status_code == 200
        etag = first.headers["etag"]

        second = await api_client.get(path, headers={**employee_headers, "If-None-Match": etag})

        assert second.status_code == 304
        assert second.content == b""

    async def test_applicant_message_changes_etag(
        self, api_client: AsyncClient, employee_headers, owned_ticket
    ) -> None:
        path = f"/api/tickets/{owned_ticket.id}"
        etag = (await api_client.get(path, headers=employee_headers)).headers["etag"]

        await api_client.post(
            f"{path}/messages", headers=employee_headers, json={"body": "Дополнение"}
        )
        again = await api_client.get(path, headers={**employee_headers, "If-None-Match": etag})

        assert again.status_code == 200
        assert again.headers["etag"] != etag

    async def test_foreign_ticket_is_404_not_304(
        self, api_client: AsyncClient, ticket_factory, employee_factory, engineer
    ) -> None:
        stranger = await employee_factory(username="etag-stranger")
        ticket = await ticket_factory(employee=stranger, assignee_id=engineer.id)
        headers = auth(create_access_token(principal_for_employee(stranger)))
        own = await api_client.get(f"/api/tickets/{ticket.id}", headers=headers)

        intruder = await employee_factory(username="etag-intruder")
        response = await api_client.get(
            f"/api/tickets/{ticket.id}",
            headers={
                **auth(create_access_token(principal_for_employee(intruder))),
                "If-None-Match": own.headers["etag"],
            },
        )

        assert response.status_code == 404