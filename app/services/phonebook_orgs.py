"""Администрирование шапок разделов публичного справочника.

Разделы сами по себе — это значения ``Employee.organization``: их нельзя
«создать», можно только описать (контакты шапки, логотип). Поэтому правка
раздела, которого нет у живых сотрудников, — 404, а не новый объект.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, NotFound
from app.infrastructure.db.models import PhonebookOrganization
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.phonebook_organizations import (
    OrganizationRepository,
)
from app.schemas.phonebook import OrganizationUpdate
from app.services.org_logo import OrganizationLogoService

if TYPE_CHECKING:
    from fastapi import UploadFile


class OrganizationAdminService:
    def __init__(
        self,
        session: AsyncSession,
        organizations: OrganizationRepository,
        employees: EmployeeRepository,
        logo: OrganizationLogoService,
    ) -> None:
        self._session = session
        self._organizations = organizations
        self._employees = employees
        self._logo = logo

    async def update_header(
        self, name: str, payload: OrganizationUpdate
    ) -> PhonebookOrganization:
        """Контакты шапки раздела; запись создаётся первой правкой."""
        await self._require_section(name)
        changes = payload.model_dump(exclude_unset=True)
        if not changes:
            raise Conflict("Нужно изменить хотя бы одно поле шапки")

        row = await self._organizations.ensure(name)
        for field, value in changes.items():
            setattr(row, field, value)
        await self._organizations.save(row)
        await self._session.commit()
        return row

    async def upload_logo(
        self, name: str, upload: UploadFile
    ) -> PhonebookOrganization:
        """Логотип: файл до записи в БД; сбой коммита удаляет файл."""
        await self._require_section(name)
        row = await self._organizations.ensure(name)
        stored = await self._logo.upload(row, upload)
        try:
            await self._organizations.save(row)
            await self._session.commit()
        except Exception:
            await self._logo.discard(stored.relative_path)
            raise
        return row

    async def remove_logo(self, name: str) -> PhonebookOrganization:
        await self._require_section(name)
        row = await self._organizations.get_by_name(name)
        if row is None or not row.logo_path:
            raise NotFound("У раздела нет логотипа")
        removed = await self._logo.remove(row)
        await self._organizations.save(removed)
        await self._session.commit()
        return removed

    async def _require_section(self, name: str) -> None:
        if not await self._employees.organization_exists(name):
            raise NotFound("Раздел справочника не найден")
