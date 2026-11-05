"""Аутентификация: локальный вход персонала и SSO заявителей.

Два контура не смешиваются: ``authenticate_local`` знает только про таблицу
``users``, ``resolve_sso`` — только про ``employees``. Соответствие
``kind``/``role`` в токене гарантированы типами principals и матрицей
``ALLOWED_ROLES`` из ``app.core.security``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.crypto import SecretError, decrypt_secret
from app.core.exceptions import Forbidden, IntegrationError, Unauthorized
from app.core.security import Principal, create_access_token, verify_password
from app.infrastructure.db.models import Employee, User
from app.infrastructure.ldap.client import LDAPClient, LDAPConfigData
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.users import UserRepository
from app.schemas import TokenResponse

INVALID_CREDENTIALS = "Неверный логин или пароль"


def principal_for_employee(employee: Employee) -> Principal:
    """SSO-субъект. Роль всегда ``employee``: прав staff из AD-токена не бывает."""
    display = " ".join(part for part in (employee.last_name, employee.first_name) if part)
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

        if not verify_password(password or "", user.hashed_password):
            raise Unauthorized(INVALID_CREDENTIALS)
        if not user.is_active:
            raise Forbidden("Учётная запись отключена")
        return user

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
                department=found.department,
                phone=found.phone,
                is_active=found.is_active,
                last_synced_at=datetime.now(UTC),
            )
        )
        await self._session.commit()
        return employee

    async def _ldap_config(self) -> LDAPConfigData:
        try:
            ad = await self._configs.get_ad(create=False)
        except LookupError as exc:
            raise IntegrationError("Active Directory не настроен") from exc

        if not ad.host or not ad.base_dn or not ad.bind_dn:
            raise IntegrationError("Active Directory не настроен полностью")

        if not ad.bind_password_encrypted:
            raise IntegrationError("В настройках AD не задан пароль сервисной учётки")
        try:
            bind_password = decrypt_secret(ad.bind_password_encrypted)
        except SecretError as exc:
            raise IntegrationError(
                "Не удалось расшифровать пароль AD (изменён APP_SECRET_KEY?)"
            ) from exc

        return LDAPConfigData(
            host=ad.host,
            port=ad.port,
            use_ssl=ad.use_ssl,
            base_dn=ad.base_dn,
            bind_dn=ad.bind_dn,
            bind_password=bind_password,
            user_filter=ad.user_filter,
        )

    # -- выдача токена ---------------------------------------------------
    def issue_token(self, principal: Principal) -> str:
        return create_access_token(principal)

    def token_response(self, principal: Principal) -> TokenResponse:
        """Токен и его TTL в одном месте, чтобы маршруты не считали секунды сами."""
        return TokenResponse(
            access_token=self.issue_token(principal),
            expires_in=settings.jwt_expire_minutes * 60,
        )
