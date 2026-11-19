"""Доступ заявителей к сервису: режим и личные разрешения.

Исторически Helpdesk открывал вход любому активному сотруднику из AD. Этот
сервис делает пул управляемым:

* ``all`` — как раньше: активен в каталоге значит доступен;
* ``selected`` — закрытый список, входит только сотрудник с
  ``employees.service_access = true``.

Проверка живёт в двух точках, и обе читают базу, а не токен:

* :meth:`AuthService.resolve_sso` — вход через SSO;
* :func:`app.api.deps.get_current_principal` — каждый запрос, поэтому отзыв
  доступа применяется сразу, а не после истечения JWT.

Локальные учётные записи ИТ-отдела (инженеры, администратор) проверки не
касаются: иначе админ мог бы закрыть сам себя и потерять панель настроек.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Forbidden, NotFound
from app.core.logging import get_logger
from app.core.security import Principal
from app.infrastructure.db.models import Employee
from app.infrastructure.db.models.enums import ServiceAccessMode
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.schemas import ServiceAccessPolicyRead

logger = get_logger(__name__)

#: Текст для заявителя: он не может ни включить себе доступ, ни увидеть список.
NO_ACCESS_MESSAGE = (
    "Доступ к сервису не предоставлен. Обратитесь в ИТ-отдел: вход открывается "
    "администратором по списку сотрудников"
)

#: Конвертер «PDF → Word/Excel» — право отдельное, см. :func:`may_use_pdf_tools`.
PDF_TOOLS_MESSAGE = (
    "Конвертер «PDF → Word/Excel» выдают отдельно: запросите доступ к сервису "
    "у ИТ-отдела"
)


def employee_may_access(employee: Employee, mode: ServiceAccessMode) -> bool:
    """Право входа конкретного сотрудника в выбранном режиме.

    Учётные записи ИТ-отдела сюда не попадают вовсе: они входят по локальному
    паролю через ``/login`` и проверку не проходят, поэтому закрыть сервис
    «до невозможности управления» нельзя — панель администратора остаётся
    доступной.
    """
    if not employee.is_active:
        return False
    if mode is ServiceAccessMode.ALL:
        return True
    return bool(employee.service_access)


class ServiceAccessService:
    def __init__(
        self,
        session: AsyncSession,
        employees: EmployeeRepository,
        configs: ConfigRepository,
    ) -> None:
        self._session = session
        self._employees = employees
        self._configs = configs

    # -- режим -----------------------------------------------------------
    async def current_mode(self) -> ServiceAccessMode:
        return await self._configs.access_mode()

    async def policy(self) -> ServiceAccessPolicyRead:
        """Режим плюс счётчики: админ должен видеть цену переключения."""
        granted, active_total = await self._employees.access_counts()
        return ServiceAccessPolicyRead(
            mode=await self.current_mode(),
            granted=granted,
            active_total=active_total,
        )

    async def set_mode(self, mode: ServiceAccessMode, *, actor: str) -> ServiceAccessPolicyRead:
        """Сменить режим. Разрешения при этом не выдаются и не отзываются."""
        config = await self._configs.get_access()
        if config.mode is not mode:
            config.mode = mode
            await self._session.commit()
            logger.info("service access mode changed: actor=%s mode=%s", actor, mode.value)
        return await self.policy()

    # -- личное разрешение -----------------------------------------------
    async def set_access(
        self, employee_id: UUID, granted: bool, *, actor: str
    ) -> Employee:
        """Выдать или отозвать доступ у одного сотрудника.

        В режиме ``all`` флаг тоже сохраняется: админ готовит список заранее,
        а переключение режима не выглядит «пустым».
        """
        employee = await self._employees.get_by_id(employee_id)
        if employee is None:
            raise NotFound("Сотрудник не найден")
        if not employee.is_active:
            raise Forbidden("Сотрудник удалён из справочника — сначала верните его")

        if employee.service_access is not granted:
            employee.service_access = granted
            await self._employees.save(employee)
            await self._session.commit()
            logger.info(
                "employee service access %s: actor=%s username=%s mode=%s",
                "granted" if granted else "revoked",
                actor,
                employee.username,
                (await self.current_mode()).value,
            )
        return employee

    async def ensure_allowed(self, employee: Employee) -> None:
        """Проверка для контура заявителя: вход или продолжающаяся сессия."""
        await ensure_employee_access(self._configs, employee)


async def ensure_employee_access(configs: ConfigRepository, employee: Employee) -> None:
    """Проверка права входа с журналом причины.

    Используется и при входе по SSO, и в ``get_current_principal`` — чтобы
    админ по логам видел «заблокирован списком доступа», а не искал сбой AD или
    просроченный токен.
    """
    mode = await configs.access_mode()
    if employee_may_access(employee, mode):
        return
    logger.info(
        "service access denied: username=%s mode=%s granted=%s active=%s",
        employee.username,
        mode.value,
        employee.service_access,
        employee.is_active,
    )
    raise Forbidden(NO_ACCESS_MESSAGE)


async def may_use_pdf_tools(session: AsyncSession, principal: Principal) -> bool:
    """Можно ли пользоваться конвертером «PDF → Word/Excel».

    Инструмент платный (OCR + запрос к модели) и потому открыт не всем:
    учётной записи ИТ-отдела — всегда, заявителю — только когда в справочнике
    ему выдано личное разрешение ``employees.service_access``. Режим доступа
    (``all``/``selected``) здесь не участвует: он про вход в сервис целиком,
    а право на инструмент выдаётся адресно.

    Функция тихая: её зовёт и ``GET /api/auth/me`` на каждой загрузке страницы.
    Отказ с журналом отдаёт :func:`ensure_pdf_tools`.
    """
    if principal.kind == "user":
        return True

    employee = await session.get(Employee, principal.id)
    return bool(employee and employee.is_active and employee.service_access)


async def ensure_pdf_tools(session: AsyncSession, principal: Principal) -> None:
    """То же право, но с причиной в журнале: видно, кому отказали и почему."""
    if await may_use_pdf_tools(session, principal):
        return
    logger.info(
        "pdf tool denied: principal=%s kind=%s role=%s",
        principal.id,
        principal.kind,
        principal.role,
    )
    raise Forbidden(PDF_TOOLS_MESSAGE)
