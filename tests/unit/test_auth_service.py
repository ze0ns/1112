"""AuthService: локальный вход, SSO с импортом из AD и выдача токенов.

Сеть не используется: ``LDAPClient`` подменяется фейком, который помнит
переданную конфигурацию, имена и поток вызова.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.crypto import encrypt_secret
from app.core.exceptions import Forbidden, IntegrationError, RateLimited, Unauthorized
from app.core.security import decode_access_token, hash_password
from app.infrastructure.db.models import ADConfiguration, Employee, User, UserRole
from app.infrastructure.ldap.client import LDAPUser
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.users import UserRepository
from app.services import auth as auth_module
from app.services.auth import AuthService, principal_for_employee, principal_for_user

BIND_SECRET = "service-account-password"
GOOD_PASSWORD = "quite-long-pass"


class LDAPController:
    """Состояние фейкового каталога: что вернуть и как это было вызвано."""

    def __init__(self) -> None:
        self.result: LDAPUser | None = None
        self.error: Exception | None = None
        self.configs: list[Any] = []
        self.calls: list[str] = []
        self.threads: list[str] = []

    @property
    def clients_created(self) -> int:
        return len(self.configs)

    @property
    def called_in_worker_thread(self) -> bool:
        return bool(self.threads) and all(
            name != threading.main_thread().name for name in self.threads
        )


@pytest.fixture
def ldap(monkeypatch: pytest.MonkeyPatch) -> LDAPController:
    controller = LDAPController()

    class FakeLDAPClient:
        def __init__(self, config: Any) -> None:
            controller.configs.append(config)

        def fetch_one(self, username: str) -> LDAPUser | None:
            controller.calls.append(username)
            controller.threads.append(threading.current_thread().name)
            if controller.error:
                raise controller.error
            return controller.result

        def fetch_all(self) -> list[LDAPUser]:  # pragma: no cover
            raise AssertionError("resolve_sso обязан вызывать fetch_one, а не весь каталог")

    monkeypatch.setattr(auth_module, "LDAPClient", FakeLDAPClient)
    return controller


@pytest.fixture
def service(session: AsyncSession) -> AuthService:
    return AuthService(
        session,
        UserRepository(session),
        EmployeeRepository(session),
        ConfigRepository(session),
    )


@pytest.fixture
def commit_counter(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    state = {"count": 0}

    async def _counting_commit(*args: Any, **kwargs: Any) -> None:
        state["count"] += 1

    monkeypatch.setattr(session, "commit", _counting_commit)
    return state


async def configure_ad(session: AsyncSession, **overrides: Any) -> ADConfiguration:
    values: dict[str, Any] = {
        "host": "dc01.corp.local",
        "port": 636,
        "use_ssl": True,
        "base_dn": "OU=Staff,DC=corp,DC=local",
        "bind_dn": "CN=svc-helpdesk,OU=Service,DC=corp,DC=local",
        "bind_password_encrypted": encrypt_secret(BIND_SECRET),
        "user_filter": "(&(objectClass=user)(sAMAccountName=*))",
    }
    values.update(overrides)
    return await ConfigRepository(session).upsert_ad(values)


def ldap_user(**overrides: Any) -> LDAPUser:
    data: dict[str, Any] = {
        "username": "smirnov",
        "email": "smirnov@corp.local",
        "first_name": "Пётр",
        "last_name": "Смирнов",
        "department": "ИТ",
        "phone": "+7 495 000",
        "is_active": True,
    }
    data.update(overrides)
    return LDAPUser(**data)


class TestLocalLogin:
    async def test_correct_credentials_return_the_user(
        self, service: AuthService, user_factory
    ) -> None:
        user = await user_factory(login="engineer1", hashed_password=hash_password(GOOD_PASSWORD))

        assert await service.authenticate_local("engineer1", GOOD_PASSWORD) is user

    async def test_login_is_case_insensitive(self, service: AuthService, user_factory) -> None:
        await user_factory(login="eng2", hashed_password=hash_password(GOOD_PASSWORD))

        assert await service.authenticate_local("  ENG2 ", GOOD_PASSWORD) is not None

    @pytest.mark.parametrize("password", ["wrong-password", "", GOOD_PASSWORD[:-1]])
    async def test_wrong_password_is_401(
        self, service: AuthService, user_factory, password: str
    ) -> None:
        await user_factory(login="eng3", hashed_password=hash_password(GOOD_PASSWORD))

        with pytest.raises(Unauthorized) as caught:
            await service.authenticate_local("eng3", password)

        assert caught.value.status_code == 401

    async def test_unknown_login_and_wrong_password_are_indistinguishable(
        self, service: AuthService, user_factory
    ) -> None:
        await user_factory(login="eng4", hashed_password=hash_password(GOOD_PASSWORD))

        with pytest.raises(Unauthorized) as ghost:
            await service.authenticate_local("no-such-login", GOOD_PASSWORD)
        with pytest.raises(Unauthorized) as wrong:
            await service.authenticate_local("eng4", "definitely-wrong-pass")

        assert str(ghost.value) == str(wrong.value)

    async def test_inactive_user_is_403(self, service: AuthService, user_factory) -> None:
        await user_factory(
            login="eng5", hashed_password=hash_password(GOOD_PASSWORD), is_active=False
        )

        with pytest.raises(Forbidden):
            await service.authenticate_local("eng5", GOOD_PASSWORD)

    @pytest.mark.parametrize("login", ["", "   ", None])
    async def test_blank_login_is_401(
        self, service: AuthService, user_factory, login: str | None
    ) -> None:
        await user_factory(login="engineer6", hashed_password=hash_password(GOOD_PASSWORD))

        with pytest.raises(Unauthorized):
            await service.authenticate_local(login or "", GOOD_PASSWORD)

    async def test_local_login_never_touches_ldap(
        self, service: AuthService, user_factory, ldap
    ) -> None:
        await user_factory(login="eng7", hashed_password=hash_password(GOOD_PASSWORD))
        await service.authenticate_local("eng7", GOOD_PASSWORD)

        assert ldap.clients_created == 0 and ldap.calls == []


class TestLoginBruteForce:
    """Защита локального входа от подбора пароля: счётчик, блокировка, сброс.

    Инкремент идёт атомарным UPDATE в обход identity map, а фикстура session
    создаётся с ``expire_on_commit=False`` — там, где тест меняет состояние
    учётки напрямую или смешивает неудачные и успешные попытки в одной сессии,
    объект перезагружается (``refresh``/``expire_all``): в production каждый
    запрос получает новую сессию и читает строку свежей.
    """

    async def _attempts(self, session: AsyncSession, user_id: Any) -> int:
        return int(
            await session.scalar(select(User.failed_attempts).where(User.id == user_id)) or 0
        )

    async def _locked_until(self, session: AsyncSession, user_id: Any) -> datetime | None:
        return await session.scalar(select(User.locked_until).where(User.id == user_id))

    async def test_wrong_password_counts_without_lock(
        self, service: AuthService, user_factory, session: AsyncSession
    ) -> None:
        user = await user_factory(login="brute1", hashed_password=hash_password(GOOD_PASSWORD))

        with pytest.raises(Unauthorized):
            await service.authenticate_local("brute1", "wrong-password")

        assert await self._attempts(session, user.id) == 1
        assert await self._locked_until(session, user.id) is None

    async def test_threshold_locks_the_account(
        self, service: AuthService, user_factory, session: AsyncSession, monkeypatch
    ) -> None:
        monkeypatch.setattr(settings, "login_max_attempts", 3)
        user = await user_factory(login="brute2", hashed_password=hash_password(GOOD_PASSWORD))

        for _ in range(3):
            with pytest.raises(Unauthorized):
                await service.authenticate_local("brute2", "wrong-password")

        locked = await self._locked_until(session, user.id)
        assert locked is not None and locked > datetime.now(UTC)

    async def test_locked_account_is_429_even_with_correct_password(
        self, service: AuthService, user_factory, session: AsyncSession, monkeypatch
    ) -> None:
        monkeypatch.setattr(settings, "login_max_attempts", 2)
        await user_factory(login="brute3", hashed_password=hash_password(GOOD_PASSWORD))

        for _ in range(2):
            with pytest.raises(Unauthorized):
                await service.authenticate_local("brute3", "wrong-password")
        session.expire_all()

        with pytest.raises(RateLimited) as caught:
            await service.authenticate_local("brute3", GOOD_PASSWORD)

        assert caught.value.status_code == 429
        assert int(caught.value.headers["Retry-After"]) > 0

    async def test_expired_lock_allows_login_and_resets_counter(
        self, service: AuthService, user_factory, session: AsyncSession
    ) -> None:
        user = await user_factory(login="brute4", hashed_password=hash_password(GOOD_PASSWORD))
        await session.execute(
            update(User)
            .where(User.id == user.id)
            .values(failed_attempts=9, locked_until=datetime.now(UTC) - timedelta(minutes=1))
        )
        await session.refresh(user)

        result = await service.authenticate_local("brute4", GOOD_PASSWORD)

        assert result is user
        assert await self._attempts(session, user.id) == 0
        assert await self._locked_until(session, user.id) is None

    async def test_expired_lock_relocks_on_next_failure(
        self, service: AuthService, user_factory, session: AsyncSession
    ) -> None:
        user = await user_factory(login="brute5", hashed_password=hash_password(GOOD_PASSWORD))
        await session.execute(
            update(User)
            .where(User.id == user.id)
            .values(failed_attempts=9, locked_until=datetime.now(UTC) - timedelta(minutes=1))
        )
        await session.refresh(user)

        with pytest.raises(Unauthorized):
            await service.authenticate_local("brute5", "wrong-password")

        locked = await self._locked_until(session, user.id)
        assert locked is not None and locked > datetime.now(UTC)

    async def test_successful_login_resets_the_counter(
        self, service: AuthService, user_factory, session: AsyncSession
    ) -> None:
        user = await user_factory(login="brute6", hashed_password=hash_password(GOOD_PASSWORD))

        for _ in range(2):
            with pytest.raises(Unauthorized):
                await service.authenticate_local("brute6", "wrong-password")
        assert await self._attempts(session, user.id) == 2
        session.expire_all()

        assert await service.authenticate_local("brute6", GOOD_PASSWORD) is user

        assert await self._attempts(session, user.id) == 0
        assert await self._locked_until(session, user.id) is None


class TestSSO:
    async def test_existing_employee_skips_ldap(
        self, service: AuthService, employee_factory, ldap
    ) -> None:
        employee = await employee_factory(username="ivanov", first_name="Иван", last_name="Иванов")

        assert await service.resolve_sso("ivanov") is employee
        assert ldap.clients_created == 0

    async def test_lookup_is_case_insensitive(self, service: AuthService, employee_factory) -> None:
        employee = await employee_factory(username="petrov")

        assert await service.resolve_sso("  PetroV ") is employee

    async def test_inactive_employee_is_403_without_ldap(
        self, service: AuthService, employee_factory, ldap
    ) -> None:
        await employee_factory(username="frozen", is_active=False)

        with pytest.raises(Forbidden):
            await service.resolve_sso("frozen")
        assert ldap.clients_created == 0

    @pytest.mark.parametrize("username", ["", "   ", "\t"])
    async def test_blank_username_is_401(self, service: AuthService, ldap, username: str) -> None:
        with pytest.raises(Unauthorized):
            await service.resolve_sso(username)
        assert ldap.clients_created == 0


class TestColdStartImport:
    async def test_missing_employee_is_imported_and_committed(
        self, service: AuthService, session: AsyncSession, ldap, commit_counter
    ) -> None:
        await configure_ad(session)
        ldap.result = ldap_user()

        employee = await service.resolve_sso("smirnov")

        assert ldap.calls == ["smirnov"]
        assert employee.username == "smirnov"
        assert (employee.first_name, employee.last_name) == ("Пётр", "Смирнов")
        assert employee.email == "smirnov@corp.local"
        assert employee.department == "ИТ" and employee.phone == "+7 495 000"
        assert employee.is_active is True
        assert employee.last_synced_at is not None
        assert commit_counter["count"] == 1
        stored = await session.scalar(select(Employee).where(Employee.username == "smirnov"))
        assert stored is employee

    async def test_username_is_stored_lowercase(
        self, service: AuthService, session: AsyncSession, ldap
    ) -> None:
        await configure_ad(session)
        ldap.result = ldap_user(username="SMIRNOV")

        assert (await service.resolve_sso("SMIRNOV")).username == "smirnov"

    async def test_disabled_in_ad_is_mirrored_and_rejected(
        self, service: AuthService, session: AsyncSession, ldap, commit_counter
    ) -> None:
        """Справочник зеркалит AD, даже когда доступ запрещён."""
        await configure_ad(session)
        ldap.result = ldap_user(is_active=False)

        with pytest.raises(Forbidden):
            await service.resolve_sso("smirnov")

        stored = await session.scalar(select(Employee).where(Employee.username == "smirnov"))
        assert stored is not None and stored.is_active is False
        assert commit_counter["count"] == 1

    async def test_absent_in_ad_is_401_and_writes_nothing(
        self, service: AuthService, session: AsyncSession, ldap, commit_counter
    ) -> None:
        await configure_ad(session)
        ldap.result = None

        with pytest.raises(Unauthorized, match="не найден"):
            await service.resolve_sso("ghost")

        assert commit_counter["count"] == 0
        assert await session.scalar(select(Employee).where(Employee.username == "ghost")) is None

    async def test_ldap_failure_is_502_and_writes_nothing(
        self, service: AuthService, session: AsyncSession, ldap, commit_counter
    ) -> None:
        await configure_ad(session)
        ldap.error = IntegrationError("Active Directory недоступен: LDAPSocketOpenError")

        with pytest.raises(IntegrationError) as caught:
            await service.resolve_sso("ivanova")

        assert caught.value.status_code == 502
        assert commit_counter["count"] == 0

    async def test_blocking_call_runs_outside_the_event_loop_thread(
        self, service: AuthService, session: AsyncSession, ldap
    ) -> None:
        await configure_ad(session)
        ldap.result = ldap_user()

        await service.resolve_sso("smirnov")

        assert ldap.called_in_worker_thread


class TestADConfigurationPassthrough:
    async def test_decrypted_password_and_parameters_reach_the_client(
        self, service: AuthService, session: AsyncSession, ldap
    ) -> None:
        await configure_ad(session)
        ldap.result = ldap_user()

        await service.resolve_sso("smirnov")

        config = ldap.configs[-1]
        assert config.host == "dc01.corp.local"
        assert config.port == 636
        assert config.use_ssl is True
        assert config.base_dn == "OU=Staff,DC=corp,DC=local"
        assert config.bind_dn == "CN=svc-helpdesk,OU=Service,DC=corp,DC=local"
        assert config.user_filter == "(&(objectClass=user)(sAMAccountName=*))"
        assert config.bind_password == BIND_SECRET

    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param({"host": ""}, id="no-host"),
            pytest.param({"base_dn": ""}, id="no-base-dn"),
            pytest.param({"bind_dn": ""}, id="no-bind-dn"),
            pytest.param({"bind_password_encrypted": None}, id="no-secret"),
            pytest.param({"bind_password_encrypted": ""}, id="blank-secret"),
        ],
    )
    async def test_incomplete_config_is_502_before_any_connection(
        self, service: AuthService, session: AsyncSession, ldap, overrides: dict[str, Any]
    ) -> None:
        await configure_ad(session, **overrides)

        with pytest.raises(IntegrationError):
            await service.resolve_sso("smirnov")
        assert ldap.clients_created == 0

    async def test_missing_config_row_is_502_without_creating_it(
        self, service: AuthService, session: AsyncSession, ldap
    ) -> None:
        with pytest.raises(IntegrationError, match="не настроен"):
            await service.resolve_sso("smirnov")

        assert ldap.clients_created == 0
        assert await session.scalar(select(ADConfiguration)) is None

    async def test_rotated_key_is_502(
        self, service: AuthService, session: AsyncSession, ldap
    ) -> None:
        await configure_ad(session, bind_password_encrypted="это-не-фернет-токен")

        with pytest.raises(IntegrationError, match="расшифровать"):
            await service.resolve_sso("smirnov")
        assert ldap.clients_created == 0

    async def test_bind_secret_never_reaches_logs(
        self, caplog: pytest.LogCaptureFixture, service: AuthService, session: AsyncSession, ldap
    ) -> None:
        await configure_ad(session)
        ldap.error = IntegrationError("boom")

        with caplog.at_level("DEBUG"), pytest.raises(IntegrationError):
            await service.resolve_sso("smirnov")

        assert BIND_SECRET not in caplog.text


class TestTokens:
    async def test_employee_token_claims(self, service: AuthService, employee_factory) -> None:
        employee = await employee_factory(username="ivanov", first_name="Иван", last_name="Иванов")

        response = service.token_response(principal_for_employee(employee))

        assert response.token_type == "bearer"
        assert response.expires_in == settings.jwt_expire_minutes * 60
        principal = decode_access_token(response.access_token)
        assert (principal.kind, principal.role, principal.name) == (
            "employee",
            "employee",
            "Иванов Иван",
        )
        assert not principal.is_staff and not principal.is_admin

    async def test_staff_token_claims(self, service: AuthService, user_factory) -> None:
        admin = await user_factory(login="odmin", role=UserRole.ADMIN, full_name="Админ")
        engineer = await user_factory(login="eng", role=UserRole.ENGINEER, full_name="Инженер")

        admin_principal = decode_access_token(service.issue_token(principal_for_user(admin)))
        engineer_principal = decode_access_token(service.issue_token(principal_for_user(engineer)))

        assert (admin_principal.kind, admin_principal.role) == ("user", "admin")
        assert admin_principal.is_staff and admin_principal.is_admin
        assert (engineer_principal.kind, engineer_principal.role) == ("user", "engineer")
        assert engineer_principal.is_staff and not engineer_principal.is_admin

    async def test_kinds_are_never_interchangeable(
        self, service: AuthService, employee_factory, user_factory
    ) -> None:
        """SSO не выдаёт staff-токен, локальный вход — employee-токен."""
        employee = await employee_factory(username="duplicates")
        local = await user_factory(login="duplicates", role=UserRole.ADMIN)

        sso = decode_access_token(service.issue_token(principal_for_employee(employee)))
        staff = decode_access_token(service.issue_token(principal_for_user(local)))

        assert (sso.id, sso.kind) == (employee.id, "employee")
        assert (staff.id, staff.kind) == (local.id, "user")
        assert sso.id != staff.id

    async def test_principal_is_rebuilt_from_current_row(
        self, service: AuthService, employee_factory, session: AsyncSession
    ) -> None:
        employee = await employee_factory(username="renamed", first_name="Было", last_name="Имя")
        old_token = service.issue_token(principal_for_employee(employee))

        employee.last_name = "Стало"
        await session.flush()
        new_token = service.issue_token(principal_for_employee(employee))

        assert decode_access_token(old_token).name == "Имя Было"
        assert decode_access_token(new_token).name == "Стало Было"
