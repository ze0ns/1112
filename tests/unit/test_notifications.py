"""Уведомления: правильные адресаты, изоляция сессии и устойчивость к SMTP.

Данные сеются **с настоящим коммитом** в отдельной сессии: это одновременно и
подготовка, и доказательство того, что задание читает не request-сессию.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.crypto import encrypt_secret
from app.infrastructure.db.models import (
    Category,
    Employee,
    SMTPEncryption,
    Ticket,
    TicketMessage,
    TicketStatus,
    User,
    UserRole,
)
from app.infrastructure.repositories.categories import CategoryRepository
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.repositories.users import UserRepository
from app.services import notifications
from app.workers import jobs

SMTP_HOST = "mail.corp.local"
IT_EMAIL = "it-queue@corp.local"


class RecordingBackgroundTasks:
    """Замена ``fastapi.BackgroundTasks``: только записывает постановку."""

    def __init__(self) -> None:
        self.tasks: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

    def add_task(self, func: Any, *args: Any, **kwargs: Any) -> None:
        self.tasks.append((func, args, kwargs))


class SmtpRecorder:
    calls: list[dict[str, Any]] = []
    error: Exception | None = None
    last_config: Any = None

    def __init__(self, config: Any) -> None:
        type(self).last_config = config

    async def send(self, to: Any, subject: str, text_body: str, html: str | None = None) -> str:
        if type(self).error:
            raise type(self).error
        type(self).calls.append({"to": to, "subject": subject, "text": text_body, "html": html})
        return "<mail-id@corp.local>"


@pytest.fixture(autouse=True)
def reset_smtp() -> type[SmtpRecorder]:
    SmtpRecorder.calls = []
    SmtpRecorder.error = None
    SmtpRecorder.last_config = None
    return SmtpRecorder


@pytest.fixture
def sessions() -> list[AsyncSession]:
    """Все сессии, созданные за тест: и сид-сессия, и сессия задания."""
    return []


@pytest.fixture
async def factory(
    test_database_url: str, sessions: list[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(test_database_url)
    inner = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

    def _tracked() -> AsyncSession:
        session = inner()
        sessions.append(session)
        return session

    # Задание обязано открыть свою сессию — патчим именно пространство имён jobs.
    monkeypatch.setattr(jobs, "SessionFactory", _tracked)
    monkeypatch.setattr(jobs, "SMTPClient", SmtpRecorder)
    try:
        yield inner
    finally:
        async with engine.begin() as connection:
            for table in (
                "ticket_attachments",
                "ticket_logs",
                "ticket_messages",
                "tickets",
                "categories",
                "employees",
                "users",
                "smtp_configuration",
                "ad_configuration",
            ):
                await connection.execute(text(f"TRUNCATE {table} CASCADE"))
        await engine.dispose()


async def seed(
    factory: async_sessionmaker[AsyncSession],
    *,
    employee_email: str | None = "ivanov@corp.local",
    assignee_email: str | None = "petrov@corp.local",
    it_email: str = IT_EMAIL,
    smtp_config: dict[str, Any] | None = None,
    assign_ticket: bool = True,
    message: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Полный сценарий в одной транзакции с коммитом."""
    async with factory() as session:
        category = await CategoryRepository(session).add(Category(name="Оборудование"))
        employee = await EmployeeRepository(session).add(
            Employee(
                username="ivanov",
                first_name="Иван",
                last_name="Иванов",
                email=employee_email,
                department="Кадры",
                phone="+7 495 123-45-67",
                is_active=True,
            )
        )
        engineer = await UserRepository(session).add(
            User(
                login="petrov",
                hashed_password="x" * 60,
                full_name="Пётр Петров",
                email=assignee_email,
                role=UserRole.ENGINEER,
            )
        )
        await ConfigRepository(session).upsert_smtp(
            smtp_config
            if smtp_config is not None
            else {
                "host": SMTP_HOST,
                "port": 587,
                "encryption": SMTPEncryption.STARTTLS,
                "from_email": "helpdesk@corp.local",
                "password_encrypted": encrypt_secret("smtp-secret"),
                "it_email": it_email,
                "timeout": 15,
            }
        )

        ticket = await TicketRepository(session).add(
            Ticket(
                subject="Принтер печатает полосами",
                description="С 3 этажа, сбой с утра",
                status=TicketStatus.NEW,
                category_id=category.id,
                employee_id=employee.id,
            )
        )
        if assign_ticket:
            ticket.assignee = engineer

        message_id = None
        if message:
            created = await MessageRepository(session).add(
                TicketMessage(ticket_id=ticket.id, **message)
            )
            message_id = created.id

        ticket_id, employee_id, engineer_id = ticket.id, employee.id, engineer.id
        ticket_number = ticket.number
        await session.commit()
    # (сессия уже закрыта, но объект сравним по идентичности)

    return {
        "ticket_id": ticket_id,
        "ticket_number": ticket_number,
        "employee_id": employee_id,
        "engineer_id": engineer_id,
        "message_id": message_id,
        "seed_session": session,
    }


class TestScheduling:
    def test_ticket_created_schedules_job_with_string_ids(self) -> None:
        tasks = RecordingBackgroundTasks()
        ticket_id = UUID(int=7)

        notifications.schedule_ticket_created(tasks, ticket_id)

        assert tasks.tasks == [(jobs.send_ticket_created, (str(ticket_id),), {})]

    def test_message_schedules_job_with_string_ids(self) -> None:
        tasks = RecordingBackgroundTasks()
        ticket_id, message_id = UUID(int=1), UUID(int=2)

        notifications.schedule_message(tasks, ticket_id, message_id)

        func, args, _ = tasks.tasks[0]
        assert func is jobs.send_message
        assert args == (str(ticket_id), str(message_id))
        assert all(isinstance(arg, str) for arg in args)

    def test_status_change_serialises_enums(self) -> None:
        tasks = RecordingBackgroundTasks()
        ticket_id = UUID(int=3)

        notifications.schedule_status_changed(
            tasks, ticket_id, TicketStatus.NEW, TicketStatus.CLOSED
        )

        func, args, _ = tasks.tasks[0]
        assert func is jobs.send_status_changed
        assert args == (str(ticket_id), "new", "closed")

    def test_background_tasks_type_is_accepted(self) -> None:
        from fastapi import BackgroundTasks

        real = BackgroundTasks()
        notifications.schedule_ticket_created(real, UUID(int=5))
        assert len(real.tasks) == 1
        assert real.tasks[0].func is jobs.send_ticket_created


class TestTicketLink:
    def test_applicant_link_points_to_their_page(self, monkeypatch) -> None:
        monkeypatch.setattr(jobs.settings, "public_base_url", "https://1112.ptgs.ru")
        ticket = Ticket(id=UUID(int=11), number=1)

        assert jobs.ticket_link(ticket) == f"https://1112.ptgs.ru/?ticket={ticket.id}"

    def test_staff_link_points_to_workspace(self, monkeypatch) -> None:
        monkeypatch.setattr(jobs.settings, "public_base_url", "https://1112.ptgs.ru")
        ticket = Ticket(id=UUID(int=12), number=1)

        assert jobs.ticket_link(ticket, staff=True) == (
            f"https://1112.ptgs.ru/workspace/?ticket={ticket.id}"
        )

    def test_trailing_slash_in_base_url_is_not_doubled(self, monkeypatch) -> None:
        monkeypatch.setattr(jobs.settings, "public_base_url", "http://localhost:8000/")
        ticket = Ticket(id=UUID(int=13), number=1)

        assert jobs.ticket_link(ticket) == f"http://localhost:8000/?ticket={ticket.id}"


class TestRecipients:
    async def test_new_ticket_goes_to_it_mailbox(self, factory, reset_smtp, monkeypatch) -> None:
        monkeypatch.setattr(jobs.settings, "public_base_url", "https://1112.ptgs.ru")
        ids = await seed(factory)

        await jobs.send_ticket_created(str(ids["ticket_id"]))

        assert len(reset_smtp.calls) == 1
        mail = reset_smtp.calls[0]
        assert mail["to"] == IT_EMAIL
        assert "новая заявка" in mail["subject"]
        assert "Принтер печатает полосами" in mail["subject"]
        assert f"№{ids['ticket_number']}" in mail["subject"]
        assert "Иванов Иван" in mail["text"]
        assert "Кадры" in mail["text"] and "+7 495 123-45-67" in mail["text"]
        assert "С 3 этажа" in mail["text"]
        assert f"Номер заявки: №{ids['ticket_number']}" in mail["text"]
        assert (
            f"Открыть заявку: https://1112.ptgs.ru/workspace/?ticket={ids['ticket_id']}"
            in mail["text"]
        )

    async def test_staff_message_recipient_is_the_applicant(
        self, factory, reset_smtp, monkeypatch
    ) -> None:
        monkeypatch.setattr(jobs.settings, "public_base_url", "https://1112.ptgs.ru")
        ids = await seed(factory)
        async with factory() as session:
            message = await MessageRepository(session).add(
                TicketMessage(
                    ticket_id=ids["ticket_id"],
                    author_user_id=ids["engineer_id"],
                    body="Проверьте кабель питания",
                )
            )
            message_id = message.id
            await session.commit()

        await jobs.send_message(str(ids["ticket_id"]), str(message_id))

        mail = reset_smtp.calls[0]
        assert mail["to"] == "ivanov@corp.local"
        assert "ответ по заявке" in mail["subject"]
        assert "Проверьте кабель питания" in mail["text"]
        assert f"Открыть заявку: https://1112.ptgs.ru/?ticket={ids['ticket_id']}" in mail["text"]

    async def test_applicant_message_recipient_is_the_assignee(
        self, factory, reset_smtp, monkeypatch
    ) -> None:
        monkeypatch.setattr(jobs.settings, "public_base_url", "https://1112.ptgs.ru")
        ids = await seed(factory)
        async with factory() as session:
            message = await MessageRepository(session).add(
                TicketMessage(
                    ticket_id=ids["ticket_id"],
                    author_employee_id=ids["employee_id"],
                    body="Не помогло",
                )
            )
            message_id = message.id
            await session.commit()

        await jobs.send_message(str(ids["ticket_id"]), str(message_id))

        mail = reset_smtp.calls[0]
        assert mail["to"] == "petrov@corp.local"
        assert "сообщение по заявке" in mail["subject"]
        assert "Иванов Иван" in mail["text"]
        assert "Не помогло" in mail["text"]
        assert (
            f"Открыть заявку: https://1112.ptgs.ru/workspace/?ticket={ids['ticket_id']}"
            in mail["text"]
        )

    async def test_status_change_goes_to_applicant(self, factory, reset_smtp, monkeypatch) -> None:
        monkeypatch.setattr(jobs.settings, "public_base_url", "https://1112.ptgs.ru")
        ids = await seed(factory)

        await jobs.send_status_changed(str(ids["ticket_id"]), "new", "in_progress")

        mail = reset_smtp.calls[0]
        assert mail["to"] == "ivanov@corp.local"
        assert "new → in_progress" in mail["text"]
        assert "Пётр Петров" in mail["text"]
        assert f"Открыть заявку: https://1112.ptgs.ru/?ticket={ids['ticket_id']}" in mail["text"]

    async def test_status_change_without_assignee(self, factory, reset_smtp) -> None:
        ids = await seed(factory, assign_ticket=False)

        await jobs.send_status_changed(str(ids["ticket_id"]), "in_progress", "closed")

        mail = reset_smtp.calls[0]
        assert "ещё не назначен" in mail["text"]

    async def test_smtp_credentials_reach_the_client(self, factory, reset_smtp) -> None:
        ids = await seed(factory)

        await jobs.send_ticket_created(str(ids["ticket_id"]))

        # Клиент получает транспортный конфиг; it_email — правило маршрутизации,
        # оно проверено адресатом в test_new_ticket_goes_to_it_mailbox.
        config = SmtpRecorder.last_config
        assert config.host == SMTP_HOST
        assert config.port == 587
        assert config.encryption is SMTPEncryption.STARTTLS
        assert config.password == "smtp-secret"  # расшифровано самим заданием
        assert config.from_email == "helpdesk@corp.local"


class TestSessionIsolation:
    async def test_job_opens_its_own_session(
        self, factory, sessions: list[AsyncSession], reset_smtp
    ) -> None:
        ids = await seed(factory)
        seed_session = ids["seed_session"]
        sessions.clear()

        await jobs.send_ticket_created(str(ids["ticket_id"]))

        assert len(sessions) == 1, "задание обязано открыть ровно одну свою сессию"
        assert sessions[0] is not seed_session

    async def test_request_session_is_not_used_even_when_still_open(
        self, factory, sessions: list[AsyncSession], reset_smtp
    ) -> None:
        """Пока request-сессия открыта и не закоммичена, задание её не видит."""
        async with factory() as open_session:
            await CategoryRepository(open_session).add(Category(name="Ещё"))
            sessions.clear()

            # Заведомо неизвестный id: задание обязано прочитать БД своей сессией,
            # незакоммиченные данные открытой request-сессии оно не видит.
            await jobs.send_ticket_created(str(UUID(int=0)))

        assert reset_smtp.calls == []
        assert len(sessions) == 1


class TestNothingBreaks:
    async def test_missing_smtp_config_is_a_warning_not_an_error(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        ids = await seed(factory, smtp_config={})

        with caplog.at_level("DEBUG"):
            await jobs.send_ticket_created(str(ids["ticket_id"]))

        assert reset_smtp.calls == []
        assert "notification skipped" in caplog.text

    async def test_smtp_without_from_is_skipped(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        ids = await seed(
            factory,
            smtp_config={"host": SMTP_HOST, "from_email": "", "it_email": IT_EMAIL},
        )

        with caplog.at_level("DEBUG"):
            await jobs.send_ticket_created(str(ids["ticket_id"]))

        assert reset_smtp.calls == []

    async def test_empty_it_mailbox_is_skipped(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        ids = await seed(factory, it_email="")

        with caplog.at_level("DEBUG"):
            await jobs.send_ticket_created(str(ids["ticket_id"]))

        assert reset_smtp.calls == []
        assert "recipient is empty" in caplog.text

    async def test_smtp_without_it_mailbox_still_sends_answers(self, factory, reset_smtp) -> None:
        """Пустой it_email глушит только письмо о новой заявке."""
        ids = await seed(factory, it_email="")
        async with factory() as session:
            message = await MessageRepository(session).add(
                TicketMessage(
                    ticket_id=ids["ticket_id"], author_user_id=ids["engineer_id"], body="x"
                )
            )
            message_id = message.id
            await session.commit()

        await jobs.send_message(str(ids["ticket_id"]), str(message_id))

        assert reset_smtp.calls[0]["to"] == "ivanov@corp.local"

    async def test_applicant_without_email_is_skipped(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        ids = await seed(factory, employee_email=None)
        async with factory() as session:
            message = await MessageRepository(session).add(
                TicketMessage(
                    ticket_id=ids["ticket_id"], author_user_id=ids["engineer_id"], body="x"
                )
            )
            message_id = message.id
            await session.commit()

        with caplog.at_level("DEBUG"):
            await jobs.send_message(str(ids["ticket_id"]), str(message_id))

        assert reset_smtp.calls == []
        assert "recipient is empty" in caplog.text

    async def test_unassigned_ticket_skips_applicant_message(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        ids = await seed(factory, assign_ticket=False)
        async with factory() as session:
            message = await MessageRepository(session).add(
                TicketMessage(
                    ticket_id=ids["ticket_id"], author_employee_id=ids["employee_id"], body="x"
                )
            )
            message_id = message.id
            await session.commit()

        with caplog.at_level("DEBUG"):
            await jobs.send_message(str(ids["ticket_id"]), str(message_id))

        assert reset_smtp.calls == []

    async def test_smtp_failure_on_ticket_created_is_swallowed(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        ids = await seed(factory)
        reset_smtp.error = ConnectionError("smtp down")

        with caplog.at_level("WARNING"):
            assert await jobs.send_ticket_created(str(ids["ticket_id"])) is None

        assert "notification to" in caplog.text and "failed" in caplog.text

    async def test_smtp_failure_on_message_is_swallowed(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        ids = await seed(factory)
        async with factory() as session:
            message = await MessageRepository(session).add(
                TicketMessage(
                    ticket_id=ids["ticket_id"], author_employee_id=ids["employee_id"], body="x"
                )
            )
            message_id = message.id
            await session.commit()
        reset_smtp.error = OSError("connection reset")

        with caplog.at_level("WARNING"):
            assert await jobs.send_message(str(ids["ticket_id"]), str(message_id)) is None

        assert "failed" in caplog.text

    async def test_smtp_failure_on_status_is_swallowed(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        ids = await seed(factory)
        reset_smtp.error = RuntimeError("boom")

        with caplog.at_level("WARNING"):
            assert await jobs.send_status_changed(str(ids["ticket_id"]), "new", "closed") is None

        assert "failed" in caplog.text

    @pytest.mark.parametrize("bad", ["", "не-uuid", "12345678-1234-1234-1234-1234567890", None])
    async def test_garbage_ids_are_ignored(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture, bad: Any
    ) -> None:
        with caplog.at_level("DEBUG"):
            await jobs.send_ticket_created(bad)  # type: ignore[arg-type]

        assert reset_smtp.calls == []
        assert "bad ticket id" in caplog.text

    async def test_unknown_ticket_is_ignored(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        import uuid

        with caplog.at_level("DEBUG"):
            await jobs.send_ticket_created(str(uuid.uuid4()))

        assert reset_smtp.calls == []
        assert "not found" in caplog.text

    async def test_unknown_message_is_ignored(
        self, factory, reset_smtp, caplog: pytest.LogCaptureFixture
    ) -> None:
        import uuid

        ids = await seed(factory)

        with caplog.at_level("DEBUG"):
            await jobs.send_message(str(ids["ticket_id"]), str(uuid.uuid4()))

        assert reset_smtp.calls == []
        assert "message" in caplog.text


class TestBodyHygiene:
    async def test_long_description_is_truncated(self, factory, reset_smtp) -> None:
        ids = await seed(factory)
        async with factory() as session:
            ticket = await session.get(Ticket, ids["ticket_id"])
            ticket.description = "д" * 5000
            await session.commit()

        await jobs.send_ticket_created(str(ids["ticket_id"]))

        body = reset_smtp.calls[0]["text"]
        assert "…" in body
        assert len(body) < 1200

    async def test_message_excerpt_is_bounded(self, factory, reset_smtp) -> None:
        ids = await seed(factory)
        async with factory() as session:
            message = await MessageRepository(session).add(
                TicketMessage(
                    ticket_id=ids["ticket_id"],
                    author_employee_id=ids["employee_id"],
                    body="е" * 3000,
                )
            )
            message_id = message.id
            await session.commit()

        await jobs.send_message(str(ids["ticket_id"]), str(message_id))

        assert "…" in reset_smtp.calls[0]["text"]
        assert len(reset_smtp.calls[0]["text"]) < 1200
