"""SettingsService, EmployeeSyncService и CLI.

Сеть не используется: ``LDAPClient`` и ``SMTPClient`` подменяются фейками.
Путь с ошибкой синхронизации проверяется на **отдельном движке с настоящими
коммитами** — только так видно, что частичные записи действительно откатываются.
"""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.cli as cli_module
from app.core.crypto import encrypt_secret
from app.core.exceptions import IntegrationError, NotFound
from app.infrastructure.db.models import (
    ADConfiguration,
    Employee,
    PhonebookNode,
    SMTPConfiguration,
    User,
)
from app.infrastructure.ldap.client import LDAPUser
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.smtp.client import SMTPConfigData
from app.schemas import LDAPConfigUpdate, SMTPConfigUpdate
from app.services import employee_sync as sync_module
from app.services import settings as settings_module
from app.services.employee_sync import EmployeeSyncService, SyncResult
from app.services.settings import SettingsService

AD_SECRET = "domain-s3cret"
SMTP_SECRET = "smtp-s3cret"
LDAP_TABLES = (
    "ticket_attachments",
    "ticket_logs",
    "ticket_messages",
    "tickets",
    "phonebook_nodes",
    "employees",
    "ad_configuration",
    "smtp_configuration",
    "categories",
    "users",
)


def ad_values(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "host": "dc01.corp.local",
        "port": 636,
        "use_ssl": True,
        "base_dn": "OU=Staff,DC=corp,DC=local",
        "bind_dn": "CN=svc-helpdesk,OU=Service,DC=corp,DC=local",
        "bind_password_encrypted": encrypt_secret(AD_SECRET),
        "user_filter": "(&(objectClass=user)(sAMAccountName=*))",
    }
    data.update(overrides)
    return data


def smtp_values(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "host": "mail.corp.local",
        "port": 465,
        "encryption": "ssl",
        "username": "helpdesk@corp.local",
        "password_encrypted": encrypt_secret(SMTP_SECRET),
        "from_email": "helpdesk@corp.local",
        "it_email": "it-queue@corp.local",
        "timeout": 20,
    }
    data.update(overrides)
    return data


def ldap_user(**overrides: Any) -> LDAPUser:
    data: dict[str, Any] = {
        "username": "ivanov",
        "email": "ivanov@corp.local",
        "first_name": "Иван",
        "last_name": "Иванов",
        "department": "Бухгалтерия",
        "phone": "+7 495 111",
        "is_active": True,
    }
    data.update(overrides)
    return LDAPUser(**data)


class DirectoryController:
    def __init__(self) -> None:
        self.users: list[LDAPUser] = []
        self.error: Exception | None = None
        self.configs: list[Any] = []
        self.threads: list[str] = []
        self.calls = 0

    @property
    def clients_created(self) -> int:
        return len(self.configs)


@pytest.fixture
def directory(monkeypatch: pytest.MonkeyPatch) -> DirectoryController:
    controller = DirectoryController()

    class FakeLDAPClient:
        def __init__(self, config: Any) -> None:
            controller.configs.append(config)

        def fetch_all(self) -> list[LDAPUser]:
            controller.calls += 1
            controller.threads.append(threading.current_thread().name)
            if controller.error:
                raise controller.error
            return controller.users

        def fetch_one(self, username: str) -> LDAPUser | None:  # pragma: no cover
            return next((u for u in controller.users if u.username == username), None)

    monkeypatch.setattr(sync_module, "LDAPClient", FakeLDAPClient)
    return controller


class SmtpController:
    def __init__(self) -> None:
        self.configs: list[SMTPConfigData] = []
        self.sent: list[dict[str, Any]] = []
        self.error: Exception | None = None

    @property
    def last(self) -> SMTPConfigData:
        return self.configs[-1]


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> SmtpController:
    controller = SmtpController()

    class FakeSMTPClient:
        def __init__(self, config: SMTPConfigData) -> None:
            controller.configs.append(config)

        async def send(self, to: Any, subject: str, text: str, html: str | None = None) -> str:
            if controller.error:
                raise controller.error
            controller.sent.append({"to": to, "subject": subject, "text": text, "html": html})
            return "<test-message-id@corp.local>"

    monkeypatch.setattr(settings_module, "SMTPClient", FakeSMTPClient)
    return controller


@pytest.fixture
def settings_service(session: AsyncSession) -> SettingsService:
    return SettingsService(session, ConfigRepository(session))


@pytest.fixture
def sync_service(session: AsyncSession) -> EmployeeSyncService:
    return EmployeeSyncService(session, EmployeeRepository(session), ConfigRepository(session))


@pytest.fixture
def commits(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    state = {"count": 0}

    async def _counting_commit(*args: Any, **kwargs: Any) -> None:
        state["count"] += 1

    monkeypatch.setattr(session, "commit", _counting_commit)
    return state


class TestSecretsAreEncryptedAtRest:
    async def test_ldap_password_is_stored_encrypted(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        read = await settings_service.update_ldap(
            LDAPConfigUpdate(host="dc02.corp.local", bind_password=AD_SECRET)
        )

        stored = await session.scalar(select(ADConfiguration))
        assert stored is not None
        assert stored.host == "dc02.corp.local"
        assert stored.bind_password_encrypted != AD_SECRET
        assert stored.bind_password_encrypted.startswith("gAAAAA")
        assert read.bind_password_set is True
        assert "bind_password_encrypted" not in read.model_dump()
        assert AD_SECRET not in str(read.model_dump())

    async def test_blank_password_keeps_the_old_one(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        await settings_service.update_ldap(
            LDAPConfigUpdate(**{"host": "dc", "bind_password": AD_SECRET})
        )
        before = (await session.scalar(select(ADConfiguration))).bind_password_encrypted

        after_none = await settings_service.update_ldap(LDAPConfigUpdate(host="dc-new"))
        after_blank = await settings_service.update_ldap(
            LDAPConfigUpdate(host="dc-newer", bind_password="")
        )
        stored = await session.scalar(select(ADConfiguration))

        assert stored.bind_password_encrypted == before
        assert after_none.bind_password_set is True
        assert after_blank.bind_password_set is True

    async def test_new_password_replaces_the_old_one(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        await settings_service.update_ldap(LDAPConfigUpdate(bind_password=AD_SECRET))
        before = (await session.scalar(select(ADConfiguration))).bind_password_encrypted

        await settings_service.update_ldap(LDAPConfigUpdate(bind_password="another-long-secret"))
        stored = await session.scalar(select(ADConfiguration))

        assert stored.bind_password_encrypted != before

    async def test_empty_user_filter_falls_back_to_default(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        from app.infrastructure.ldap.client import DEFAULT_USER_FILTER

        await settings_service.update_ldap(LDAPConfigUpdate(user_filter="   "))

        stored = await session.scalar(select(ADConfiguration))
        assert stored.user_filter == DEFAULT_USER_FILTER

    async def test_smtp_password_is_stored_encrypted(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        read = await settings_service.update_smtp(
            SMTPConfigUpdate(
                host="mail2.corp.local",
                from_email="helpdesk@corp.local",
                password=SMTP_SECRET,
            )
        )
        stored = await session.scalar(select(SMTPConfiguration))

        assert stored.password_encrypted != SMTP_SECRET
        assert stored.password_encrypted.startswith("gAAAAA")
        assert read.password_set is True
        assert SMTP_SECRET not in str(read.model_dump())

    async def test_port_validation_happens_before_write(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        with pytest.raises(ValidationError):
            LDAPConfigUpdate(port=70000)
        with pytest.raises(ValidationError):
            SMTPConfigUpdate(port=0)
        assert await session.scalar(select(ADConfiguration)) is None


class TestConnectionData:
    async def test_ldap_connection_decrypts_for_internal_callers(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())

        data = await settings_service.ldap_connection()

        assert data.host == "dc01.corp.local"
        assert data.port == 636
        assert data.use_ssl is True
        assert data.bind_password == AD_SECRET

    async def test_smtp_connection_decrypts_and_types_encryption(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        await ConfigRepository(session).upsert_smtp(smtp_values())

        data = await settings_service.smtp_connection()

        assert data.encryption.value == "ssl"
        assert data.password == SMTP_SECRET
        assert data.timeout == 20.0

    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param({"host": ""}, id="no-host"),
            pytest.param({"base_dn": ""}, id="no-base-dn"),
            pytest.param({"bind_dn": ""}, id="no-bind-dn"),
            pytest.param({"bind_password_encrypted": None}, id="no-secret"),
        ],
    )
    async def test_incomplete_ad_is_502(
        self, settings_service: SettingsService, session: AsyncSession, overrides: dict[str, Any]
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values(**overrides))
        with pytest.raises(IntegrationError):
            await settings_service.ldap_connection()

    async def test_missing_rows_are_502_without_creating_them(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        with pytest.raises(IntegrationError, match="не настроен"):
            await settings_service.ldap_connection()
        with pytest.raises(IntegrationError, match="не настроен"):
            await settings_service.smtp_connection()
        assert await session.scalar(select(ADConfiguration)) is None
        assert await session.scalar(select(SMTPConfiguration)) is None

    async def test_rotated_key_is_502(
        self, settings_service: SettingsService, session: AsyncSession
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values(bind_password_encrypted=" битый-токен"))
        with pytest.raises(IntegrationError, match="расшифровать"):
            await settings_service.ldap_connection()


class TestSendTestEmail:
    async def test_uses_decrypted_credentials(
        self, settings_service: SettingsService, session: AsyncSession, smtp: SmtpController
    ) -> None:
        await ConfigRepository(session).upsert_smtp(smtp_values())

        message_id = await settings_service.send_test_email("admin@corp.local")

        assert message_id == "<test-message-id@corp.local>"
        assert smtp.last.password == SMTP_SECRET
        assert smtp.last.from_email == "helpdesk@corp.local"
        assert smtp.sent[0]["to"] == "admin@corp.local"
        assert "тестовое" in smtp.sent[0]["subject"].lower()
        assert smtp.sent[0]["html"] and "<p>" in smtp.sent[0]["html"]

    async def test_unconfigured_smtp_does_not_touch_the_client(
        self, settings_service: SettingsService, smtp: SmtpController
    ) -> None:
        with pytest.raises(IntegrationError):
            await settings_service.send_test_email("admin@corp.local")
        assert smtp.configs == [] and smtp.sent == []

    async def test_server_failure_propagates_as_502(
        self, settings_service: SettingsService, session: AsyncSession, smtp: SmtpController
    ) -> None:
        await ConfigRepository(session).upsert_smtp(smtp_values())
        smtp.error = IntegrationError("Почтовый сервер недоступен: SMTPConnectError")

        with pytest.raises(IntegrationError):
            await settings_service.send_test_email("admin@corp.local")


class TestEmployeeSync:
    async def test_creates_updates_and_counts(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
        commits: dict[str, int],
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        existing = await employee_factory(username="petrov", department="Цех")
        await employee_factory(
            username="unchanged", email="u@corp.local", first_name="У", last_name="Н"
        )
        directory.users = [
            ldap_user(username="ivanov", position="Бухгалтер"),
            ldap_user(username="petrov", department="Цех №2", position="Мастер", phone=None),
            ldap_user(
                username="unchanged",
                email="u@corp.local",
                first_name="У",
                last_name="Н",
                department=None,
                phone=None,
            ),
        ]

        result = await sync_service.sync_all()

        assert result.created == 1
        assert result.updated == 1
        assert result.unchanged == 1
        assert result.total == 3
        assert commits["count"] == 1
        assert existing.department == "Цех №2"
        assert existing.position == "Мастер"
        assert existing.last_synced_at is not None

    async def test_manual_fields_are_not_overwritten_by_ad(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        """Ручная правка администратора переживает проход каталога."""
        await ConfigRepository(session).upsert_ad(ad_values())
        existing = await employee_factory(
            username="petrov", department="Цех", phone="3081"
        )
        existing.manual_fields = ["department", "phone"]
        existing.messenger = "wa:+79001302020"
        directory.users = [
            ldap_user(
                username="petrov",
                department="Цех №2",
                phone="+7 495 999",
                email="petrov@corp.local",
            )
        ]

        result = await sync_service.sync_all()

        assert result.updated == 1
        assert existing.department == "Цех"
        assert existing.phone == "3081"
        assert existing.email == "petrov@corp.local"
        assert existing.messenger == "wa:+79001302020"

    async def test_manual_names_are_not_overwritten_by_ad(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        """Закреплённое ФИО переживает проход каталога (галочка «Не обновлять из AD»)."""
        await ConfigRepository(session).upsert_ad(ad_values())
        existing = await employee_factory(username="petrov")
        existing.manual_fields = ["first_name", "last_name"]
        directory.users = [
            ldap_user(username="petrov", first_name="Peter", last_name="Petrov")
        ]

        result = await sync_service.sync_all()

        # AD прислал другие ФИО, но закрепление их не перезаписало; остальные
        # поля синхронизация продолжает обновлять.
        assert result.updated == 1
        assert existing.first_name == "Ivan"
        assert existing.last_name == "Ivanov"
        assert existing.department == "Бухгалтерия"

    async def test_middle_name_from_cn_and_pinning(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        """Отчество из ``cn`` попадает в карточку; закрепление переживает проход."""
        await ConfigRepository(session).upsert_ad(ad_values())
        pinned = await employee_factory(username="petrov")
        pinned.manual_fields = ["middle_name"]
        directory.users = [
            ldap_user(username="ivanov", middle_name="Иванович"),
            ldap_user(
                username="petrov",
                first_name="Peter",
                last_name="Petrov",
                middle_name="Петрович",
            ),
        ]

        result = await sync_service.sync_all()

        # Новый сотрудник получил отчество из cn; закреплённое не перезаписано.
        assert result.created == 1 and result.updated == 1
        created = await EmployeeRepository(session).get_by_username("ivanov")
        assert created is not None and created.middle_name == "Иванович"
        # AD прислал «Петрович», но поле закреплено — пустое, как было.
        assert pinned.middle_name == ""

    async def test_reads_the_whole_directory_in_one_query(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
        sql_log: list[str],
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        created = [await employee_factory(username=f"e{index}") for index in range(20)]
        # Профиль из AD точно совпадает с тем, что уже лежит в справочнике.
        directory.users = [
            ldap_user(
                username=employee.username,
                email=employee.email,
                first_name=employee.first_name,
                last_name=employee.last_name,
                department=employee.department,
                phone=employee.phone,
                is_active=employee.is_active,
            )
            for employee in created
        ]

        sql_log.clear()
        result = await sync_service.sync_all()

        employee_reads = [stmt for stmt in sql_log if "FROM employees" in stmt]
        assert result.unchanged == 20 and result.created == 0
        assert len(employee_reads) == 1, employee_reads

    async def test_search_runs_in_a_worker_thread(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        directory.users = [ldap_user()]

        await sync_service.sync_all()

        assert directory.threads and all(
            t != threading.main_thread().name for t in directory.threads
        )

    async def test_records_success_status(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
    ) -> None:
        await ConfigRepository(session).upsert_ad(
            ad_values(last_sync_status="error", last_sync_error="было")
        )
        directory.users = [ldap_user()]

        await sync_service.sync_all()

        stored = await session.scalar(select(ADConfiguration))
        assert stored.last_sync_status == "ok"
        assert stored.last_sync_error is None
        assert stored.last_sync_at is not None

    async def test_employees_missing_from_ad_are_untouched(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        outside = await employee_factory(username="outside_scope", is_active=True)
        directory.users = [ldap_user()]

        result = await sync_service.sync_all()

        assert result.outside_scope == 1
        assert outside.is_active is True
        stored = await session.scalar(select(Employee).where(Employee.username == "outside_scope"))
        assert stored is not None and stored.is_active is True

    async def test_deactivation_comes_from_uac_only(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        employee = await employee_factory(
            username="smirnov",
            first_name="Пётр",
            last_name="Смирнов",
            department="ИТ",
            phone=None,
            email=None,
            is_active=True,
        )
        directory.users = [
            ldap_user(
                username="smirnov",
                email=None,
                first_name="Пётр",
                last_name="Смирнов",
                department="ИТ",
                phone=None,
                is_active=False,
            )
        ]

        result = await sync_service.sync_all()

        assert result.deactivated == 1
        assert employee.is_active is False

    async def test_ldap_failure_raises_before_any_write(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        commits: dict[str, int],
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        directory.error = IntegrationError("Active Directory недоступен: LDAPSocketOpenError")

        with pytest.raises(IntegrationError):
            await sync_service.sync_all()

        assert await session.scalar(select(Employee)) is None
        assert commits["count"] == 0

    async def test_unconfigured_directory_never_creates_a_client(
        self, sync_service: EmployeeSyncService, directory: DirectoryController
    ) -> None:
        with pytest.raises(IntegrationError, match="не настроен"):
            await sync_service.sync_all()
        assert directory.clients_created == 0


class TestPhonebookRemoval:
    """«Удаление из справочника» = is_active=False + закрепление; возврат — restore."""

    async def test_remove_deactivates_and_pins(
        self, sync_service: EmployeeSyncService, session: AsyncSession, employee_factory
    ) -> None:
        person = await employee_factory(username="petrov")

        result = await sync_service.remove_from_phonebook(person.id, actor="odmin")

        assert result.is_active is False
        assert "is_active" in result.manual_fields
        stored = await session.scalar(select(Employee).where(Employee.username == "petrov"))
        assert stored is not None and stored.is_active is False

    async def test_remove_survives_an_ad_pass(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        """Закреплённое удаление переживает проход каталога (учётка активна в AD)."""
        await ConfigRepository(session).upsert_ad(ad_values())
        person = await employee_factory(username="petrov")
        await sync_service.remove_from_phonebook(person.id, actor="odmin")
        # Профиль AD совпадает с карточкой, кроме активности: только is_active
        # «приходит» из каталога, но поле закреплено — проход его не трогает.
        directory.users = [
            ldap_user(
                username="petrov",
                first_name=person.first_name,
                last_name=person.last_name,
                email=person.email,
                department=None,
                phone=None,
                is_active=True,
            )
        ]

        result = await sync_service.sync_all()

        assert person.is_active is False  # AD сказал «активен», но закрепление победил
        assert "is_active" in person.manual_fields
        assert result.unchanged == 1 and result.deactivated == 0

    async def test_restore_reactivates_and_unpins(
        self, sync_service: EmployeeSyncService, session: AsyncSession, employee_factory
    ) -> None:
        person = await employee_factory(username="petrov")
        await sync_service.remove_from_phonebook(person.id, actor="odmin")

        result = await sync_service.restore_to_phonebook(person.id, actor="odmin")

        assert result.is_active is True
        assert "is_active" not in result.manual_fields

    async def test_restore_is_idempotent_when_already_visible(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        employee_factory,
        commits: dict[str, int],
    ) -> None:
        person = await employee_factory(username="petrov")

        result = await sync_service.restore_to_phonebook(person.id, actor="odmin")

        assert result.is_active is True
        assert commits["count"] == 0  # не было закрепления — коммита не случилось

    async def test_remove_missing_employee_is_not_found(
        self, sync_service: EmployeeSyncService
    ) -> None:
        with pytest.raises(NotFound):
            await sync_service.remove_from_phonebook(UUID(int=0), actor="odmin")


class TestNodeAssignment:
    """Размещение карточек в дереве справочника по пути отдела."""

    async def _nodes(self, session: AsyncSession) -> list[PhonebookNode]:
        return list((await session.scalars(select(PhonebookNode))).all())

    async def test_new_employees_are_placed_in_department_nodes(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        directory.users = [
            ldap_user(username="a", department="Бухгалтерия"),
            ldap_user(username="b", department="Управление/ОП «ПГС»"),
        ]

        await sync_service.sync_all()

        nodes = await self._nodes(session)
        by_path = {node.ad_path: node for node in nodes if node.ad_path}
        root = next(node for node in nodes if node.parent_id is None)
        # Филиал для AD-отделов ровно один, имя — из ensure_root_branch.
        assert root.node_type == "branch" and root.ad_path is None
        assert set(by_path) == {"Бухгалтерия", "Управление", "Управление/ОП «ПГС»"}
        nested = by_path["Управление/ОП «ПГС»"]
        assert nested.parent_id == by_path["Управление"].id
        assert by_path["Управление"].parent_id == root.id
        assert all(node.is_mapped for node in nodes if node.ad_path)

        a = await session.scalar(select(Employee).where(Employee.username == "a"))
        b = await session.scalar(select(Employee).where(Employee.username == "b"))
        assert a.node_id == by_path["Бухгалтерия"].id
        assert b.node_id == nested.id

    async def test_department_change_moves_the_card(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        existing = await employee_factory(username="petrov", department="Цех")
        directory.users = [ldap_user(username="petrov", department="Цех №2")]

        await sync_service.sync_all()

        nodes = {node.ad_path: node for node in await self._nodes(session)}
        assert existing.node_id == nodes["Цех №2"].id
        assert existing.department == "Цех №2"

    async def test_manual_placement_is_never_touched_by_ad(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        """Админ перетащил карточку в другое место дерева — каталог молчит."""
        await ConfigRepository(session).upsert_ad(ad_values())
        existing = await employee_factory(username="petrov", department="Цех")
        target = PhonebookNode(node_type="department", name="Приёмная")
        session.add(target)
        await session.flush()
        existing.node_id = target.id
        existing.manual_fields = ["node_id"]
        directory.users = [ldap_user(username="petrov", department="Цех №2")]

        await sync_service.sync_all()

        assert existing.node_id == target.id
        # Цепочка AD-отдела не создаётся лениво: в этом проходе она нужна
        # только этой карточке, а её размещение закрепил администратор.
        assert {node.ad_path for node in await self._nodes(session) if node.ad_path} == set()

    async def test_same_department_is_resolved_once_per_pass(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        directory.users = [
            # Двойные пробелы внутри сегмента: нормализация схлопывает их,
            # узел должен быть один, а не по одному на написание.
            ldap_user(username=f"user{i}", department="Отдел  Кадры")
            for i in range(3)
        ]

        await sync_service.sync_all()

        nodes = await self._nodes(session)
        assert len(nodes) == 2  # филиал + один узел, дублей «Отдел Кадры» нет
        placements = {
            employee.node_id
            for employee in (await session.scalars(select(Employee))).all()
        }
        assert len(placements) == 1

    async def test_blank_department_means_no_node(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        directory.users = [ldap_user(username="ivanov", department=None)]

        await sync_service.sync_all()

        employee = await session.scalar(select(Employee))
        assert employee.node_id is None
        # Отделов нет — создаётся только пустой корневой филиал, узлов-отделов нет.
        nodes = await self._nodes(session)
        assert len(nodes) == 1 and nodes[0].node_type == "branch"

    async def test_stale_node_is_cleared_when_ad_removes_department(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        await ConfigRepository(session).upsert_ad(ad_values())
        node = PhonebookNode(node_type="department", name="Цех", ad_path="Цех")
        session.add(node)
        await session.flush()
        existing = await employee_factory(username="petrov", department="Цех", node_id=node.id)
        directory.users = [ldap_user(username="petrov", department=None)]

        await sync_service.sync_all()

        assert existing.department is None
        assert existing.node_id is None

    async def test_deleted_node_is_replaced_on_next_pass(
        self,
        sync_service: EmployeeSyncService,
        session: AsyncSession,
        directory: DirectoryController,
        employee_factory,
    ) -> None:
        """Админ удалил узел (FK обнулил карточки) — следующий проход
        каталога восстанавливает цепочку и возвращает людей на место."""
        await ConfigRepository(session).upsert_ad(ad_values())
        existing = await employee_factory(username="petrov", department="Цех")
        assert existing.node_id is None  # узла ещё не было: прошлый проход не дошёл

        directory.users = [ldap_user(username="petrov", department="Цех")]
        await sync_service.sync_all()

        nodes = {node.ad_path: node for node in await self._nodes(session)}
        assert existing.node_id == nodes["Цех"].id


class TestSyncAndRecord:
    """Реальные коммиты: проверяем, что откат не оставляет частичных сотрудников."""

    @pytest.fixture
    async def real_factory(
        self, test_database_url: str
    ) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
        engine = create_async_engine(test_database_url)
        try:
            yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        finally:
            async with engine.begin() as connection:
                for table in LDAP_TABLES:
                    await connection.execute(text(f"TRUNCATE {table} CASCADE"))
            await engine.dispose()

    async def test_partial_upserts_are_rolled_back_and_reason_is_recorded(
        self,
        real_factory: async_sessionmaker[AsyncSession],
        directory: DirectoryController,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async with real_factory() as session:
            await ConfigRepository(session).upsert_ad(ad_values())
            await session.commit()

        calls = {"n": 0}
        original = EmployeeRepository.add

        async def _fail_on_second(self: EmployeeRepository, employee: Employee) -> Employee:
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("условный сбой на второй записи")
            return await original(self, employee)

        monkeypatch.setattr(EmployeeRepository, "add", _fail_on_second)
        directory.users = [ldap_user(username="one"), ldap_user(username="two")]

        async with real_factory() as session:
            service = EmployeeSyncService(
                session, EmployeeRepository(session), ConfigRepository(session)
            )
            with pytest.raises(RuntimeError, match="условный сбой"):
                await service.sync_and_record()

        async with real_factory() as check:
            assert await check.scalar(select(Employee)) is None  # partial rollback
            stored = await check.scalar(select(ADConfiguration))
            assert stored.last_sync_status == "error"
            assert "RuntimeError" in stored.last_sync_error

    async def test_successful_run_persists_across_sessions(
        self, real_factory: async_sessionmaker[AsyncSession], directory: DirectoryController
    ) -> None:
        async with real_factory() as session:
            await ConfigRepository(session).upsert_ad(ad_values())
            await session.commit()
            directory.users = [ldap_user(username="persisted", email="persisted@corp.local")]
            service = EmployeeSyncService(
                session, EmployeeRepository(session), ConfigRepository(session)
            )
            result = await service.sync_and_record()

        async with real_factory() as check:
            employee = await check.scalar(select(Employee).where(Employee.username == "persisted"))

        assert result.created == 1
        assert employee is not None and employee.email == "persisted@corp.local"


class TestSyncResult:
    def test_as_dict_shape(self) -> None:
        payload = SyncResult(total=3, created=1, updated=1, unchanged=1).as_dict()
        assert set(payload) == {
            "total",
            "created",
            "updated",
            "unchanged",
            "deactivated",
            "outside_scope",
        }
        assert payload["total"] == 3 and payload["deactivated"] == 0


class TestCli:
    @pytest.fixture
    async def cli_factory(
        self, test_database_url: str
    ) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
        engine = create_async_engine(test_database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

        # app/cli.py импортирует SessionFactory напрямую: патчить надо его
        # пространство имён, иначе CLI уйдёт в DEV-базу.
        original = cli_module.SessionFactory
        cli_module.SessionFactory = factory
        try:
            yield factory
        finally:
            async with engine.begin() as connection:
                for table in LDAP_TABLES:
                    await connection.execute(text(f"TRUNCATE {table} CASCADE"))
            cli_module.SessionFactory = original
            await engine.dispose()

    async def test_sync_employees_prints_json_counts(
        self,
        cli_factory: async_sessionmaker[AsyncSession],
        directory: DirectoryController,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        async with cli_factory() as session:
            await ConfigRepository(session).upsert_ad(ad_values())
            await session.commit()
        directory.users = [ldap_user(username="from_cli")]

        code = await cli_module.sync_employees()
        printed = json.loads(capsys.readouterr().out.strip())

        assert code == 0
        assert printed["status"] == "ok"
        assert printed["created"] == 1
        assert set(printed) >= {
            "total",
            "created",
            "updated",
            "unchanged",
            "deactivated",
            "outside_scope",
        }

    async def test_sync_employees_reports_failure_without_traceback(
        self,
        cli_factory: async_sessionmaker[AsyncSession],
        directory: DirectoryController,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        async with cli_factory() as session:
            await ConfigRepository(session).upsert_ad(ad_values())
            await session.commit()
        directory.error = IntegrationError("Active Directory недоступен: LDAPSocketOpenError")

        code = await cli_module.sync_employees()
        printed = json.loads(capsys.readouterr().out.strip())

        assert code == 1
        assert printed["status"] == "error"
        assert printed["error_type"] == "IntegrationError"

    async def test_sync_employees_without_config_is_a_clean_error(
        self, cli_factory: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
    ) -> None:
        code = await cli_module.sync_employees()
        printed = json.loads(capsys.readouterr().out.strip())

        assert code == 1
        assert printed["status"] == "error"

    async def test_seed_admin_json_and_idempotency(
        self, cli_factory: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
    ) -> None:
        first = await cli_module.seed_admin("odmin", "quite-long-pass", force=False)
        second = await cli_module.seed_admin("odmin", "quite-long-pass", force=False)

        output = capsys.readouterr().out.strip().splitlines()
        created, exists = (json.loads(line) for line in output)

        assert first == 0 and second == 0
        assert created["status"] == "created" and created["login"] == "odmin"
        assert exists["status"] == "exists"

        async with cli_factory() as session:
            users = (await session.scalars(select(User))).all()
        assert len(users) == 1 and users[0].hashed_password.startswith("$2b$")

    async def test_seed_admin_rejects_short_password(
        self, cli_factory: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
    ) -> None:
        code = await cli_module.seed_admin("odmin", "short", force=False)
        printed = json.loads(capsys.readouterr().out.strip())

        assert code == 1
        assert printed["status"] == "error"
        assert "10 characters" in printed["error"]

    def test_parser_exposes_both_commands(self) -> None:
        parser = cli_module.build_parser()
        assert parser.parse_args(["sync-employees"]).command == "sync-employees"
        args = parser.parse_args(["seed-admin", "--login", "x", "--force"])
        assert (args.login, args.force) == ("x", True)
