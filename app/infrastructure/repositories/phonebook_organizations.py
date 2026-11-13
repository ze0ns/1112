"""Шапки разделов публичного справочника (``phonebook_organizations``)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import PhonebookOrganization


class OrganizationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_name(self, name: str) -> PhonebookOrganization | None:
        return await self._session.scalar(
            select(PhonebookOrganization).where(PhonebookOrganization.name == name)
        )

    async def ensure(self, name: str) -> PhonebookOrganization:
        """Шапка раздела; создаётся при первой правке — потомки не нужны.

        Раздел существует ровно пока у сотрудников заполнено поле
        «организация», поэтому дубликаты и осиротевшие строки здесь
        невозможны: имя всегда приходит из живого раздела.
        """
        existing = await self.get_by_name(name)
        if existing is not None:
            return existing
        row = PhonebookOrganization(name=name)
        self._session.add(row)
        await self._session.flush()
        return row

    async def save(self, row: PhonebookOrganization) -> PhonebookOrganization:
        await self._session.flush()
        return row
