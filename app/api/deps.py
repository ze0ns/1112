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

from app.core.exceptions import Forbidden, Unauthorized
from app.core.security import (
    Principal,
    TokenError,
    TokenExpiredError,
    decode_access_token,
)
from app.infrastructure.db.models import Employee, User
from app.infrastructure.db.session import get_session

# auto_error=False: FastAPI's default raises HTTPException(403) for a missing
# header, while the contract requires 401 with WWW-Authenticate: Bearer.
bearer_scheme = HTTPBearer(auto_error=False, description="JWT access token")

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _principal_from_employee(employee: Employee) -> Principal:
    display = " ".join(p for p in (employee.first_name, employee.last_name) if p)
    return Principal(
        id=employee.id,
        kind="employee",
        role="employee",
        name=display or employee.username,
    )


def _principal_from_user(user: User) -> Principal:
    return Principal(id=user.id, kind="user", role=user.role.value, name=user.full_name)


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
        return _principal_from_employee(employee)

    user = await session.get(User, token.id)
    if user is None:
        raise Unauthorized("Учётная запись не найдена")
    if not user.is_active:
        raise Forbidden("Учётная запись отключена")
    return _principal_from_user(user)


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
