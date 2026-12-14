"""Аутентификация: локальный вход персонала и SSO заявителей.

Два контура не смешиваются: ``authenticate_local`` знает только про таблицу
``users``, ``resolve_sso`` — только про ``employees``. Соответствие
``kind``/``role`` в токене гарантированы типами principals и матрицей
``ALLOWED_ROLES`` из ``app.core.security``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import Forbidden, RateLimited, Unauthorized
from app.core.security import Principal, create_access_token, verify_password
from app.infrastructure.db.models import Employee, User
from app.infrastructure.ldap.client import LDAPClient, LDAPConfigData
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.users import UserRepository
from app.schemas import TokenResponse
from app.services.service_access import ensure_employee_access
from app.services.settings import load_ldap_data

INVALID_CREDENTIALS = "Неверный логин или пароль"
LOGIN_LOCKED_DETAIL = (
    "Слишком много неудачных попыток входа — учётная запись временно заблокирована"
)


def principal_for_employee(employee: Employee) -> Principal:
    """SSO-субъект. Роль всегда ``employee``: прав staff из AD-токена не бывает."""
    display = " ".join(
        part for part in (employee.last_name, employee.first_name, employee.middle_name) if part
    )
    return Principal(
        id=employee.id,
        kind="employee",
        role="employee",
        name=display or employee.username,
    )


def principal_for_user(user: User) -> Principal:
    """Локальная учётная запись инженера или администратора."""
    return Principal(id=user.id, kind="user", role=user.role.value, name=user.full_name)


class AuthService:
    """Зависимости приходят в конструкторе: сервис не создаёт репозитории сам."""

    def __init__(
        self,
        session: AsyncSession,
        users: UserRepository,
        employees: EmployeeRepository,
        configs: ConfigRepository,
    ) -> None:
        self._session = session
        self._users = users
        self._employees = employees
        self._configs = configs

    # -- локальный вход (инженеры и odmin) -------------------------------
    async def authenticate_local(self, login: str, password: str) -> User:
        user = await self._users.get_by_login(login or "")
        if user is None:
            # Тот же ответ, что и при неверном пароле: перечисление логинов запрещено.
            raise Unauthorized(INVALID_CREDENTIALS)

        now = datetime.now(UTC)
        if user.locked_until is not None and user.locked_until > now:
            # Учётка заблокирована: не тратим bcrypt и не даём подсказок,
            # какой был бы пароль.
            raise RateLimited(
                LOGIN_LOCKED_DETAIL,
                headers={
                    "Retry-After": str(max(1, int((user.locked_until - now).total_seconds())))
                },
            )

        if not verify_password(password or "", user.hashed_password):
            await self._register_login_failure(user)
            raise Unauthorized(INVALID_CREDENTIALS)

        if not user.is_active:
            raise Forbidden("Учётная запись отключена")

        if user.failed_attempts or user.locked_until is not None:
            await self._users.reset_login_failures(user.id)
            await self._session.commit()
        return user

    async def _register_login_failure(self, user: User) -> None:
        """Учесть неудачную попытку; после порога — временная блокировка.

        Коммит выполняется до ``raise``: счётчик должен пережить откат
        транзакции запроса с 401, иначе блокировка никогда не сработает
        (``get_session`` сам не коммитит). Инкремент атомарен на стороне БД.
        """
        attempts = await self._users.increment_failed_attempts(user.id)
        if attempts >= settings.login_max_attempts:
            locked_until = datetime.now(UTC) + timedelta(minutes=settings.login_lockout_minutes)
            await self._users.lock_until(user.id, locked_until)
        await self._session.commit()

    # -- SSO заявителя ---------------------------------------------------
    async def resolve_sso(self, username: str) -> Employee:
        """Найти сотрудника; при отсутствии — импортировать из AD.

        Единственный ``commit`` сервиса — после импорта из каталога: строка
        справочника должна пережить запрос, даже если пользователь дальше
        получит 403.
        """
        wanted = (username or "").strip()
        if not wanted:
            raise Unauthorized("Имя пользователя не передано")

        employee = await self._employees.get_by_username(wanted)
        if employee is None:
            employee = await self._import_from_ad(wanted)
        if not employee.is_active:
            raise Forbidden("Учётная запись сотрудника отключена")
        await ensure_employee_access(self._configs, employee)
        return employee

    async def _import_from_ad(self, username: str) -> Employee:
        ldap_config = await self._ldap_config()
        client = LDAPClient(ldap_config)
        # ldap3 синхронный: иначе блокировка event loop на всё время поиска.
        found = await asyncio.to_thread(client.fetch_one, username)
        if found is None:
            raise Unauthorized("Сотрудник не найден в Active Directory")

        employee = await self._employees.add(
            Employee(
                username=found.username,
                email=found.email,
                first_name=found.first_name,
                last_name=found.last_name,
                middle_name=found.middle_name,
                department=found.department,
                phone=found.phone,
                is_active=found.is_active,
                last_synced_at=datetime.now(UTC),
            )
        )
        await self._session.commit()
        return employee

    async def _ldap_config(self) -> LDAPConfigData:
        return await load_ldap_data(self._configs)

    # -- выдача токена ---------------------------------------------------
    def issue_token(self, principal: Principal) -> str:
        return create_access_token(principal)

    def token_response(self, principal: Principal) -> TokenResponse:
        """Токен и его TTL в одном месте, чтобы маршруты не считали секунды сами."""
        return TokenResponse(
            access_token=self.issue_token(principal),
            expires_in=settings.jwt_expire_minutes * 60,
        )
