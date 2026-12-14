"""Вход: локальная форма для ИТ-отдела и SSO для заявителей.

Разделение контуров намеренное: ``/login`` не знает про AD и работает даже при
мёртвых контроллерах домена, ``/sso`` не знает паролей и доступен только через
доверенный Nginx. Единственное исключение — локальная разработка без
``SSO_SHARED_SECRET``: там ``/sso?username=`` позволяет открыть страницу
заявителя, не поднимая Kerberos. В production и при заданном секрете параметр
игнорируется.
"""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.security import OAuth2PasswordRequestForm

from app.api.deps import AuthServiceDep, PrincipalDep, SessionDep
from app.core.config import settings
from app.core.exceptions import Forbidden, Unauthorized
from app.schemas import MeResponse, TokenResponse
from app.services.auth import principal_for_employee, principal_for_user
from app.services.service_access import may_use_pdf_tools

router = APIRouter(prefix="/api/auth", tags=["auth"])

#: Заголовок, которым Nginx подтверждает, что личность из Kerberos-билета.
SSO_SECRET_HEADER = "X-SSO-Secret"

LoginFormData = Annotated[OAuth2PasswordRequestForm, Depends()]


def _require_trusted_proxy(secret: str | None) -> None:
    """Проверяем, что запрос пришёл от доверенного прокси.

    Контракт зависит от ``SSO_SHARED_SECRET``:

    * секрет задан — заголовок ``X-SSO-Secret`` обязателен и сравнивается с
      секретом через ``hmac.compare_digest`` (константное время); отсутствие
      или несовпадение — 403;
    * секрет не задан — SSO разрешён только вне production (локальная
      разработка без Kerberos); в production — 403 с указанием настроить
      общий секрет.
    """
    if settings.sso_shared_secret is None:
        if settings.environment.strip().lower() == "production":
            raise Forbidden("SSO отключён: настройте SSO_SHARED_SECRET между Nginx и приложением")
        return
    if not secret or not hmac.compare_digest(secret, settings.sso_shared_secret):
        raise Forbidden("SSO доступен только через доверенный веб-прокси")



def _dev_login_allowed() -> bool:
    """Локальный вход заявителя по логину — только в разработке.

    Боевой контур обязан получать личность от Nginx/SPNEGO. Если общий секрет
    задан, даже в development запрос без него не должен подменять прокси:
    иначе тестовый стенд перестаёт проверять тот же контракт, что и production.
    """
    return (
        settings.environment.strip().lower() != "production" and settings.sso_shared_secret is None
    )


def _missing_identity_headers() -> dict[str, str]:
    """401 сообщает фронтенду, можно ли показать форму dev-входа.

    ``WWW-Authenticate`` обязателен по контракту; ``X-Dev-Login`` — не секрет,
    а признак того, что сервер действительно примет ``?username=``. В
    production заголовка нет, поэтому форма не появится даже при сбое Kerberos
    за правильно настроенным Nginx.
    """
    headers = {"WWW-Authenticate": "Bearer"}
    if _dev_login_allowed():
        headers["X-Dev-Login"] = "1"
    return headers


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
    username: Annotated[
        str | None,
        Query(
            max_length=150,
            description=(
                "Логин заявителя для локальной разработки; учитывается только "
                "вне production и без SSO_SHARED_SECRET"
            ),
        ),
    ] = None,
) -> TokenResponse:
    _require_trusted_proxy(sso_secret)
    identity = (request.headers.get(settings.sso_header) or "").strip()
    if not identity and _dev_login_allowed():
        identity = (username or "").strip()
    if not identity:
        # Проверка порядка: сначала доверие к прокси, потом всё остальное.
        raise Unauthorized(
            "Имя пользователя не получено от прокси",
            headers=_missing_identity_headers(),
        )

    employee = await service.resolve_sso(identity)
    return service.token_response(principal_for_employee(employee))


@router.get("/me", response_model=MeResponse, summary="Текущая личность и роль")
async def me(principal: PrincipalDep, session: SessionDep) -> MeResponse:

    """Личность плюс права, на которые опирается интерфейс.

    ``can_convert_pdf`` считается тем же кодом, что и HTTP-гард маршрутов
    конвертера, поэтому кнопка не появляется там, где запрос всё равно
    получил бы ``403``.
    """
    return MeResponse(
        id=principal.id,
        kind=principal.kind,
        role=principal.role,
        name=principal.name,
        can_convert_pdf=await may_use_pdf_tools(session, principal),
    )
