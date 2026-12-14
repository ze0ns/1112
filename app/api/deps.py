"""HTTP-зависимости: сессия, принципал, роли и провайдеры сервисов.

``get_current_principal`` проверяет JWT **и** перечитывает учётную запись из
базы. ``Principal`` маршруту отдаётся собранным из строки БД, а не из claims:
так деактивация аккаунта или понижение администратора применяются со следующего
же запроса, и украденный или устаревший токен не продолжает работать.

Провайдеры сервисов — единственное место, где «сессия + репозитории» собираются
в сервис: маршруты не конструируют зависимости сами, а тесты могут переопределить
одну точку.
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
    decode_token,
)
from app.infrastructure.cmdb import CmdbClient
from app.infrastructure.db.models import Employee, User
from app.infrastructure.db.session import get_session
from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.categories import CategoryRepository
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.idempotency import MessageIdempotencyRepository
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.phonebook_nodes import PhonebookNodeRepository
from app.infrastructure.repositories.phonebook_organizations import OrganizationRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.repositories.users import UserRepository
from app.infrastructure.storage.local import LocalFileStorage
from app.services.auth import AuthService, principal_for_employee, principal_for_user
from app.services.categories import CategoryService
from app.services.employee_sync import EmployeeSyncService
from app.services.org_logo import OrganizationLogoService, logo_storage
from app.services.pdf_conversion import PdfConversionService
from app.services.phonebook import PhonebookService
from app.services.phonebook_admin import PhonebookAdminService
from app.services.phonebook_feedback import PhonebookFeedbackService
from app.services.phonebook_orgs import OrganizationAdminService
from app.services.service_access import (
    ServiceAccessService,
    ensure_employee_access,
    ensure_pdf_tools,
)
from app.services.settings import SettingsService
from app.services.tickets.creation import TicketCreationService
from app.services.tickets.messaging import TicketMessageService
from app.services.tickets.queries import TicketQueryService
from app.services.tickets.workflow import TicketWorkflowService
from app.services.users import UserService

# auto_error=False: по умолчанию FastAPI отдаёт 403 на отсутствующий заголовок,
# а контракт требует 401 + WWW-Authenticate: Bearer.
bearer_scheme = HTTPBearer(auto_error=False, description="JWT access token")

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def get_current_principal(
    session: SessionDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
) -> Principal:
    """Вернуть принципала или поднять ``Unauthorized``/``Forbidden``."""
    if credentials is None or not credentials.credentials:
        raise Unauthorized("Требуется Bearer-токен")

    try:
        token = decode_token(credentials.credentials)
    except TokenExpiredError as exc:
        raise Unauthorized("Срок действия сессии истёк, обновите страницу") from exc
    except TokenError as exc:
        raise Unauthorized("Токен недействителен") from exc

    if token.principal.kind == "employee":
        employee = await session.get(Employee, token.principal.id)
        if employee is None:
            raise Unauthorized("Сотрудник не найден в справочнике")
        if not employee.is_active:
            raise Forbidden("Учётная запись сотрудника отключена")
        # Доступ проверяется на каждом запросе, а не только при входе: отзыв
        # администратором работает сразу, без ожидания истечения JWT.
        await ensure_employee_access(ConfigRepository(session), employee)
        return principal_for_employee(employee)

    account = await session.get(User, token.principal.id)
    if account is None:
        raise Unauthorized("Учётная запись не найдена")
    if not account.is_active:
        raise Forbidden("Учётная запись отключена")
    if (
        account.password_changed_at is not None
        and token.issued_at < account.password_changed_at
    ):
        # Пароль сменили после выдачи токена: украденная копия старой сессии
        # больше не работает. У заявителей (SSO) локального пароля нет, поэтому
        # проверка только у ветки ``user``.
        raise Unauthorized("Пароль изменён — требуется повторный вход")
    return principal_for_user(account)


PrincipalDep = Annotated[Principal, Depends(get_current_principal)]


async def require_employee(principal: PrincipalDep) -> Principal:
    """Сотрудник из AD, работающий через SSO — контур заявителя."""
    if principal.kind != "employee":
        raise Forbidden("Доступно только сотрудникам-заявителям")
    return principal


async def require_staff(principal: PrincipalDep) -> Principal:
    """Локальная учётная запись (инженер или администратор) — рабочее место."""
    if principal.kind != "user":
        raise Forbidden("Требуется учётная запись ИТ-отдела")
    return principal


async def require_pdf_tool(
    principal: PrincipalDep, session: SessionDep
) -> Principal:
    """Конвертер «PDF → Word/Excel»: ИТ-отдел и сотрудники с доступом к сервису.

    Инструмент обращается к модели, поэтому он не открывается всем подряд:
    заявитель попадает сюда только если в справочнике ему выдано личное
    разрешение (``employees.service_access``). Режим доступа (``all``/
    ``selected``) на это не влияет — право выдаётся адресно.

    Карточка перечитывается из базы, как и в ``get_current_principal``: отзыв
    доступа применяется к уже выданному токену, а не после его истечения.
    То же значение отдаёт ``GET /api/auth/me`` — кнопка и права не разъезжаются.
    """
    await ensure_pdf_tools(session, principal)
    return principal


async def require_admin(principal: Annotated[Principal, Depends(require_staff)]) -> Principal:
    """Только локальный администратор."""
    if not principal.is_admin:
        raise Forbidden("Требуется права администратора")
    return principal


EmployeeDep = Annotated[Principal, Depends(require_employee)]
StaffDep = Annotated[Principal, Depends(require_staff)]
PdfToolDep = Annotated[Principal, Depends(require_pdf_tool)]
AdminDep = Annotated[Principal, Depends(require_admin)]

# -- провайдеры сервисов ---------------------------------------------------
_storage: LocalFileStorage | None = None


def get_storage() -> LocalFileStorage:
    """Хранилище без кэша: объект не имеет состояния, пути читаются из настроек.

    Кэширование сделало бы ``UPLOAD_DIR`` неизменяемым после первого запроса —
    это ломает и тесты, и перезапуск с другой конфигурацией. Каталог создаётся
    при записи (в ``save``), а при старте — один раз в lifespan.
    """
    return LocalFileStorage(settings.upload_dir, max_size=settings.max_upload_size)


def get_cmdb_client() -> CmdbClient:
    """Клиент CMDB собирается из настроек на каждый запрос: ``dependency_overrides``
    в тестах подменяет ровно эту точку, боевой токен перечитывается из `.env`
    без пересборки приложения.
    """
    return CmdbClient(
        settings.cmdb_base_url,
        settings.cmdb_service_token,
        timeout=settings.cmdb_timeout_seconds,
    )


def get_auth_service(session: SessionDep) -> AuthService:
    return AuthService(
        session,
        UserRepository(session),
        EmployeeRepository(session),
        ConfigRepository(session),
    )


def get_category_service(session: SessionDep) -> CategoryService:
    return CategoryService(session, CategoryRepository(session))


def get_user_service(session: SessionDep) -> UserService:
    return UserService(session, UserRepository(session))


def get_settings_service(session: SessionDep) -> SettingsService:
    return SettingsService(session, ConfigRepository(session))


def get_pdf_conversion(session: SessionDep) -> PdfConversionService:
    return PdfConversionService(session, ConfigRepository(session))


def get_phonebook(session: SessionDep) -> PhonebookService:
    return PhonebookService(
        EmployeeRepository(session),
        PhonebookNodeRepository(session),
        OrganizationRepository(session),
    )


def get_phonebook_admin(session: SessionDep) -> PhonebookAdminService:
    return PhonebookAdminService(session, PhonebookNodeRepository(session))


def get_phonebook_org_admin(session: SessionDep) -> OrganizationAdminService:
    """Шапки разделов: сессия, репозитории и хранилище логотипов.

    Хранилище собирается из настроек при каждом запросе (как ``get_storage``):
    смена ``UPLOAD_DIR`` не требует перезапуска процесса.
    """
    return OrganizationAdminService(
        session,
        OrganizationRepository(session),
        EmployeeRepository(session),
        OrganizationLogoService(logo_storage(settings.upload_dir)),
    )


def get_phonebook_feedback(
    session: SessionDep, creation: TicketCreationDep
) -> PhonebookFeedbackService:
    """Создание заявки переиспользуется целиком: аудит, коммит, обработка сбоев."""
    return PhonebookFeedbackService(session, creation)


def get_employee_sync(session: SessionDep) -> EmployeeSyncService:
    return EmployeeSyncService(session, EmployeeRepository(session), ConfigRepository(session))


def get_service_access(session: SessionDep) -> ServiceAccessService:
    return ServiceAccessService(
        session,
        EmployeeRepository(session),
        ConfigRepository(session),
    )


def get_ticket_queries(session: SessionDep) -> TicketQueryService:
    return TicketQueryService(TicketRepository(session), AttachmentRepository(session))


def get_ticket_creation(session: SessionDep, storage: LocalFileStorageDep) -> TicketCreationService:
    """Хранилище приходит зависимостью: переопределение в тестах действует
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


def get_ticket_messaging(
    session: SessionDep, storage: LocalFileStorageDep
) -> TicketMessageService:
    """Хранилище приходит зависимостью: переопределение в тестах действует
    и на вложения сообщений, а не только на создание заявки."""
    return TicketMessageService(
        session,
        TicketRepository(session),
        MessageRepository(session),
        LogRepository(session),
        AttachmentRepository(session),
        storage,
        MessageIdempotencyRepository(session),
    )


def get_ticket_workflow(session: SessionDep) -> TicketWorkflowService:
    return TicketWorkflowService(
        session,
        TicketRepository(session),
        LogRepository(session),
        UserRepository(session),
    )


LocalFileStorageDep = Annotated[LocalFileStorage, Depends(get_storage)]
StorageDep = LocalFileStorageDep
CmdbClientDep = Annotated[CmdbClient, Depends(get_cmdb_client)]
AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
CategoryServiceDep = Annotated[CategoryService, Depends(get_category_service)]
UserServiceDep = Annotated[UserService, Depends(get_user_service)]
SettingsServiceDep = Annotated[SettingsService, Depends(get_settings_service)]
PdfConversionDep = Annotated[PdfConversionService, Depends(get_pdf_conversion)]
EmployeeSyncDep = Annotated[EmployeeSyncService, Depends(get_employee_sync)]
PhonebookDep = Annotated[PhonebookService, Depends(get_phonebook)]
PhonebookAdminDep = Annotated[PhonebookAdminService, Depends(get_phonebook_admin)]
PhonebookOrgAdminDep = Annotated[
    OrganizationAdminService, Depends(get_phonebook_org_admin)
]
PhonebookFeedbackDep = Annotated[PhonebookFeedbackService, Depends(get_phonebook_feedback)]
ServiceAccessDep = Annotated[ServiceAccessService, Depends(get_service_access)]
TicketQueriesDep = Annotated[TicketQueryService, Depends(get_ticket_queries)]
TicketCreationDep = Annotated[TicketCreationService, Depends(get_ticket_creation)]
TicketMessagingDep = Annotated[TicketMessageService, Depends(get_ticket_messaging)]
TicketWorkflowDep = Annotated[TicketWorkflowService, Depends(get_ticket_workflow)]
