"""Вход: локальная форма для ИТ-отдела и SSO для заявителей.

Разделение контуров намеренное: ``/login`` не знает про AD и работает даже при
мёртвых контроллерах домена, ``/sso`` не знает паролей и доступен только через
доверенный Nginx.
"""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.security import OAuth2PasswordRequestForm

from app.api.deps import AuthServiceDep, PrincipalDep
from app.core.config import settings
from app.core.exceptions import Forbidden, Unauthorized
from app.schemas import MeResponse, TokenResponse
from app.services.auth import principal_for_employee, principal_for_user

router = APIRouter(prefix="/api/auth", tags=["auth"])

#: Заголовок, которым Nginx подтверждает, что личность из Kerberos-билета.
SSO_SECRET_HEADER = "X-SSO-Secret"

LoginFormData = Annotated[OAuth2PasswordRequestForm, Depends()]


def _require_trusted_proxy(secret: str | None) -> None:
    """SSO-заголовок подделывается из браузера, поэтому нужен общий секрет.

    Без настроенного ``SSO_SHARED_SECRET`` вход разрешён только вне
    production: иначе локальная разработка требует Kerberos-инфраструктуру, а
    боевой контур случайно остаётся без проверки доверия.
    """
    if settings.sso_shared_secret is None:
        if settings.environment.lower() == "production":
            raise Forbidden("SSO отключён: настройте SSO_SHARED_SECRET между Nginx и приложением")
        return
    if not secret or not hmac.compare_digest(secret, settings.sso_shared_secret):
        raise Forbidden("SSO доступен только через доверенный веб-прокси")


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Вход инженера или администратора (локальная проверка пароля)",
)
async def login(form: LoginFormData, service: AuthServiceDep) -> TokenResponse:
    user = await service.authenticate_local(form.username, form.password)
    return service.token_response(principal_for_user(user))


@router.get(
    "/sso",
    response_model=TokenResponse,
    summary="Прозрачный вход заявителя по Kerberos-билету через Nginx",
)
async def sso(
    request: Request,
    service: AuthServiceDep,
    sso_secret: Annotated[str | None, Header(alias=SSO_SECRET_HEADER)] = None,
) -> TokenResponse:
    _require_trusted_proxy(sso_secret)
    username = (request.headers.get(settings.sso_header) or "").strip()
    if not username:
        # Проверка порядка: сначала доверие к прокси, потом всё остальное.
        raise Unauthorized("Имя пользователя не получено от прокси")

    employee = await service.resolve_sso(username)
    return service.token_response(principal_for_employee(employee))


@router.get("/me", response_model=MeResponse, summary="Текущая личность и роль")
async def me(principal: PrincipalDep) -> MeResponse:
    return MeResponse.model_validate(principal)
