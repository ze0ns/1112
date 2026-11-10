"""Телефонный справочник рабочего места.

Сервис только читает: источник данных — справочник сотрудников, который
наполняется синхронизацией с AD. Отдаются лишь активные записи; служебные
поля (``is_active``, ``last_synced_at``) в контракт не попадают.
"""

from __future__ import annotations

from app.infrastructure.db.models import Employee
from app.infrastructure.repositories.employees import EmployeeRepository


class PhonebookService:
    def __init__(self, employees: EmployeeRepository) -> None:
        self._employees = employees

    async def search(
        self,
        q: str | None = None,
        department: str | None = None,
        page: int = 1,
        size: int = 24,
    ) -> tuple[list[Employee], int]:
        return await self._employees.phonebook(q, department, page, size)

    async def departments(self) -> list[str]:
        return await self._employees.departments()
