"""Идемпотентность отправки сообщений: ``Idempotency-Key`` от начала до конца.

Контракт: клиент шлёт UUID-ключ на попытку отправки; повтор с тем же ключом
(ретрай после таймаута, двойной клик) возвращает уже созданное сообщение, а не
создаёт дубль — и не шлёт повторное уведомление. Ключ уникален в паре с
принципалом: один и тот же UUID у двух сотрудников не конфликтует.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.infrastructure.db.models import MessageIdempotencyKey, TicketMessage, TicketStatus
from app.infrastructure.repositories.idempotency import (
    IDEMPOTENCY_TTL,
    MessageIdempotencyRepository,
)
from app.services.auth import principal_for_employee, principal_for_user

KEY = "3f1a2b4c-5d6e-7f80-91a2-b3c4d5e6f708"
OTHER_KEY = "a1b2c3d4-e5f6-4789-8abc-def012345678"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def applicant_headers(employee) -> dict[str, str]:
    return auth(create_access_token(principal_for_employee(employee)))


def staff_headers(user) -> dict[str, str]:
    return auth(create_access_token(principal_for_user(user)))


@pytest.fixture(autouse=True)
def _no_real_notifications(mail_outbox: SimpleNamespace) -> SimpleNamespace:
    """Письма не уходят в прод: фоновая задача открыла бы свою сессию на боевом движке."""
    return mail_outbox


@pytest.fixture
async def own_ticket(ticket_factory, employee):
    return await ticket_factory(employee=employee, subject="Принтер молчит")


@pytest.fixture
async def second_ticket(ticket_factory, employee):
    return await ticket_factory(employee=employee, subject="Мышь не двигается")


@pytest.fixture
async def taken_ticket(ticket_factory, employee, engineer):
    return await ticket_factory(
        employee=employee,
        status=TicketStatus.IN_PROGRESS,
        assignee_id=engineer.id,
    )


async def message_count(session: AsyncSession, ticket_id) -> int:
    return int(
        await session.scalar(
            select(func.count()).select_from(TicketMessage).where(
                TicketMessage.ticket_id == ticket_id
            )
        )
    )


class TestApplicantMessageIdempotency:
    async def test_retry_with_same_key_returns_the_same_message(
        self,
        api_client: AsyncClient,
        own_ticket,
        employee,
        session: AsyncSession,
        mail_outbox: SimpleNamespace,
    ) -> None:
        headers = {**applicant_headers(employee), "Idempotency-Key": KEY}
        first = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages", headers=headers, data={"body": "Первый"}
        )
        assert first.status_code == 201

        second = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages", headers=headers, data={"body": "Первый"}
        )
        assert second.status_code == 201
        assert second.json() == first.json()
        assert second.json()["id"] == first.json()["id"]

        assert await message_count(session, own_ticket.id) == 1
        # Повтор не должен порождать второе уведомление о том же сообщении.
        assert len(mail_outbox.message) == 1

    async def test_different_keys_create_separate_messages(
        self, api_client: AsyncClient, own_ticket, employee, session: AsyncSession
    ) -> None:
        first = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages",
            headers={**applicant_headers(employee), "Idempotency-Key": KEY},
            data={"body": "Первый"},
        )
        second = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages",
            headers={**applicant_headers(employee), "Idempotency-Key": OTHER_KEY},
            data={"body": "Второй"},
        )
        assert first.json()["id"] != second.json()["id"]
        assert await message_count(session, own_ticket.id) == 2

    async def test_without_key_behavior_is_unchanged(
        self, api_client: AsyncClient, own_ticket, employee, session: AsyncSession
    ) -> None:
        for _ in range(2):
            resp = await api_client.post(
                f"/api/tickets/{own_ticket.id}/messages",
                headers=applicant_headers(employee),
                data={"body": "Без ключа"},
            )
            assert resp.status_code == 201
        assert await message_count(session, own_ticket.id) == 2

    async def test_same_key_on_another_ticket_is_a_conflict(
        self, api_client: AsyncClient, own_ticket, second_ticket, employee
    ) -> None:
        first = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages",
            headers={**applicant_headers(employee), "Idempotency-Key": KEY},
            data={"body": "Первый"},
        )
        assert first.status_code == 201

        reuse = await api_client.post(
            f"/api/tickets/{second_ticket.id}/messages",
            headers={**applicant_headers(employee), "Idempotency-Key": KEY},
            data={"body": "Другая заявка"},
        )
        assert reuse.status_code == 409
        assert reuse.json()["detail"]

    async def test_two_principals_do_not_collide_on_one_key(
        self, api_client: AsyncClient, taken_ticket, employee, engineer
    ) -> None:
        # Ключ привязан к принципалу: одинаковый UUID у инженера и заявителя не конфликтует.
        mine = await api_client.post(
            f"/api/tickets/{taken_ticket.id}/messages",
            headers={**applicant_headers(employee), "Idempotency-Key": KEY},
            data={"body": "От заявителя"},
        )
        theirs = await api_client.post(
            f"/api/workspace/tickets/{taken_ticket.id}/messages",
            headers={**staff_headers(engineer), "Idempotency-Key": KEY},
            data={"body": "От инженера"},
        )
        assert mine.status_code == 201
        assert theirs.status_code == 201
        assert mine.json()["id"] != theirs.json()["id"]


class TestStaffMessageIdempotency:
    async def test_workspace_retry_returns_the_same_message(
        self,
        api_client: AsyncClient,
        taken_ticket,
        engineer,
        session: AsyncSession,
        mail_outbox: SimpleNamespace,
    ) -> None:
        headers = {**staff_headers(engineer), "Idempotency-Key": KEY}
        first = await api_client.post(
            f"/api/workspace/tickets/{taken_ticket.id}/messages",
            headers=headers,
            data={"body": "Ответ"},
        )
        assert first.status_code == 201

        second = await api_client.post(
            f"/api/workspace/tickets/{taken_ticket.id}/messages",
            headers=headers,
            data={"body": "Ответ"},
        )
        assert second.status_code == 201
        assert second.json()["id"] == first.json()["id"]
        assert await message_count(session, taken_ticket.id) == 1
        assert len(mail_outbox.message) == 1


class TestIdempotencyEdgeCases:
    async def test_deleted_message_frees_the_key_for_reuse(
        self,
        api_client: AsyncClient,
        own_ticket,
        employee,
        session: AsyncSession,
    ) -> None:
        headers = {**applicant_headers(employee), "Idempotency-Key": KEY}
        first = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages", headers=headers, data={"body": "Первый"}
        )
        assert first.status_code == 201

        # Сообщение удалено (FK ``message_id`` → SET NULL): повтор с тем же
        # ключом переиспользует строку, а не падает на unique-ограничении.
        message = await session.get(TicketMessage, UUID(first.json()["id"]))
        assert message is not None
        await session.delete(message)
        await session.flush()

        again = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages", headers=headers, data={"body": "Первый"}
        )
        assert again.status_code == 201
        assert again.json()["id"] != first.json()["id"]

    async def test_overlong_key_is_ignored_not_rejected(
        self, api_client: AsyncClient, own_ticket, employee, session: AsyncSession
    ) -> None:
        # Ключ длиннее колонки String(64) игнорируется middleware: запрос
        # выполняется как обычно (без дедупликации), а не падает на constraint-е.
        long_key = "x" * 65
        headers = {**applicant_headers(employee), "Idempotency-Key": long_key}
        first = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages", headers=headers, data={"body": "Первый"}
        )
        second = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages", headers=headers, data={"body": "Первый"}
        )
        assert first.status_code == second.status_code == 201
        assert first.json()["id"] != second.json()["id"]

    async def test_key_row_is_recorded_with_the_message(
        self, api_client: AsyncClient, own_ticket, employee, session: AsyncSession
    ) -> None:
        resp = await api_client.post(
            f"/api/tickets/{own_ticket.id}/messages",
            headers={**applicant_headers(employee), "Idempotency-Key": KEY},
            data={"body": "Первый"},
        )
        row = await session.scalar(
            select(MessageIdempotencyKey).where(MessageIdempotencyKey.idempotency_key == KEY)
        )
        assert row is not None
        assert row.principal_kind == "employee"
        assert row.principal_id == employee.id
        assert row.ticket_id == own_ticket.id
        assert str(row.message_id) == resp.json()["id"]


class TestIdempotencyRepository:
    async def test_purge_expired_removes_only_old_rows(
        self, session: AsyncSession, ticket_factory, employee
    ) -> None:
        repo = MessageIdempotencyRepository(session)
        ticket = await ticket_factory(employee=employee)
        stale = MessageIdempotencyKey(
            principal_kind="user",
            principal_id=uuid4(),
            idempotency_key="stale-key",
            ticket_id=ticket.id,
            message_id=None,
            created_at=datetime.now(UTC) - IDEMPOTENCY_TTL - timedelta(minutes=1),
        )
        fresh = MessageIdempotencyKey(
            principal_kind="user",
            principal_id=uuid4(),
            idempotency_key="fresh-key",
            ticket_id=ticket.id,
            message_id=None,
        )
        session.add_all([stale, fresh])
        await session.flush()

        await repo.purge_expired()
        await session.flush()

        remaining = set(
            await session.scalars(select(MessageIdempotencyKey.idempotency_key))
        )
        assert "stale-key" not in remaining
        assert "fresh-key" in remaining