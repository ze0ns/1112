"""Persistence adapters for the ticket categories.

Repositories never commit: the service layer owns the transaction, and the
request dependency rolls back on failure. They only ``add``, ``flush`` and
``execute``.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import Category


class CategoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, category_id: UUID) -> Category | None:
        return await self._session.get(Category, category_id)

    async def get_by_name(self, name: str) -> Category | None:
        return await self._session.scalar(select(Category).where(Category.name == name.strip()))

    async def list(self, *, active_only: bool = True) -> list[Category]:
        stmt = select(Category)
        if active_only:
            stmt = stmt.where(Category.is_active.is_(True))
        stmt = stmt.order_by(Category.name)
        return list((await self._session.scalars(stmt)).all())

    async def add(self, category: Category) -> Category:
        self._session.add(category)
        await self._session.flush()
        return category

    async def save(self, category: Category) -> Category:
        await self._session.flush()
        return category
