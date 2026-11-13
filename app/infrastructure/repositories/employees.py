"""Persistence adapter for AD employees."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import PageParams
from app.infrastructure.db.models import Employee
from app.infrastructure.repositories.search import ILIKE_ESCAPE, escape_ilike, like_pattern

#: Псевдо-путь для сотрудников без отдела. Настоящий путь из AD не может быть
#: пустым, поэтому значение не конфликтует с данными каталога.
NO_DEPARTMENT_PATH = "__none__"

#: Служебные учётные записи создаются кодом (например, автор заявок обратной
#: связи «svc-feedback») и не должны появляться в публичном справочнике.
SERVICE_ACCOUNT_PREFIX = "svc-"


def normalize_username(username: str) -> str:
    """``sAMAccountName`` is case-insensitive in AD: store and look it up lower.

    Applied in :meth:`EmployeeRepository.get_by_username` and on write, so that
    ``Ivanov`` and ``ivanov`` can never become two directory rows. Length is not
    truncated here: a silently shortened key would stop matching AD forever.
    """
    return username.strip().lower()


def phone_digits(value: str) -> str:
    """Оставить цифры номера: «+7 (495) 123-45-67» -> «74951234567».

    Справочник должен находить номер, даже если пользователь набрал его без
    форматирования (или наоборот — вставил скобки и дефисы из письма).
    """
    return "".join(char for char in value if char.isdigit())


#: Корзина для сотрудников без «порядка»: справочник 1–100 всегда раньше,
#: карточки без порядка выстраиваются по алфавиту после упорядоченных.
UNSET_ORDER_SLOT = 101


def _display_priority() -> Any:
    """«Порядок 1–100» приоритетнее алфавита: без порядка — в конец, по ФИО."""
    return case(
        (Employee.sort_order > 0, Employee.sort_order),
        else_=UNSET_ORDER_SLOT,
    )


def _active_people_conditions() -> list[Any]:
    """База всех телефонных выборок: активные, без svc-учёток."""
    return [
        Employee.is_active.is_(True),
        ~Employee.username.like(f"{SERVICE_ACCOUNT_PREFIX}%"),
    ]


class EmployeeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, employee_id: UUID) -> Employee | None:
        return await self._session.get(Employee, employee_id)

    async def get_by_username(self, username: str) -> Employee | None:
        return await self._session.scalar(
            select(Employee).where(Employee.username == normalize_username(username))
        )

    async def list(
        self, q: str | None = None, page: int = 1, size: int = 20
    ) -> tuple[list[Employee], int]:
        """Directory page for the admin panel.

        ``q`` matches username, both names, department and email. Returns
        ``(items, total)`` where ``total`` ignores page/size.
        """
        params = PageParams(page=page, size=size)
        conditions: list[Any] = []
        if q and q.strip():
            pattern = like_pattern(q)
            conditions.append(
                or_(
                    Employee.username.ilike(pattern),
                    Employee.first_name.ilike(pattern),
                    Employee.last_name.ilike(pattern),
                    Employee.department.ilike(pattern),
                    Employee.position.ilike(pattern),
                    Employee.email.ilike(pattern),
                    Employee.phone.ilike(pattern),
                    Employee.mobile_phone.ilike(pattern),
                    Employee.messenger.ilike(pattern),
                )
            )

        total = await self._session.scalar(
            select(func.count()).select_from(Employee).where(*conditions)
        )
        rows = await self._session.scalars(
            select(Employee)
            .where(*conditions)
            .order_by(Employee.last_name, Employee.first_name, Employee.id)
            .offset(params.offset)
            .limit(params.limit)
        )
        return list(rows.all()), int(total or 0)

    async def phonebook(
        self,
        q: str | None = None,
        department: str | None = None,
        page: int = 1,
        size: int = 50,
        organization: str | None = None,
    ) -> tuple[list[Employee], int]:
        """Активные сотрудники для телефонного справочника.

        Поиск идёт по имени, логину, отделу, почте и телефону. Для телефона
        дополнительно сравниваются только цифры: «495123» найдёт
        «+7 (495) 123-45-67». ``organization`` сужает выборку разделом:
        пустая строка — «Без организации», иначе точное совпадение.
        """
        params = PageParams(page=page, size=size)
        conditions: list[Any] = [Employee.is_active.is_(True)]

        if organization is not None and not organization.strip():
            conditions.append(Employee.organization.is_(None))
        elif organization is not None:
            conditions.append(Employee.organization == organization.strip())

        if q and q.strip():
            pattern = like_pattern(q)
            matches = [
                Employee.username.ilike(pattern),
                Employee.first_name.ilike(pattern),
                Employee.last_name.ilike(pattern),
                Employee.department.ilike(pattern),
                Employee.position.ilike(pattern),
                Employee.email.ilike(pattern),
                Employee.phone.ilike(pattern),
                Employee.mobile_phone.ilike(pattern),
                Employee.note.ilike(pattern),
                Employee.messenger.ilike(pattern),
            ]
            digits = phone_digits(q)
            if digits:
                matches.append(
                    func.regexp_replace(Employee.phone, r"\D", "", "g").like(
                        f"%{digits}%"
                    )
                )
                matches.append(
                    func.regexp_replace(Employee.mobile_phone, r"\D", "", "g").like(
                        f"%{digits}%"
                    )
                )
            conditions.append(or_(*matches))

        if department and department.strip():
            value = department.strip()
            if value == NO_DEPARTMENT_PATH:
                conditions.append(
                    or_(Employee.department.is_(None), Employee.department == "")
                )
            else:
                # Узел дерева включает поддерево: «Администрация» показывает и
                # «Администрация/ОП …». Совпадение по префиксу с разделителем не
                # путает «IT» и «IT-infrastructure», поэтому старый точный фильтр
                # продолжает работать как раньше.
                conditions.append(
                    or_(
                        Employee.department == value,
                        Employee.department.like(
                            f"{escape_ilike(value)}/%", escape=ILIKE_ESCAPE
                        ),
                    )
                )

        return await self._page_employees(conditions, params)

    async def phonebook_in_nodes(
        self,
        node_ids: list[UUID],
        q: str | None = None,
        page: int = 1,
        size: int = 50,
    ) -> tuple[list[Employee], int]:
        """Активные сотрудники перечисленных узлов (публичный справочник).

        Поддерево считает сервис: он собирает идентификаторы из дерева узлов
        и передаёт их одним списком. Порядок — ручной сначала
        (``sort_order``), внутри одинакового порядка — по ФИО.
        """
        params = PageParams(page=page, size=size)
        conditions: list[Any] = [
            Employee.is_active.is_(True),
            Employee.node_id.in_(node_ids),
            *self._phonebook_matches(q),
        ]
        return await self._page_employees(conditions, params)

    async def phonebook_without_node(
        self, q: str | None = None, page: int = 1, size: int = 50
    ) -> tuple[list[Employee], int]:
        """Активные сотрудники без узла — карточки «Без отдела»."""
        params = PageParams(page=page, size=size)
        conditions: list[Any] = [
            Employee.is_active.is_(True),
            Employee.node_id.is_(None),
            *self._phonebook_matches(q),
        ]
        return await self._page_employees(conditions, params)

    @staticmethod
    def _phonebook_matches(q: str | None) -> list[Any]:
        """Условия поиска по контактам; пустой запрос совпадений не даёт."""
        if not (q and q.strip()):
            return []
        pattern = like_pattern(q)
        matches: list[Any] = [
            Employee.username.ilike(pattern),
            Employee.first_name.ilike(pattern),
            Employee.last_name.ilike(pattern),
            Employee.department.ilike(pattern),
            Employee.position.ilike(pattern),
            Employee.email.ilike(pattern),
            Employee.phone.ilike(pattern),
            Employee.mobile_phone.ilike(pattern),
            Employee.note.ilike(pattern),
            Employee.messenger.ilike(pattern),
        ]
        digits = phone_digits(q)
        if digits:
            matches.append(
                func.regexp_replace(Employee.phone, r"\D", "", "g").like(f"%{digits}%")
            )
            matches.append(
                func.regexp_replace(Employee.mobile_phone, r"\D", "", "g").like(
                    f"%{digits}%"
                )
            )
        return [or_(*matches)]

    async def _page_employees(
        self, conditions: list[Any], params: PageParams
    ) -> tuple[list[Employee], int]:
        # Служебные учётки активны (создают заявки), но в справочнике им нечего
        # показывать: там только живые люди с контактами.
        conditions.append(~Employee.username.like(f"{SERVICE_ACCOUNT_PREFIX}%"))
        total = await self._session.scalar(
            select(func.count()).select_from(Employee).where(*conditions)
        )
        rows = await self._session.scalars(
            select(Employee)
            .where(*conditions)
            .order_by(
                _display_priority(),
                Employee.last_name,
                Employee.first_name,
                Employee.username,
            )
            .offset(params.offset)
            .limit(params.limit)
        )
        return list(rows.all()), int(total or 0)

    async def departments(self) -> list[str]:
        """Непустые отделы активных сотрудников — варианты фильтра."""
        rows = await self._session.scalars(
            select(Employee.department)
            .where(
                Employee.is_active.is_(True),
                Employee.department.is_not(None),
                Employee.department != "",
            )
            .distinct()
            .order_by(Employee.department)
        )
        return [name for name in rows.all() if name]

    async def department_counts(self) -> list[tuple[str, int]]:
        """Плоские отделы активных сотрудников с числом людей в каждом.

        Один запрос вместо загрузки всех строк: дерево собирается в памяти, а
        из БД приходит только пара «путь — количество». Пустой отдел отдаётся
        как ``""``: такие сотрудники попадают в узел «Без отдела», иначе они
        были бы недоступны при навигации по дереву.
        """
        rows = await self._session.execute(
            select(Employee.department, func.count())
            .where(Employee.is_active.is_(True))
            .group_by(Employee.department)
            .order_by(Employee.department)
        )
        return [(name or "", int(count)) for name, count in rows.all()]

    async def all_by_username(self) -> dict[str, Employee]:
        """Весь справочник одним запросом: нужен синхронизации с AD.

        ``get_by_username`` в цикле по записям каталога дал бы N+1 (тысячи
        индексных выборок на одну синхронизацию).
        """
        rows = await self._session.scalars(select(Employee))
        return {employee.username: employee for employee in rows.all()}

    async def sections(self) -> list[tuple[str | None, int]]:
        """Разделы справочника: уникальные «организации» с числом людей.

        Служебные учётки исключены тем же фильтром, что и карточки.
        «Без организации» (``None``) всегда последняя — она в конце вкладок,
        а не между буквами.
        """
        rows = await self._session.execute(
            select(Employee.organization, func.count())
            .where(*_active_people_conditions())
            .group_by(Employee.organization)
            .order_by(
                Employee.organization.is_(None),
                Employee.organization,
            )
        )
        return [(name, int(count)) for name, count in rows.all()]

    async def organization_page(
        self, organization: str | None
    ) -> tuple[list[Employee], int]:
        """Карточки одного раздела в порядке экрана: отделы А-Я, «порядок», ФИО.

        Один запрос на весь раздел — группировку по отделу делает сервис.
        ``organization is None`` — раздел «Без организации»; сортировка
        держит такие строки в конце группы (служебные учётки исключены
        ``_active_people_conditions``).
        """
        conditions: list[Any] = [
            *_active_people_conditions(),
            (
                Employee.organization.is_(None)
                if organization is None
                else Employee.organization == organization
            ),
        ]
        rows = await self._session.scalars(
            select(Employee)
            .where(*conditions)
            .order_by(
                Employee.department.is_(None),
                Employee.department,
                _display_priority(),
                Employee.last_name,
                Employee.first_name,
                Employee.username,
            )
        )
        items = list(rows.all())
        return items, len(items)

    async def organization_exists(self, organization: str) -> bool:
        """У раздела есть хотя бы один активный сотрудник: шапку можно править."""
        total = await self._session.scalar(
            select(func.count())
            .select_from(Employee)
            .where(
                Employee.organization == organization,
                *_active_people_conditions(),
            )
        )
        return bool(total)

    async def add(self, employee: Employee) -> Employee:
        employee.username = normalize_username(employee.username)
        self._session.add(employee)
        await self._session.flush()
        return employee

    async def save(self, employee: Employee) -> Employee:
        employee.username = normalize_username(employee.username)
        await self._session.flush()
        return employee
