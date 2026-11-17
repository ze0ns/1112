"""Схемы Pydantic: валидация ввода, сериализация связей, отсутствие секретов."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.core.pagination import PageParams
from app.infrastructure.db.models import (
    ADConfiguration,
    Category,
    Employee,
    SMTPConfiguration,
    SMTPEncryption,
    Ticket,
    TicketAction,
    TicketAttachment,
    TicketLog,
    TicketMessage,
    TicketStatus,
    User,
    UserRole,
)
from app.schemas import (
    AttachmentRead,
    CategoryCreate,
    CategoryRead,
    EmployeeRead,
    EmployeeUpdate,
    LDAPConfigRead,
    LDAPConfigUpdate,
    LogRead,
    MeResponse,
    MessageCreate,
    MessageRead,
    Page,
    SMTPConfigRead,
    SMTPConfigUpdate,
    SMTPTestRequest,
    TicketCreate,
    TicketDetail,
    TicketRead,
    TokenResponse,
    UserCreate,
    UserRead,
    UserUpdate,
    normalize_email,
)

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


def make_ticket(**overrides: object) -> Ticket:
    """Транзиентный объект со связями: схемы читают атрибуты, БД не нужна."""
    author = Employee(
        id=uuid.uuid4(),
        username="ivanov",
        first_name="Иван",
        last_name="Иванов",
        email="ivanov@corp.local",
        department="Бухгалтерия",
        is_active=True,
    )
    engineer = User(
        id=uuid.uuid4(),
        login="petrov",
        hashed_password="x" * 60,
        full_name="Пётр Петров",
        role=UserRole.ENGINEER,
        is_active=True,
    )
    category = Category(id=uuid.uuid4(), name="Оборудование", is_active=True)
    message_from_author = TicketMessage(
        id=uuid.uuid4(),
        ticket_id=uuid.uuid4(),
        author_employee=author,
        body="Не печатает",
        created_at=NOW,
    )
    answer = TicketMessage(
        id=uuid.uuid4(),
        ticket_id=message_from_author.ticket_id,
        author_user=engineer,
        body="Готово",
        created_at=NOW,
        attachments=[
            TicketAttachment(
                id=uuid.uuid4(),
                ticket_id=message_from_author.ticket_id,
                message_id=message_from_author.id,
                filename="log.txt",
                stored_path="2026/11/secret-uuid.txt",
                content_type="text/plain",
                size_bytes=123,
                created_at=NOW,
            )
        ],
    )
    log = TicketLog(
        id=uuid.uuid4(),
        ticket_id=message_from_author.ticket_id,
        action=TicketAction.CREATED,
        text="Тикет создан",
        details={"subject": "Не печатает"},
        created_at=NOW,
    )
    data: dict[str, object] = {
        "id": uuid.uuid4(),
        "number": 7,
        "subject": "Не печатает принтер",
        "description": "Принтер 3 этаж",
        "status": TicketStatus.IN_PROGRESS,
        "category": category,
        "employee": author,
        "assignee": engineer,
        "created_at": NOW,
        "updated_at": NOW,
        "closed_at": None,
        "messages": [message_from_author, answer],
        "logs": [log],
        "attachments": list(answer.attachments),
    }
    data.update(overrides)
    return Ticket(**data)  # type: ignore[arg-type]


class TestEmailRule:
    """Внутренний адрес должен жить: special-use зоны вроде ``.local`` — норма."""

    @pytest.mark.parametrize(
        "address",
        [
            "it@corp.local",
            "  IT@Corp.Local  ",
            "ivanov@corp.local",
            "o'brien@mail.corp.local",
            "a.b+c@sub.corp.local",
            "иван@corp.local",
            "",
        ],
    )
    def test_accepted(self, address: str) -> None:
        assert normalize_email(address) == address.strip().lower()

    @pytest.mark.parametrize(
        "address",
        [
            "no-at-sign",
            "a@b",
            "a@b@c",
            "two@@b.com",
            "@b.com",
            "a b@corp.local",
            "a@b..com",
            "a@b c",
        ],
    )
    def test_rejected(self, address: str) -> None:
        with pytest.raises(ValueError, match="e-mail|слишком"):
            normalize_email(address)

    def test_overlong_address(self) -> None:
        with pytest.raises(ValueError, match="слишком длинный"):
            normalize_email("a" * 250 + "@corp.local")

    def test_user_email_uses_the_same_rule(self) -> None:
        user = UserCreate(
            login="engineer1", password="quite-long-pass", full_name="И", email="Ivan@Corp.Local"
        )
        assert user.email == "ivan@corp.local"
        assert (
            UserCreate(login="engineer1", password="quite-long-pass", full_name="И", email="").email
            is None
        )
        with pytest.raises(ValidationError):
            UserCreate(login="engineer1", password="quite-long-pass", full_name="И", email="a@b")


class TestInputValidation:
    def test_valid_ticket_create(self) -> None:
        created = TicketCreate(
            subject="Не работает сканер", description="Сканирует полосами", category_id=uuid.uuid4()
        )
        assert created.subject == "Не работает сканер"

    @pytest.mark.parametrize(
        "subject",
        ["", "  ", "ab", "x" * 201, None],
    )
    def test_subject_bounds(self, subject: object) -> None:
        with pytest.raises(ValidationError):
            TicketCreate(subject=subject, description="ок", category_id=uuid.uuid4())

    @pytest.mark.parametrize("description", ["", "   ", "x" * 10001, None])
    def test_description_bounds(self, description: object) -> None:
        with pytest.raises(ValidationError):
            TicketCreate(
                subject="нормальная тема", description=description, category_id=uuid.uuid4()
            )

    def test_category_id_must_be_uuid(self) -> None:
        with pytest.raises(ValidationError):
            TicketCreate(subject="тема ок", description="текст", category_id="not-a-uuid")

    def test_extra_fields_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match="Extra inputs"):
            TicketCreate(
                subject="тема тема",
                description="текст",
                category_id=uuid.uuid4(),
                status="closed",
            )

    @pytest.mark.parametrize("body", ["", "   ", "x" * 10001])
    def test_message_body_bounds(self, body: str) -> None:
        with pytest.raises(ValidationError):
            MessageCreate(body=body)

    def test_message_body_ok(self) -> None:
        assert MessageCreate(body="  текст  ").body == "текст"

    @pytest.mark.parametrize("password", ["", "123456789", "x" * 73])
    def test_password_length_rule(self, password: str) -> None:
        with pytest.raises(ValidationError):
            UserCreate(login="engineer1", password=password, full_name="И. И. Иванов")

    @pytest.mark.parametrize(
        "login",
        ["ab", "a" * 65, "иванов", "ivan ov", "ivan/ov", "ivan@ov", ""],
    )
    def test_login_pattern(self, login: str) -> None:
        with pytest.raises(ValidationError):
            UserCreate(login=login, password="quite-long-pass", full_name="И. И. Иванов")

    def test_login_is_normalized_and_role_typed(self) -> None:
        user = UserCreate(login="Petrov.P", password="quite-long-pass", full_name=" Пётр ")
        assert user.login == "petrov.p"
        assert user.role is UserRole.ENGINEER
        assert user.full_name == "Пётр"

    def test_user_update_allows_partial_and_rejects_empty_password(self) -> None:
        assert UserUpdate(is_active=False).model_dump(exclude_unset=True) == {"is_active": False}
        with pytest.raises(ValidationError):
            UserUpdate(password="short")

    def test_category_name_required(self) -> None:
        assert CategoryCreate(name="Сеть").name == "Сеть"
        with pytest.raises(ValidationError):
            CategoryCreate(name="")
        with pytest.raises(ValidationError):
            CategoryCreate(name="x" * 101)


def ldap_config(**overrides: object) -> ADConfiguration:
    data: dict[str, object] = {
        "id": 1,
        "host": "dc01.corp.local",
        "port": 636,
        "use_ssl": True,
        "base_dn": "OU=Staff,DC=corp,DC=local",
        "bind_dn": "CN=svc-helpdesk,OU=Service,DC=corp,DC=local",
        "user_filter": "(&(objectClass=user)(sAMAccountName=*))",
        "bind_password_encrypted": "gAAAA",
    }
    data.update(overrides)
    return ADConfiguration(**data)  # type: ignore[arg-type]


def smtp_config(**overrides: object) -> SMTPConfiguration:
    data: dict[str, object] = {
        "id": 1,
        "host": "mail.corp.local",
        "port": 587,
        "encryption": SMTPEncryption.STARTTLS,
        "from_email": "helpdesk@corp.local",
        "it_email": "it-queue@corp.local",
        "timeout": 15,
        "password_encrypted": "gAAAA",
    }
    data.update(overrides)
    return SMTPConfiguration(**data)  # type: ignore[arg-type]


class TestConfigSchemas:
    def test_ldap_read_replaces_secret_with_flag(self) -> None:
        dumped = LDAPConfigRead.model_validate(ldap_config()).model_dump()

        assert dumped["bind_password_set"] is True
        assert "bind_password_encrypted" not in dumped
        assert "gAAAA" not in str(dumped)

    def test_ldap_read_without_secret(self) -> None:
        assert (
            LDAPConfigRead.model_validate(
                ldap_config(bind_password_encrypted=None)
            ).bind_password_set
            is False
        )

    def test_ldap_read_from_plain_dict(self) -> None:
        """Сервис может отдать и dict: схема одинаково прячет секрет."""
        read = LDAPConfigRead.model_validate(
            {
                "host": "dc01",
                "port": 389,
                "use_ssl": False,
                "base_dn": "DC=corp,DC=local",
                "bind_dn": "CN=svc",
                "user_filter": "(objectClass=user)",
                "bind_password_encrypted": "gAAAA",
            }
        )
        assert read.bind_password_set is True
        assert "bind_password_encrypted" not in read.model_dump()

    def test_smtp_read_replaces_secret_with_flag(self) -> None:
        dumped = SMTPConfigRead.model_validate(smtp_config()).model_dump()

        assert dumped["password_set"] is True
        assert "password_encrypted" not in dumped
        assert "gAAAA" not in str(dumped)

    def test_ldap_update_requires_a_change(self) -> None:
        with pytest.raises(ValidationError, match="хотя бы один"):
            LDAPConfigUpdate()
        assert LDAPConfigUpdate(host="dc02").model_dump(exclude_unset=True) == {"host": "dc02"}

    def test_ldap_update_keeps_tristate_password(self) -> None:
        """None = не менять, "" = очистить — схема обязана это различать."""
        assert LDAPConfigUpdate(host="dc", bind_password=None).model_dump(exclude_unset=True) == {
            "host": "dc",
            "bind_password": None,
        }
        assert LDAPConfigUpdate(bind_password="").bind_password == ""

    def test_port_and_timeout_bounds(self) -> None:
        for payload in ({"port": 0}, {"port": 70000}, {"timeout": 0}, {"timeout": 600}):
            with pytest.raises(ValidationError):
                SMTPConfigUpdate(**payload)

    @pytest.mark.parametrize(
        "address", ["not-an-email", "a@b@c", "x" * 300, "a b@corp.local", "a@b", "a@@b", "@b.com"]
    )
    def test_smtp_emails_validated(self, address: str) -> None:
        with pytest.raises(ValidationError):
            SMTPConfigUpdate(from_email=address)

    def test_empty_email_is_clearing_not_an_error(self) -> None:
        """``""`` — «очистить», ``None`` — «не менять»: три состояния различимы."""
        assert SMTPConfigUpdate(from_email="").from_email == ""
        assert SMTPConfigUpdate(it_email=None).model_dump(exclude_unset=True) == {"it_email": None}

    def test_smtp_email_normalization_and_partial_blank_allowed(self) -> None:
        update = SMTPConfigUpdate(from_email="  IT@Corp.Local ", it_email="")
        assert update.from_email == "it@corp.local"
        assert update.it_email == ""

    def test_smtp_test_request(self) -> None:
        assert SMTPTestRequest(to_email="  Admin@Corp.Local ").to_email == "admin@corp.local"
        for bad in ("", "   ", "nope", "a@b", "a@b@c"):
            with pytest.raises(ValidationError):
                SMTPTestRequest(to_email=bad)


class TestOutputSerialization:
    def test_ticket_read_has_no_children(self) -> None:
        assert set(TicketRead.model_fields) == {
            "id",
            "number",
            "subject",
            "status",
            "category",
            "employee",
            "assignee_id",
            "assignee",
            "created_at",
            "updated_at",
            "closed_at",
            "worked_hours",
        }

    def test_ticket_detail_serializes_nested_relations(self) -> None:
        ticket = make_ticket()

        detail = TicketDetail.model_validate(ticket)
        payload = detail.model_dump(mode="json")

        assert payload["employee"]["display_name"] == "Иванов Иван"
        assert payload["assignee"]["full_name"] == "Пётр Петров"
        assert payload["category"]["name"] == "Оборудование"
        assert payload["status"] == "in_progress"
        assert len(payload["messages"]) == 2
        assert payload["messages"][0]["author_kind"] == "employee"
        assert payload["messages"][1]["author_kind"] == "user"
        assert payload["messages"][1]["author_name"] == "Пётр Петров"
        assert payload["messages"][1]["attachments"][0]["filename"] == "log.txt"
        assert payload["logs"][0]["action"] == "created"

    def test_attachment_read_never_exposes_storage_path(self) -> None:
        dumped = AttachmentRead.model_validate(make_ticket().attachments[0]).model_dump()
        assert "stored_path" not in dumped
        assert "2026/11/secret-uuid.txt" not in str(dumped)

    def test_log_read_exposes_no_internal_details(self) -> None:
        assert set(LogRead.model_fields) == {"id", "action", "text", "created_at"}

    def test_message_without_author_is_system(self) -> None:
        read = MessageRead(
            id=uuid.uuid4(), body="авто", created_at=NOW, author_employee=None, author_user=None
        )
        assert read.author_kind == "system"
        assert read.author_name == "Система"

    def test_employee_read_full_profile(self) -> None:
        employee = Employee(
            id=uuid.uuid4(),
            username="smirnov",
            first_name="",
            last_name="",
            is_active=False,
            last_synced_at=NOW,
        )
        read = EmployeeRead.model_validate(employee)
        assert read.display_name == "smirnov"
        assert read.is_active is False
        assert read.last_synced_at == NOW

    def test_user_read_has_no_password_fields(self) -> None:
        user = User(
            id=uuid.uuid4(),
            login="odmin",
            hashed_password="x" * 60,
            full_name="Admin",
            role=UserRole.ADMIN,
            is_active=True,
        )
        dumped = UserRead.model_validate(user).model_dump()
        assert dumped["role"] == "admin"
        assert "hashed_password" not in dumped and "password" not in str(dumped)

    def test_me_and_token_responses(self) -> None:
        from app.core.security import Principal

        principal = Principal(id=uuid.uuid4(), kind="user", role="admin", name="Admin")
        me = MeResponse.model_validate(principal)
        assert me.kind == "user" and me.role == "admin"

        token = TokenResponse(access_token="a.b.c", expires_in=43200)
        assert token.token_type == "bearer"


class TestNoSecretFieldsAnywhere:
    @pytest.mark.parametrize(
        "schema",
        [
            AttachmentRead,
            CategoryCreate,
            EmployeeRead,
            LDAPConfigRead,
            LogRead,
            MessageRead,
            SMTPConfigRead,
            TicketDetail,
            TicketRead,
            UserRead,
        ],
    )
    def test_read_schemas_have_no_secret_columns(self, schema: type) -> None:
        forbidden = ("password", "secret", "encrypted", "token", "stored_path")
        offenders = [
            name for name in schema.model_fields if any(word in name for word in forbidden)
        ]
        # password_set/bind_password_set — разрешённые флаги, а не значения
        assert [name for name in offenders if not name.endswith("_set")] == []

    def test_no_orm_mode_leftovers(self) -> None:
        """Только v2-синтаксис: orm_mode/class Config — признак v1-кода."""
        for schema in (TicketRead, TicketDetail, MessageRead, EmployeeRead, UserRead, CategoryRead):
            assert schema.model_config.get("from_attributes") is True
        for schema in (TicketCreate, CategoryCreate, UserCreate, LDAPConfigUpdate, SMTPTestRequest):
            assert "orm_mode" not in schema.model_config


class TestPageSchema:
    def test_build_from_repository_result(self) -> None:
        page = Page[TicketRead].build(
            items=[TicketRead.model_validate(make_ticket())],
            total=57,
            params=PageParams(page=50, size=1000),
        )
        assert page.page == 50
        assert page.size == 100  # сжатие PageParams сохранено в ответе
        assert page.total == 57
        assert len(page.items) == 1

    def test_page_rejects_bad_bounds(self) -> None:
        with pytest.raises(ValidationError):
            Page[TicketRead](items=[], total=-1, page=1, size=20)
        with pytest.raises(ValidationError):
            Page[TicketRead](items=[], total=1, page=0, size=20)
        with pytest.raises(ValidationError):
            Page[TicketRead](items=[], total=1, page=1, size=101)


class TestEmployeeUpdateSchema:
    """Карточку сотрудника правит администратор частичным payload'ом.

    Отсутствующее поле не трогается; пустая строка — «очистить». Логин и
    активность приходят из AD, поэтому в схеме запрещены.
    """

    def test_empty_payload_is_valid_and_touches_nothing(self) -> None:
        payload = EmployeeUpdate()

        assert payload.organization is None
        assert payload.sort_order is None  # omission — поле не трогается

    def test_employee_read_serializes_order_zero_for_transient(self) -> None:
        employee = Employee(
            id=uuid.uuid4(),
            username="pupkin",
            first_name="",
            last_name="",
            is_active=True,
        )
        read = EmployeeRead.model_validate(employee)

        assert read.organization is None
        assert read.sort_order == 0  # транзиентный None -> «не задан»

    def test_organization_blank_clears_and_strips(self) -> None:
        assert EmployeeUpdate(organization="   ").organization is None
        assert EmployeeUpdate(organization="  Альфа  ").organization == "Альфа"

    def test_organization_length_is_capped_at_255(self) -> None:
        with pytest.raises(ValidationError):
            EmployeeUpdate(organization="а" * 256)
        assert EmployeeUpdate(organization="а" * 255).organization == "а" * 255

    def test_sort_order_bounds_are_enforced(self) -> None:
        for bad in (-1, 101):
            with pytest.raises(ValidationError):
                EmployeeUpdate(sort_order=bad)
        assert EmployeeUpdate(sort_order=0).sort_order == 0
        assert EmployeeUpdate(sort_order=100).sort_order == 100

    def test_sort_order_null_or_blank_clears(self) -> None:
        """Явный null или пустая строка формы — «порядок не задан» (0)."""
        assert EmployeeUpdate(sort_order=None).sort_order == 0
        assert EmployeeUpdate(sort_order="").sort_order == 0
        assert EmployeeUpdate(sort_order="  ").sort_order == 0

    def test_sort_order_accepts_numeric_string(self) -> None:
        # Форма шлёт строку; сервер coerces в int.
        assert EmployeeUpdate(sort_order="42").sort_order == 42

    def test_extra_fields_are_forbidden(self) -> None:
        for bad in ({"username": "ivanov"}, {"is_active": False}):
            with pytest.raises(ValidationError):
                EmployeeUpdate(**bad)
