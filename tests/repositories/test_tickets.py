"""Ticket repository tests (step 11 acceptance)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import (
    Employee,
    Ticket,
    TicketAction,
    TicketAttachment,
    TicketLog,
    TicketMessage,
    TicketStatus,
    User,
)
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.tickets import TicketRepository


@pytest.fixture
def repo(session: AsyncSession) -> TicketRepository:
    return TicketRepository(session)


def selects(sql_log: list[str]) -> list[str]:
    return [stmt for stmt in sql_log if stmt.strip().upper().startswith("SELECT")]


async def seed_chat(
    session: AsyncSession,
    ticket: Ticket,
    *,
    author: Employee,
    messages: int = 0,
    logs: int = 0,
    attachments: int = 0,
    ticket_attachments: int = 0,
) -> None:
    """Write chat children directly, bypassing the repository under test.

    ``attachments`` цепляются к сообщениям (как файл в переписке), а
    ``ticket_attachments`` — к самой заявке: это разные коллекции и разные
    пузыри интерфейса.
    """
    created: list[TicketMessage] = []
    for index in range(messages):
        message = TicketMessage(
            ticket_id=ticket.id, author_employee_id=author.id, body=f"msg {index}"
        )
        session.add(message)
        created.append(message)
    for index in range(logs):
        session.add(
            TicketLog(
                ticket_id=ticket.id,
                actor_employee_id=author.id,
                action=TicketAction.MESSAGE_ADDED,
                text=f"log {index}",
            )
        )
    await session.flush()

    for index in range(attachments):
        parent = created[index] if index < len(created) else None
        session.add(
            TicketAttachment(
                ticket_id=ticket.id,
                message_id=parent.id if parent else None,
                filename=f"f{index}.png",
                stored_path=f"{ticket.id}/f{index}.png",
                content_type="image/png",
                size_bytes=10,
                uploaded_by_employee_id=author.id,
            )
        )
    for index in range(ticket_attachments):
        session.add(
            TicketAttachment(
                ticket_id=ticket.id,
                message_id=None,
                filename=f"t{index}.png",
                stored_path=f"{ticket.id}/t{index}.png",
                content_type="image/png",
                size_bytes=10,
                uploaded_by_employee_id=author.id,
            )
        )
    await session.flush()


class TestReads:
    async def test_get_loads_scalars_but_no_children(
        self, repo: TicketRepository, ticket_factory: Any, sql_log: list[str]
    ) -> None:
        ticket = await ticket_factory()
        sql_log.clear()

        loaded = await repo.get(ticket.id)

        assert loaded is not None
        assert loaded.category is not None and loaded.employee is not None
        assert loaded.assignee is None
        assert [s for s in sql_log if "ticket_messages" in s] == []
        assert [s for s in sql_log if "ticket_logs" in s] == []

    async def test_get_detail_loads_every_child_collection(
        self,
        repo: TicketRepository,
        session: AsyncSession,
        ticket_factory: Any,
        employee_factory: Any,
    ) -> None:
        author = await employee_factory()
        ticket = await ticket_factory(employee=author)
        await seed_chat(
            session,
            ticket,
            author=author,
            messages=3,
            logs=2,
            attachments=1,
            ticket_attachments=1,
        )

        detail = await repo.get_detail(ticket.id)

        assert detail is not None
        assert len(detail.messages) == 3
        assert len(detail.logs) == 2
        # Коллекции разные: файл заявки и файл сообщения не смешиваются.
        assert [a.filename for a in detail.attachments] == ["t0.png"]
        assert [a.filename for a in detail.messages[0].attachments] == ["f0.png"]
        assert all(message.author_employee is author for message in detail.messages)

    async def test_detail_messages_carry_the_engineer_author(
        self,
        repo: TicketRepository,
        session: AsyncSession,
        ticket_factory: Any,
        employee_factory: Any,
        engineer: User,
    ) -> None:
        author = await employee_factory()
        ticket = await ticket_factory(employee=author)
        session.add(TicketMessage(ticket_id=ticket.id, author_user_id=engineer.id, body="answer"))
        await session.flush()

        detail = await repo.get_detail(ticket.id)

        assert detail is not None
        assert [m.author_user for m in detail.messages if m.author_user] == [engineer]

    async def test_missing_ticket_returns_none(self, repo: TicketRepository) -> None:
        assert await repo.get(uuid.uuid4()) is None
        assert await repo.get_detail(uuid.uuid4()) is None
        assert await repo.get_for_update(uuid.uuid4()) is None


class TestNoNPlusOne:
    async def test_detail_query_count_is_independent_of_row_count(
        self,
        repo: TicketRepository,
        session: AsyncSession,
        ticket_factory: Any,
        employee_factory: Any,
        sql_log: list[str],
    ) -> None:
        author = await employee_factory()
        small = await ticket_factory(employee=author)
        await seed_chat(session, small, author=author, messages=1, logs=1, attachments=0)
        sql_log.clear()
        await repo.get_detail(small.id)
        few = len(selects(sql_log))

        big = await ticket_factory(employee=author)
        await seed_chat(session, big, author=author, messages=40, logs=20, attachments=10)
        sql_log.clear()
        await repo.get_detail(big.id)
        many = len(selects(sql_log))

        assert few == many, (few, many)

    async def test_workspace_list_is_constant_and_does_not_read_chat(
        self,
        repo: TicketRepository,
        session: AsyncSession,
        ticket_factory: Any,
        employee_factory: Any,
        sql_log: list[str],
    ) -> None:
        author = await employee_factory()
        first = await ticket_factory(employee=author)
        await seed_chat(session, first, author=author, messages=5, logs=5, attachments=5)
        sql_log.clear()
        items, total = await repo.list_for_workspace(page=1, size=20)
        baseline = len(selects(sql_log))

        for index in range(9):
            extra = await ticket_factory(employee=author, subject=f"Ticket {index}")
            await seed_chat(session, extra, author=author, messages=5, logs=5, attachments=5)
        sql_log.clear()
        more_items, more_total = await repo.list_for_workspace(page=1, size=20)
        grown = len(selects(sql_log))

        assert (total, len(items)) == (1, 1)
        assert (more_total, len(more_items)) == (10, 10)
        assert baseline == grown, (baseline, grown)
        assert [s for s in sql_log if "ticket_messages" in s] == []

    async def test_message_list_preloads_authors_and_files(
        self,
        session: AsyncSession,
        ticket_factory: Any,
        employee_factory: Any,
        sql_log: list[str],
    ) -> None:
        author = await employee_factory()
        ticket = await ticket_factory(employee=author)
        await seed_chat(session, ticket, author=author, messages=10, attachments=3)
        sql_log.clear()

        rows = await MessageRepository(session).list_by_ticket(ticket.id)

        assert len(rows) == 10
        assert all(row.author_employee is author for row in rows)
        assert sum(1 for row in rows if row.attachments) == 3
        assert len(selects(sql_log)) <= 4, selects(sql_log)


class TestListing:
    async def test_list_for_employee_sees_only_own(
        self, repo: TicketRepository, ticket_factory: Any, employee_factory: Any
    ) -> None:
        mine = await employee_factory(username="mine")
        other = await employee_factory(username="other")
        await ticket_factory(employee=mine)
        await ticket_factory(employee=mine)
        await ticket_factory(employee=other)

        items, total = await repo.list_for_employee(mine.id)

        assert total == 2 and len(items) == 2
        assert {t.employee_id for t in items} == {mine.id}

    async def test_status_filter(
        self, repo: TicketRepository, ticket_factory: Any, engineer: User
    ) -> None:
        base = datetime(2026, 11, 1, tzinfo=UTC)
        for index, status in enumerate(
            (TicketStatus.NEW, TicketStatus.IN_PROGRESS, TicketStatus.CLOSED)
        ):
            await ticket_factory(
                status=status,
                created_at=base + timedelta(hours=index),
                assignee_id=engineer.id if status is TicketStatus.IN_PROGRESS else None,
            )

        new_items, new_total = await repo.list_for_workspace(status=TicketStatus.NEW)
        everything, everything_total = await repo.list_for_workspace()

        assert (new_total, len(new_items)) == (1, 1)
        assert new_items[0].status is TicketStatus.NEW
        assert everything_total == 3
        assert [t.created_at for t in everything] == sorted(
            [t.created_at for t in everything], reverse=True
        )

    async def test_assignee_and_unassigned_filters(
        self, repo: TicketRepository, ticket_factory: Any, engineer: User, admin: User
    ) -> None:
        await ticket_factory(assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS)
        await ticket_factory(assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS)
        await ticket_factory(assignee_id=admin.id, status=TicketStatus.IN_PROGRESS)
        await ticket_factory()

        mine, mine_total = await repo.list_for_workspace(assignee_id=engineer.id)
        free, free_total = await repo.list_for_workspace(unassigned_only=True)

        assert (mine_total, len(mine)) == (2, 2)
        assert (free_total, len(free)) == (1, 1)

    async def test_pagination_clamped_and_total_independent_of_page(
        self, repo: TicketRepository, ticket_factory: Any
    ) -> None:
        for index in range(5):
            await ticket_factory(subject=f"t{index}")

        clamped, clamped_total = await repo.list_for_workspace(page=0, size=5000)
        page_two, page_two_total = await repo.list_for_workspace(page=2, size=2)

        assert (clamped_total, len(clamped)) == (5, 5)
        assert (page_two_total, len(page_two)) == (5, 2)

    async def test_newest_ticket_is_first(
        self, repo: TicketRepository, ticket_factory: Any
    ) -> None:
        moment = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
        await ticket_factory(subject="old", created_at=moment - timedelta(days=1))
        newest = await ticket_factory(subject="new", created_at=moment)
        await ticket_factory(subject="older", created_at=moment - timedelta(days=2))

        items, _ = await repo.list_for_workspace()

        assert items[0].id == newest.id
        assert [t.subject for t in items] == ["new", "old", "older"]

    async def test_same_timestamp_orders_by_id_desc(
        self, repo: TicketRepository, ticket_factory: Any, session: AsyncSession
    ) -> None:
        """Rows written in one transaction share ``now()``; ``id DESC`` keeps it stable.

        UUIDv4 has no meaningful order, so the contract is stability, not
        "insertion order": the same query must return the same sequence twice.
        """
        moment = datetime(2026, 11, 3, 10, 0, tzinfo=UTC)
        for index in range(6):
            await ticket_factory(subject=f"tie{index}", created_at=moment)

        first, _ = await repo.list_for_workspace()
        second, _ = await repo.list_for_workspace()

        assert [t.id for t in first] == [t.id for t in second]
        assert [t.id for t in first] == sorted((t.id for t in first), reverse=True)


class TestLocking:
    async def test_get_for_update_locks_only_the_ticket_row(
        self, repo: TicketRepository, ticket_factory: Any, sql_log: list[str]
    ) -> None:
        ticket = await ticket_factory()
        sql_log.clear()

        locked = await repo.get_for_update(ticket.id)

        assert locked is not None
        assert locked.category is not None
        locking = [stmt for stmt in sql_log if "FOR UPDATE" in stmt.upper()]
        assert len(locking) == 1
        assert "FROM tickets" in locking[0]
        assert "JOIN" not in locking[0].upper()


class TestWrites:
    async def test_add_applies_defaults(
        self, repo: TicketRepository, category_factory: Any, employee_factory: Any
    ) -> None:
        category = await category_factory()
        employee = await employee_factory()

        added = await repo.add(
            Ticket(
                subject="Новый",
                description="текст",
                category_id=category.id,
                employee_id=employee.id,
            )
        )

        assert added.id is not None
        assert added.status is TicketStatus.NEW
        assert added.created_at is not None and added.updated_at is not None

    async def test_save_persists_workflow_changes(
        self, repo: TicketRepository, ticket_factory: Any, engineer: User
    ) -> None:
        ticket = await ticket_factory()
        ticket.status = TicketStatus.IN_PROGRESS
        ticket.assignee_id = engineer.id
        await repo.save(ticket)

        reloaded = await repo.get(ticket.id)

        assert reloaded is not None
        assert reloaded.status is TicketStatus.IN_PROGRESS
        assert reloaded.assignee is not None and reloaded.assignee.id == engineer.id

    async def test_never_commits(
        self,
        repo: TicketRepository,
        session: AsyncSession,
        ticket_factory: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _forbidden() -> None:
            raise AssertionError("repository must not commit")

        monkeypatch.setattr(session, "commit", _forbidden)
        ticket = await ticket_factory()
        await repo.save(ticket)
        await repo.list_for_workspace()
        await repo.get_detail(ticket.id)
