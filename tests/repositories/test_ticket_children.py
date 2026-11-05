"""Repository tests for ticket children: messages, attachments, logs (step 11)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import (
    Employee,
    Ticket,
    TicketAction,
    TicketAttachment,
    TicketMessage,
    User,
)
from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.messages import MessageRepository


@pytest.fixture
def messages(session: AsyncSession) -> MessageRepository:
    return MessageRepository(session)


@pytest.fixture
def attachments(session: AsyncSession) -> AttachmentRepository:
    return AttachmentRepository(session)


@pytest.fixture
def logs(session: AsyncSession) -> LogRepository:
    return LogRepository(session)


@pytest.fixture
async def open_ticket(ticket_factory: Any, employee_factory: Any) -> tuple[Ticket, Employee]:
    author = await employee_factory(username="requester")
    ticket = await ticket_factory(employee=author, subject="Заявка")
    return ticket, author


class TestMessages:
    async def test_add_then_list_by_ticket(self, messages: MessageRepository, open_ticket) -> None:
        ticket, author = open_ticket
        created = await messages.add(
            TicketMessage(ticket_id=ticket.id, author_employee_id=author.id, body="Привет")
        )
        assert created.id is not None and created.created_at is not None

        rows = await messages.list_by_ticket(ticket.id)
        assert [row.body for row in rows] == ["Привет"]
        assert rows[0].author_employee is author
        assert rows[0].author_user is None

    async def test_both_local_and_ad_authors_are_resolved(
        self,
        messages: MessageRepository,
        session: AsyncSession,
        open_ticket,
        engineer: User,
    ) -> None:
        ticket, author = open_ticket
        await messages.add(
            TicketMessage(ticket_id=ticket.id, author_employee_id=author.id, body="q")
        )
        await messages.add(TicketMessage(ticket_id=ticket.id, author_user_id=engineer.id, body="a"))

        rows = await messages.list_by_ticket(ticket.id)

        assert [(r.author_employee, r.author_user) for r in rows] == [
            (author, None),
            (None, engineer),
        ]

    async def test_ordering_follows_seq_even_for_backdated_rows(
        self, messages: MessageRepository, session: AsyncSession, open_ticket
    ) -> None:
        """``seq`` is the authoritative order inside a ticket, not ``created_at``."""
        ticket, author = open_ticket
        moment = datetime(2026, 11, 1, tzinfo=UTC)
        session.add(
            TicketMessage(
                ticket_id=ticket.id, author_employee_id=author.id, body="second", created_at=moment
            )
        )
        session.add(
            TicketMessage(
                ticket_id=ticket.id,
                author_employee_id=author.id,
                body="first",
                created_at=moment - timedelta(days=1),
            )
        )
        await session.flush()

        rows = await messages.list_by_ticket(ticket.id)

        assert [row.body for row in rows] == ["second", "first"]
        assert [row.seq for row in rows] == sorted(row.seq for row in rows)

    async def test_order_survives_one_transaction_timestamps(
        self, messages: MessageRepository, session: AsyncSession, open_ticket
    ) -> None:
        """The reason ``seq`` exists: ``now()`` is the same for all rows of one transaction."""
        ticket, author = open_ticket
        for index in range(3):
            await messages.add(
                TicketMessage(ticket_id=ticket.id, author_employee_id=author.id, body=f"m{index}")
            )

        rows = await messages.list_by_ticket(ticket.id)

        assert len({row.created_at for row in rows}) == 1
        assert [row.body for row in rows] == ["m0", "m1", "m2"]
        assert [row.seq for row in rows] == sorted(row.seq for row in rows)

    async def test_two_authors_is_rejected(
        self, messages: MessageRepository, open_ticket, engineer: User, savepoint
    ) -> None:
        ticket, author = open_ticket
        async with savepoint():
            with pytest.raises(IntegrityError):
                await messages.add(
                    TicketMessage(
                        ticket_id=ticket.id,
                        author_employee_id=author.id,
                        author_user_id=engineer.id,
                        body="bad",
                    )
                )

    async def test_anonymous_message_is_rejected(
        self, messages: MessageRepository, open_ticket, savepoint
    ) -> None:
        ticket, _ = open_ticket
        async with savepoint():
            with pytest.raises(IntegrityError):
                await messages.add(TicketMessage(ticket_id=ticket.id, body="no author"))

    async def test_empty_ticket_history(self, messages: MessageRepository) -> None:
        assert await messages.list_by_ticket(uuid.uuid4()) == []

    async def test_get_by_id(self, messages: MessageRepository, open_ticket) -> None:
        ticket, author = open_ticket
        created = await messages.add(
            TicketMessage(ticket_id=ticket.id, author_employee_id=author.id, body="x")
        )
        assert await messages.get(created.id) is created
        assert await messages.get(uuid.uuid4()) is None

    async def test_never_commits(
        self,
        messages: MessageRepository,
        session: AsyncSession,
        open_ticket,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _forbidden() -> None:
            raise AssertionError("repository must not commit")

        monkeypatch.setattr(session, "commit", _forbidden)
        ticket, author = open_ticket
        await messages.add(
            TicketMessage(ticket_id=ticket.id, author_employee_id=author.id, body="x")
        )
        await messages.list_by_ticket(ticket.id)


class TestAttachments:
    async def test_add_get_and_list(self, attachments: AttachmentRepository, open_ticket) -> None:
        ticket, author = open_ticket
        created = await attachments.add(
            TicketAttachment(
                ticket_id=ticket.id,
                filename="скриншот.png",
                stored_path="2026/11/screenshot.png",
                content_type="image/png",
                size_bytes=2048,
                uploaded_by_employee_id=author.id,
            )
        )

        assert created.id is not None
        assert (await attachments.get(created.id)) is created
        assert [a.stored_path for a in await attachments.list_by_ticket(ticket.id)] == [
            "2026/11/screenshot.png"
        ]
        assert (await attachments.get_by_stored_path("2026/11/screenshot.png")) is created
        assert await attachments.get_by_stored_path("elsewhere") is None
        assert await attachments.get(uuid.uuid4()) is None

    async def test_stored_path_is_unique(
        self, attachments: AttachmentRepository, open_ticket, savepoint
    ) -> None:
        ticket, _ = open_ticket
        await attachments.add(
            TicketAttachment(
                ticket_id=ticket.id,
                filename="a.png",
                stored_path="dup",
                content_type="image/png",
                size_bytes=1,
            )
        )
        async with savepoint():
            with pytest.raises(IntegrityError):
                await attachments.add(
                    TicketAttachment(
                        ticket_id=ticket.id,
                        filename="b.png",
                        stored_path="dup",
                        content_type="image/png",
                        size_bytes=1,
                    )
                )

    async def test_attachment_can_belong_to_a_message(
        self,
        attachments: AttachmentRepository,
        messages: MessageRepository,
        open_ticket,
    ) -> None:
        ticket, author = open_ticket
        message = await messages.add(
            TicketMessage(ticket_id=ticket.id, author_employee_id=author.id, body="файл")
        )
        file = await attachments.add(
            TicketAttachment(
                ticket_id=ticket.id,
                message_id=message.id,
                filename="log.txt",
                stored_path="2026/11/log.txt",
                content_type="text/plain",
                size_bytes=10,
                uploaded_by_employee_id=author.id,
            )
        )

        assert file.message_id == message.id
        # ``message.attachments`` is lazy="raise": the collection is reachable
        # only through the repository that names the loader explicitly.
        history = await messages.list_by_ticket(ticket.id)
        assert [a.stored_path for a in history[0].attachments] == ["2026/11/log.txt"]

    async def test_never_commits(
        self,
        attachments: AttachmentRepository,
        session: AsyncSession,
        open_ticket,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _forbidden() -> None:
            raise AssertionError("repository must not commit")

        monkeypatch.setattr(session, "commit", _forbidden)
        ticket, _ = open_ticket
        await attachments.add(
            TicketAttachment(
                ticket_id=ticket.id,
                filename="x.png",
                stored_path="x",
                content_type="image/png",
                size_bytes=1,
            )
        )
        await attachments.list_by_ticket(ticket.id)


class TestLogs:
    async def test_add_records_actor_and_action(
        self, logs: LogRepository, session: AsyncSession, open_ticket
    ) -> None:
        ticket, author = open_ticket
        log = await logs.add(
            ticket.id, TicketAction.CREATED, actor_employee_id=author.id, text="создан"
        )
        assert log.id is not None and log.details == {}

        stored = (
            await session.execute(
                text("SELECT action, text FROM ticket_logs WHERE id=:i"), {"i": str(log.id)}
            )
        ).first()
        assert stored[0] == "created"  # native enum stores the value, not the name
        assert stored[1] == "создан"

    async def test_details_are_json_roundtrip(self, logs: LogRepository, open_ticket) -> None:
        ticket, author = open_ticket
        log = await logs.add(
            ticket.id,
            TicketAction.STATUS_CHANGED,
            actor_user_id=None,
            details={"from": "new", "to": "closed"},
        )
        reloaded = await logs.get(log.id)
        assert reloaded is not None
        assert reloaded.details == {"from": "new", "to": "closed"}

    async def test_system_event_has_no_actor(self, logs: LogRepository, open_ticket) -> None:
        ticket, _ = open_ticket
        log = await logs.add(ticket.id, TicketAction.REOPENED, text="реанимирован сообщением")
        assert log.actor_employee_id is None and log.actor_user_id is None

    async def test_list_is_chronological(self, logs: LogRepository, open_ticket) -> None:
        ticket, author = open_ticket
        for index in range(3):
            await logs.add(
                ticket.id,
                TicketAction.MESSAGE_ADDED,
                actor_employee_id=author.id,
                text=str(index),
            )

        rows = await logs.list_by_ticket(ticket.id)
        assert [row.text for row in rows] == ["0", "1", "2"]

    async def test_audit_trail_has_no_mutation_api(self, logs: LogRepository) -> None:
        for forbidden in ("update", "delete", "remove", "clear"):
            assert not hasattr(logs, forbidden), forbidden

    async def test_never_commits(
        self,
        logs: LogRepository,
        session: AsyncSession,
        open_ticket,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _forbidden() -> None:
            raise AssertionError("repository must not commit")

        monkeypatch.setattr(session, "commit", _forbidden)
        ticket, author = open_ticket
        await logs.add(ticket.id, TicketAction.CREATED, actor_employee_id=author.id)
        await logs.list_by_ticket(ticket.id)
