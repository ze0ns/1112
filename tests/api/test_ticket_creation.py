"""Создание тикета (с файлом и без) и границы чтения.

Шаг 19 — уровень сервисов: маршрутов ещё нет, поэтому тесты гоняют сервисы
напрямую. Путь ``tests/api/`` оставлен по плану: с шага 22 эти же сценарии
повторяются через HTTP.
"""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.exceptions import Conflict, Forbidden, NotFound
from app.infrastructure.db.models import (
    Category,
    Employee,
    Ticket,
    TicketAction,
    TicketStatus,
)
from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.categories import CategoryRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.storage.local import LocalFileStorage
from app.schemas import TicketCreate
from app.services.tickets.creation import TicketCreationService
from app.services.tickets.queries import TicketQueryService

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 512


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "uploads", max_size=1024 * 1024)


@pytest.fixture
def storage_root(storage: LocalFileStorage) -> Path:
    storage.ensure_root()
    return storage.root


@pytest.fixture
def creation(session: AsyncSession, storage: LocalFileStorage) -> TicketCreationService:
    return TicketCreationService(
        session,
        TicketRepository(session),
        AttachmentRepository(session),
        LogRepository(session),
        EmployeeRepository(session),
        CategoryRepository(session),
        storage,
    )


@pytest.fixture
def queries(session: AsyncSession) -> TicketQueryService:
    return TicketQueryService(TicketRepository(session), AttachmentRepository(session))


def upload(data: bytes = PNG, filename: str = "screen.png", mime: str = "image/png") -> UploadFile:
    return UploadFile(filename=filename, file=io.BytesIO(data), headers={"content-type": mime})


def leftover_files(root: Path) -> list[Path]:
    """Файлы-сироты в хранилище (пустой каталог ``tickets/`` — не сирота)."""
    return sorted(p for p in root.rglob("*") if p.is_file())


def ticket_dirs(root: Path) -> list[Path]:
    return sorted(p for p in root.glob("tickets/*") if p.is_dir())


async def ticket_count(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(Ticket)) or 0)


async def logs_of(session: AsyncSession, ticket_id: Any) -> list[TicketAction]:
    rows = await LogRepository(session).list_by_ticket(ticket_id)
    return [row.action for row in rows]


class TestCreateWithoutFile:
    async def test_creates_new_ticket_with_audit(
        self,
        creation: TicketCreationService,
        session: AsyncSession,
        employee_factory,
        category_factory,
        commits: dict[str, int],
    ) -> None:
        employee = await employee_factory(username="requester")
        category = await category_factory(name="Оборудование")

        ticket = await creation.create(
            employee.id,
            TicketCreate(
                subject="Принтер молчит", description="Не печатает", category_id=category.id
            ),
            None,
        )

        assert ticket.id is not None
        assert ticket.status is TicketStatus.NEW
        assert ticket.employee_id == employee.id
        assert ticket.category_id == category.id
        assert ticket.assignee_id is None
        assert await logs_of(session, ticket.id) == [TicketAction.CREATED]
        assert commits["count"] == 1

    async def test_no_file_written_when_attachment_absent(
        self,
        creation: TicketCreationService,
        session: AsyncSession,
        storage_root: Path,
        employee_factory,
        category_factory,
    ) -> None:
        employee = await employee_factory()
        category = await category_factory()

        ticket = await creation.create(
            employee.id, TicketCreate(subject="Тема", description="Тело", category_id=category.id)
        )

        assert leftover_files(storage_root) == [] and ticket_dirs(storage_root) == []
        detail = await TicketQueryService(
            TicketRepository(session), AttachmentRepository(session)
        ).get_workspace(ticket.id)
        assert detail.attachments == []


class TestTicketNumbering:
    async def test_numbers_are_sequential_and_stable(
        self,
        creation: TicketCreationService,
        session: AsyncSession,
        employee_factory,
        category_factory,
    ) -> None:
        """Номер выдаётся последовательностью БД: без пробелов между заявками."""
        employee = await employee_factory(username="numbered")
        category = await category_factory(name="Нумерация")

        first = await creation.create(
            employee.id, TicketCreate(subject="Первая", description="Тело", category_id=category.id)
        )
        second = await creation.create(
            employee.id, TicketCreate(subject="Вторая", description="Тело", category_id=category.id)
        )

        assert first.number >= 1
        assert second.number == first.number + 1


class TestCreateWithFile:
    async def test_file_ticket_attachment_and_two_logs(
        self,
        creation: TicketCreationService,
        session: AsyncSession,
        storage_root: Path,
        employee_factory,
        category_factory,
    ) -> None:
        employee = await employee_factory(username="smit")
        category = await category_factory(name="Сеть")

        ticket = await creation.create(
            employee.id,
            TicketCreate(subject="Нет связи", description="Пинг не идёт", category_id=category.id),
            upload(PNG, filename="ping.png"),
        )

        assert await logs_of(session, ticket.id) == [
            TicketAction.CREATED,
            TicketAction.ATTACHMENT_ADDED,
        ]
        stored = await AttachmentRepository(session).list_by_ticket(ticket.id)
        assert len(stored) == 1
        file = stored[0]
        assert file.filename == "ping.png"
        assert file.content_type == "image/png"
        assert file.size_bytes == len(PNG)
        assert file.uploaded_by_employee_id == employee.id
        assert file.message_id is None
        assert file.stored_path.startswith(f"tickets/{ticket.id}/")

        on_disk = storage_root / file.stored_path
        assert on_disk.is_file() and on_disk.read_bytes() == PNG

    async def test_detail_exposes_the_file(
        self,
        creation: TicketCreationService,
        session: AsyncSession,
        employee_factory,
        category_factory,
    ) -> None:
        employee = await employee_factory()
        category = await category_factory()

        ticket = await creation.create(
            employee.id,
            TicketCreate(subject="Сканер", description="Жует", category_id=category.id),
            upload(PNG),
        )

        detail = await TicketQueryService(
            TicketRepository(session), AttachmentRepository(session)
        ).get_workspace(ticket.id)

        assert [a.filename for a in detail.attachments] == ["screen.png"]
        assert len(detail.logs) == 2

    async def test_two_tickets_never_share_a_file_path(
        self,
        creation: TicketCreationService,
        employee_factory,
        category_factory,
        storage_root: Path,
    ) -> None:
        employee = await employee_factory()
        category = await category_factory()
        payload = TicketCreate(subject="Тема", description="Тело", category_id=category.id)

        first = await creation.create(employee.id, payload, upload(PNG))
        second = await creation.create(employee.id, payload, upload(PNG))

        paths = [p.name for p in storage_root.rglob("*.png")]
        assert len(paths) == 2 and first.id != second.id


class TestCreateRejects:
    async def test_inactive_category_is_conflict(
        self,
        creation: TicketCreationService,
        session: AsyncSession,
        storage_root: Path,
        employee_factory,
        category_factory,
        commits: dict[str, int],
    ) -> None:
        employee = await employee_factory()
        category = await category_factory(name="Архив", is_active=False)

        with pytest.raises(Conflict, match="отключена"):
            await creation.create(
                employee.id,
                TicketCreate(subject="Тема", description="Тело", category_id=category.id),
                upload(PNG),
            )

        assert await ticket_count(session) == 0
        assert list(storage_root.rglob("*")) == []  # файл не остался
        assert commits["count"] == 0

    async def test_unknown_category_is_404(
        self, creation: TicketCreationService, session: AsyncSession, employee_factory
    ) -> None:
        import uuid

        employee = await employee_factory()
        with pytest.raises(NotFound):
            await creation.create(
                employee.id,
                TicketCreate(subject="Тема", description="Тело", category_id=uuid.uuid4()),
            )

    async def test_inactive_employee_is_403(
        self, creation: TicketCreationService, employee_factory, category_factory, commits
    ) -> None:
        employee = await employee_factory(username="frozen", is_active=False)
        category = await category_factory()

        with pytest.raises(Forbidden):
            await creation.create(
                employee.id,
                TicketCreate(subject="Тема", description="Тело", category_id=category.id),
            )
        assert commits["count"] == 0

    async def test_unknown_employee_is_404(
        self, creation: TicketCreationService, category_factory
    ) -> None:
        import uuid

        category = await category_factory()
        with pytest.raises(NotFound):
            await creation.create(
                uuid.uuid4(),
                TicketCreate(subject="Тема", description="Тело", category_id=category.id),
            )

    @pytest.mark.parametrize(
        "filename,mime",
        [
            ("setup.exe", "application/x-msdownload"),
            ("page.html", "text/html"),
            ("drawing.svg", "image/svg+xml"),
        ],
    )
    async def test_disallowed_mime_leaves_no_ticket_and_no_file(
        self,
        creation: TicketCreationService,
        session: AsyncSession,
        storage_root: Path,
        employee_factory,
        category_factory,
        filename: str,
        mime: str,
    ) -> None:
        from app.core.exceptions import InvalidFileType

        employee = await employee_factory()
        category = await category_factory()

        with pytest.raises(InvalidFileType):
            await creation.create(
                employee.id,
                TicketCreate(subject="Тема", description="Тело", category_id=category.id),
                upload(b"anything", filename=filename, mime=mime),
            )
        assert await ticket_count(session) == 0
        assert leftover_files(storage_root) == []
        assert ticket_dirs(storage_root) == []

    async def test_content_contradicting_mime_is_rejected_and_cleaned(
        self,
        creation: TicketCreationService,
        session: AsyncSession,
        storage_root: Path,
        employee_factory,
        category_factory,
    ) -> None:
        """PDF-байты под image/png: противоречие magic-подписи ловится и не мусорит."""
        from app.core.exceptions import InvalidFileType

        employee = await employee_factory()
        category = await category_factory()

        with pytest.raises(InvalidFileType):
            await creation.create(
                employee.id,
                TicketCreate(subject="Тема", description="Тело", category_id=category.id),
                upload(b"%PDF-1.7\n" + b"d" * 50, filename="invoice.png", mime="image/png"),
            )
        assert await ticket_count(session) == 0
        assert leftover_files(storage_root) == []
        assert ticket_dirs(storage_root) == []

    async def test_oversize_is_rejected_before_db_write(
        self,
        creation: TicketCreationService,
        session: AsyncSession,
        storage_root: Path,
        employee_factory,
        category_factory,
    ) -> None:
        from app.core.exceptions import FileTooLarge

        employee = await employee_factory()
        category = await category_factory()

        with pytest.raises(FileTooLarge):
            await creation.create(
                employee.id,
                TicketCreate(subject="Тема", description="Тело", category_id=category.id),
                upload(PNG + b"z" * (2 * 1024 * 1024)),
            )
        assert await ticket_count(session) == 0
        assert leftover_files(storage_root) == []
        assert ticket_dirs(storage_root) == []


class TestCreateRollback:
    """Настоящие коммиты: проверка, что сбой БД не оставляет тикет и файл."""

    @pytest.fixture
    async def real_factory(
        self, test_database_url: str
    ) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
        engine = create_async_engine(test_database_url)
        try:
            yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        finally:
            from sqlalchemy import text

            async with engine.begin() as connection:
                for table in (
                    "ticket_attachments",
                    "ticket_logs",
                    "ticket_messages",
                    "tickets",
                    "categories",
                    "employees",
                ):
                    await connection.execute(text(f"TRUNCATE {table} CASCADE"))
            await engine.dispose()

    async def test_db_failure_removes_the_file(
        self,
        real_factory: async_sessionmaker[AsyncSession],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        employee_factory,
        category_factory,
    ) -> None:
        storage = LocalFileStorage(tmp_path / "uploads", max_size=1024 * 1024)
        storage.ensure_root()

        async with real_factory() as session:
            employee = await EmployeeRepository(session).add(
                Employee(username="crash", first_name="Краш", last_name="Тест", is_active=True)
            )
            category = await CategoryRepository(session).add(Category(name="Категория"))
            await session.commit()

            boom = TicketCreationService(
                session,
                TicketRepository(session),
                AttachmentRepository(session),
                LogRepository(session),
                EmployeeRepository(session),
                CategoryRepository(session),
                storage,
            )

            async def _fail(self: LogRepository, *args: Any, **kwargs: Any) -> None:
                raise RuntimeError("условный сбой аудита")

            monkeypatch.setattr(LogRepository, "add", _fail)

            with pytest.raises(RuntimeError, match="условный сбой"):
                await boom.create(
                    employee.id,
                    TicketCreate(subject="Тема", description="Тело", category_id=category.id),
                    upload(PNG),
                )

        async with real_factory() as check:
            assert await check.scalar(select(Ticket)) is None
        assert leftover_files(storage.root) == []
        assert ticket_dirs(storage.root) == []


class TestQueryBoundaries:
    async def test_list_my_only_own(
        self,
        queries: TicketQueryService,
        ticket_factory,
        employee_factory,
    ) -> None:
        mine = await employee_factory(username="mine")
        other = await employee_factory(username="other")
        await ticket_factory(employee=mine)
        await ticket_factory(employee=mine)
        await ticket_factory(employee=other)

        items, total = await queries.list_my(mine.id)

        assert total == 2 and len(items) == 2
        assert {t.employee_id for t in items} == {mine.id}

    async def test_get_my_allows_only_the_owner(
        self, queries: TicketQueryService, ticket_factory, employee_factory
    ) -> None:
        mine = await employee_factory(username="owner")
        stranger = await employee_factory(username="stranger")
        ticket = await ticket_factory(employee=mine)

        assert await queries.get_my(ticket.id, mine.id) is ticket
        with pytest.raises(NotFound):
            await queries.get_my(ticket.id, stranger.id)

    async def test_get_my_loads_children(
        self,
        session: AsyncSession,
        queries: TicketQueryService,
        ticket_factory,
        employee_factory,
    ) -> None:
        author = await employee_factory()
        ticket = await ticket_factory(employee=author)
        from app.infrastructure.db.models import TicketMessage

        session.add(TicketMessage(ticket_id=ticket.id, author_employee_id=author.id, body="привет"))
        await session.flush()

        detail = await queries.get_my(ticket.id, author.id)

        assert [m.body for m in detail.messages] == ["привет"]

    async def test_list_items_do_not_carry_children(
        self, queries: TicketQueryService, session: AsyncSession, ticket_factory, employee_factory
    ) -> None:
        """Список не тащит историю: ``lazy="raise"`` ловит случайную ошибку."""
        from app.infrastructure.db.models import TicketMessage

        author = await employee_factory()
        ticket = await ticket_factory(employee=author)
        session.add(TicketMessage(ticket_id=ticket.id, author_employee_id=author.id, body="x"))
        await session.flush()

        items, _ = await queries.list_my(author.id)

        with pytest.raises(InvalidRequestError):
            _ = items[0].messages  # noqa: B018 - проверка lazy="raise"

    async def test_workspace_sees_everything(
        self, queries: TicketQueryService, ticket_factory, employee_factory, engineer, admin
    ) -> None:
        first = await employee_factory(username="a1")
        second = await employee_factory(username="a2")
        mine = await ticket_factory(
            employee=first, assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS
        )
        await ticket_factory(employee=second)

        everything, total = await queries.list_workspace()
        in_progress, progress_total = await queries.list_workspace(status=TicketStatus.IN_PROGRESS)
        queue, queue_total = await queries.list_workspace(assignee_id=engineer.id)
        fresh, fresh_total = await queries.list_workspace(unassigned_only=True)

        assert total == 2 and len(everything) == 2
        assert progress_total == 1
        assert queue_total == 1 and queue[0].id == mine.id
        assert fresh_total == 1

    async def test_workspace_detail_and_missing(
        self, queries: TicketQueryService, ticket_factory
    ) -> None:
        import uuid

        ticket = await ticket_factory()

        assert await queries.get_workspace(ticket.id) is ticket
        with pytest.raises(NotFound):
            await queries.get_workspace(uuid.uuid4())
        with pytest.raises(NotFound):
            await queries.get_my(uuid.uuid4(), uuid.uuid4())
