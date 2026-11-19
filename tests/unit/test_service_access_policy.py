"""Чистая политика доступа: без БД и HTTP, только правило.

Функция решает, пустят ли человека, поэтому её таблица проверяется целиком —
именно в режимах и признаках легче всего ошибиться.
"""

from __future__ import annotations

import pytest

from app.infrastructure.db.models import Employee
from app.infrastructure.db.models.enums import ServiceAccessMode
from app.services.service_access import employee_may_access


def person(*, is_active: bool = True, service_access: bool = False) -> Employee:
    return Employee(
        username="petrov",
        first_name="Пётр",
        last_name="Петров",
        is_active=is_active,
        service_access=service_access,
    )


class TestEmployeeMayAccess:
    @pytest.mark.parametrize(
        ("mode", "employee", "expected"),
        [
            # Открытый режим: достаточно активности в каталоге.
            (ServiceAccessMode.ALL, person(), True),
            (ServiceAccessMode.ALL, person(service_access=True), True),
            (ServiceAccessMode.ALL, person(is_active=False), False),
            # Закрытый режим: только выданные разрешения.
            (ServiceAccessMode.SELECTED, person(service_access=True), True),
            (ServiceAccessMode.SELECTED, person(), False),
            (ServiceAccessMode.SELECTED, person(is_active=False, service_access=True), False),
        ],
    )
    def test_matrix(self, mode: ServiceAccessMode, employee: Employee, expected: bool) -> None:
        assert employee_may_access(employee, mode) is expected

    def test_unset_flag_is_not_access(self) -> None:
        """Транзиентный объект до flush() несёт None: это «не выдано».

        Иначе новая карточка в закрытом режиме получила бы вход из-за того, что
        значение колонки ещё не прочитано из базы.
        """
        employee = person()
        employee.service_access = None  # type: ignore[assignment]

        assert not employee_may_access(employee, ServiceAccessMode.SELECTED)

    def test_revoked_flag_is_respected(self) -> None:
        employee = person(service_access=True)
        employee.service_access = False

        assert not employee_may_access(employee, ServiceAccessMode.SELECTED)
        # А в открытом режиме флаг по-прежнему ни на что не влияет.
        assert employee_may_access(employee, ServiceAccessMode.ALL)
