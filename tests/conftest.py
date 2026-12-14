"""Shared pytest fixtures.

Created at step 9 because authorization and repository tests need a test
database; step 28 extends this module (E2E client, SMTP/LDAP mocks) instead of
authoring it from scratch.

Isolation strategy: the schema is rebuilt once per session, and every test runs
inside an outer transaction that is rolled back. No TRUNCATE, no leakage between
tests, and ``SELECT ... FOR UPDATE`` keeps behaving realistically.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import app.infrastructure.db.models  # noqa: F401  (registers models on Base.metadata)
from app.api.deps import get_session, get_storage
from app.core.config import settings
from app.infrastructure.db.base import Base
from app.infrastructure.db.models import (
    Category,
    Employee,
    Ticket,
    TicketStatus,
    User,
    UserRole,
)
from app.infrastructure.storage.local import LocalFileStorage
from app.main import create_app
from app.services import notifications

_SEQUENCE = count(1)


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = settings.test_database_url
    if not url:
        raise RuntimeError("TEST_DATABASE_URL must be set to run the test suite")
    if url == settings.database_url:
        raise RuntimeError("TEST_DATABASE_URL must differ from DATABASE_URL")
    return url


@pytest.fixture(scope="session", autouse=True)
def schema(test_database_url: str) -> Iterator[None]:
    """Drop and recreate every table once per test session."""

    async def _reset() -> None:
        engine = create_async_engine(test_database_url)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(_reset())
    yield
    asyncio.run(_reset())


@pytest.fixture
async def connection(test_database_url: str) -> AsyncIterator[AsyncConnection]:
    engine = create_async_engine(test_database_url)
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            yield conn
        finally:
            await transaction.rollback()
            await conn.close()
    await engine.dispose()


@pytest.fixture
def sql_log(connection: AsyncConnection) -> list[str]:
    """Every statement executed on the test connection, in order."""
    statements: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany) -> None:
        statements.append(statement)

    event.listen(connection.sync_connection, "before_cursor_execute", _record)
    return statements


@pytest.fixture
async def session(connection: AsyncConnection) -> AsyncIterator[AsyncSession]:
    factory = async_sessionmaker(bind=connection, expire_on_commit=False, autoflush=False)
    async with factory() as db_session:
        yield db_session


async def _create_employee(session: AsyncSession, **overrides: Any) -> Employee:
    data: dict[str, Any] = {
        "username": f"employee{next(_SEQUENCE)}",
        "first_name": "Ivan",
        "last_name": "Ivanov",
        "email": "ivanov@corp.local",
        "is_active": True,
    }
    data.update(overrides)
    employee = Employee(**data)
    session.add(employee)
    await session.flush()
    return employee


async def _create_user(session: AsyncSession, **overrides: Any) -> User:
    data: dict[str, Any] = {
        "login": "engineer1",
        "hashed_password": "x" * 60,
        "full_name": "Test Engineer",
        "role": UserRole.ENGINEER,
        "is_active": True,
    }
    data.update(overrides)
    user = User(**data)
    session.add(user)
    await session.flush()
    return user


async def _create_category(session: AsyncSession, **overrides: Any) -> Category:
    data: dict[str, Any] = {"name": f"Категория {next(_SEQUENCE)}", "is_active": True}
    data.update(overrides)
    category = Category(**data)
    session.add(category)
    await session.flush()
    return category


EmployeeFactory = Callable[..., Awaitable[Employee]]
UserFactory = Callable[..., Awaitable[User]]
CategoryFactory = Callable[..., Awaitable[Category]]


@pytest.fixture
def commits(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Счётчик реальных commit'ов: сервис владеет границей транзакции, репозиторий — нет."""
    state = {"count": 0}

    async def _counting_commit(*args: object, **kwargs: object) -> None:
        state["count"] += 1

    monkeypatch.setattr(session, "commit", _counting_commit)
    return state


@pytest.fixture
def savepoint(session: AsyncSession):
    """Run a block that is expected to break the transaction, then undo it.

    A violated UNIQUE/CHECK constraint aborts the surrounding PostgreSQL
    transaction; the savepoint keeps the rest of the test usable.
    """

    @asynccontextmanager
    async def _guard():
        nested = await session.begin_nested()
        try:
            yield nested
        finally:
            await nested.rollback()

    return _guard


@pytest.fixture
def employee_factory(session: AsyncSession) -> EmployeeFactory:
    async def _factory(**kwargs: Any) -> Employee:
        return await _create_employee(session, **kwargs)

    return _factory


@pytest.fixture
def user_factory(session: AsyncSession) -> UserFactory:
    async def _factory(**kwargs: Any) -> User:
        return await _create_user(session, **kwargs)

    return _factory


@pytest.fixture
def category_factory(session: AsyncSession) -> CategoryFactory:
    async def _factory(**kwargs: Any) -> Category:
        return await _create_category(session, **kwargs)

    return _factory


TicketFactory = Callable[..., Awaitable[Ticket]]


async def _create_ticket(session: AsyncSession, **overrides: Any) -> Ticket:
    """Persist a ticket together with the author and category it needs."""
    employee = overrides.pop("employee", None) or await _create_employee(session)
    category = overrides.pop("category", None) or await _create_category(session)
    data: dict[str, Any] = {
        "subject": "Не работает принтер",
        "description": "Описание проблемы",
        "status": TicketStatus.NEW,
        "category_id": category.id,
        "employee_id": employee.id,
    }
    data.update(overrides)
    ticket = Ticket(**data)
    session.add(ticket)
    await session.flush()
    return ticket


@pytest.fixture
def ticket_factory(session: AsyncSession) -> TicketFactory:
    async def _factory(**kwargs: Any) -> Ticket:
        return await _create_ticket(session, **kwargs)

    return _factory


@pytest.fixture
async def employee(session: AsyncSession, employee_factory: EmployeeFactory) -> Employee:
    return await employee_factory(username="ivanov", first_name="Ivan", last_name="Ivanov")


@pytest.fixture
async def engineer(session: AsyncSession, user_factory: UserFactory) -> User:
    return await user_factory(login="engineer1", role=UserRole.ENGINEER)


@pytest.fixture
async def admin(session: AsyncSession, user_factory: UserFactory) -> User:
    return await user_factory(login="odmin", role=UserRole.ADMIN, full_name="Administrator")


# -- HTTP / E2E --------------------------------------------------------------
# The application is built by the real factory, so E2E tests exercise routers,
# dependencies, error handlers and response schemas rather than a hand-written
# subset. Only two seams are replaced: the session (the test transaction) and
# the upload root (a tmp directory).


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    root = tmp_path / "uploads"
    store = LocalFileStorage(root, max_size=settings.max_upload_size)
    store.ensure_root()
    return store


@pytest.fixture
def api_app(session: AsyncSession, storage: LocalFileStorage) -> FastAPI:
    """Real ``create_app()`` wired to the test session and a temporary storage."""
    application = create_app()
    application.dependency_overrides[get_session] = lambda: session
    application.dependency_overrides[get_storage] = lambda: storage
    application.state.storage = storage
    return application


@pytest.fixture
async def api_client(api_app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://helpdesk.test") as client:
        yield client


@pytest.fixture
def mail_outbox(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Record notification jobs instead of letting them open a real DB session.

    ``BackgroundTasks`` runs *after* the response, and the production job uses
    its own ``SessionFactory`` (bound to ``DATABASE_URL``). In tests that would
    touch the development database, so the seam is replaced at the dispatch
    point: the E2E test still verifies which notifications were scheduled and
    with which ids.
    """
    calls: dict[str, list[tuple[str, ...]]] = {
        "created": [],
        "message": [],
        "status": [],
        "assignment": [],
    }

    def _record(kind: str):
        def _inner(*args: str) -> None:
            calls[kind].append(args)

        return _inner

    monkeypatch.setattr(
        notifications,
        "jobs",
        SimpleNamespace(
            send_ticket_created=_record("created"),
            send_message=_record("message"),
            send_status_changed=_record("status"),
            send_assignment=_record("assignment"),
        ),
    )
    return SimpleNamespace(**calls)
