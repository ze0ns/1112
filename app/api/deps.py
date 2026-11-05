"""FastAPI authorization dependencies.

``get_current_principal`` verifies the JWT **and** re-reads the account from the
database. The ``Principal`` handed to routes is built from the database row, not
from token claims, so deactivating an account or demoting an admin takes effect
on the very next request — a stolen or stale token cannot keep working.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import Forbidden, Unauthorized
from app.core.security import (
    Principal,
    TokenError,
    TokenExpiredError,
    decode_access_token,
)
from app.infrastructure.db.models import Employee, User
from app.infrastructure.db.session import get_session
from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.categories import CategoryRepository
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.repositories.users import UserRepository
from app.infrastructure.storage.local import LocalFileStorage
from app.services.auth import AuthService, principal_for_employee, principal_for_user
from app.services.categories import CategoryService
from app.services.tickets.creation import TicketCreationService
from app.services.tickets.messaging import TicketMessageService
from app.services.tickets.queries import TicketQueryService

# auto_error=False: FastAPI's default raises HTTPException(403) for a missing
# header, while the contract requires 401 with WWW-Authenticate: Bearer.
bearer_scheme = HTTPBearer(auto_error=False, description="JWT access token")

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def get_current_principal(
    session: SessionDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
) -> Principal:
    """Return the authenticated principal, or raise ``Unauthorized``/``Forbidden``."""
    if credentials is None or not credentials.credentials:
        raise Unauthorized("Требуется Bearer-токен")

    try:
        token = decode_access_token(credentials.credentials)
    except TokenExpiredError as exc:
        raise Unauthorized("Срок действия сессии истёк, обновите страницу") from exc
    except TokenError as exc:
        raise Unauthorized("Токен недействителен") from exc

    if token.kind == "employee":
        employee = await session.get(Employee, token.id)
        if employee is None:
            raise Unauthorized("Сотрудник не найден в справочнике")
        if not employee.is_active:
            raise Forbidden("Учётная запись сотрудника отключена")
        return principal_for_employee(employee)

    user = await session.get(User, token.id)
    if user is None:
        raise Unauthorized("Учётная запись не найдена")
    if not user.is_active:
        raise Forbidden("Учётная запись отключена")
    return principal_for_user(user)


PrincipalDep = Annotated[Principal, Depends(get_current_principal)]


async def require_employee(principal: PrincipalDep) -> Principal:
    """AD employee working via SSO — requester side only."""
    if principal.kind != "employee":
        raise Forbidden("Доступно только сотрудникам-заявителям")
    return principal


async def require_staff(principal: PrincipalDep) -> Principal:
    """Local account (engineer or admin) — workspace side."""
    if principal.kind != "user":
        raise Forbidden("Требуется учётная запись ИТ-отдела")
    return principal


async def require_admin(principal: Annotated[Principal, Depends(require_staff)]) -> Principal:
    """Local administrator only."""
    if not principal.is_admin:
        raise Forbidden("Требуется права администратора")
    return principal


EmployeeDep = Annotated[Principal, Depends(require_employee)]
StaffDep = Annotated[Principal, Depends(require_staff)]
AdminDep = Annotated[Principal, Depends(require_admin)]


# -- провайдеры сервисов --------------------------------------------------
# Маршруты не собирают сервисы сами: здесь единственное место, где
# «сессия + репозитории» превращаются в сервис.

_storage: LocalFileStorage | None = None


def get_storage() -> LocalFileStorage:
    """Общий экземпляр хранилища: он не имеет состояния, только настройки."""
    global _storage
    if _storage is None:
        _storage = LocalFileStorage(settings.upload_dir, max_size=settings.max_upload_size)
        _storage.ensure_root()
    return _storage


def get_auth_service(session: SessionDep) -> AuthService:
    return AuthService(
        session,
        UserRepository(session),
        EmployeeRepository(session),
        ConfigRepository(session),
    )


def get_category_service(session: SessionDep) -> CategoryService:
    return CategoryService(session, CategoryRepository(session))


def get_ticket_queries(session: SessionDep) -> TicketQueryService:
    return TicketQueryService(TicketRepository(session), AttachmentRepository(session))


def get_ticket_creation(session: SessionDep, storage: LocalFileStorageDep) -> TicketCreationService:
    """Хранилище приходит как зависимость: переопределение в тестах действует
    и на сервис создания, а не только на маршруты."""
    return TicketCreationService(
        session,
        TicketRepository(session),
        AttachmentRepository(session),
        LogRepository(session),
        EmployeeRepository(session),
        CategoryRepository(session),
        storage,
    )


def get_ticket_messaging(session: SessionDep) -> TicketMessageService:
    return TicketMessageService(
        session,
        TicketRepository(session),
        MessageRepository(session),
        LogRepository(session),
    )


LocalFileStorageDep = Annotated[LocalFileStorage, Depends(get_storage)]
StorageDep = LocalFileStorageDep
AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
CategoryServiceDep = Annotated[CategoryService, Depends(get_category_service)]
TicketQueriesDep = Annotated[TicketQueryService, Depends(get_ticket_queries)]
TicketCreationDep = Annotated[TicketCreationService, Depends(get_ticket_creation)]
TicketMessagingDep = Annotated[TicketMessageService, Depends(get_ticket_messaging)]
