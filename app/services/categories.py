"""Категории тикетов: справочник, который удаляют только мягко.

``categories.name`` имеет обычный UNIQUE-индекс по точному совпадению, поэтому и
проверка сервиса — по точному совпадению (с обрезкой пробелов). Регистронезависимая
уникальность потребовала бы функционального индекса в миграции: делать её «на
глазок» на уровне сервиса нельзя, иначе проверка и ограничение разошлись бы.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, NotFound
from app.infrastructure.db.models import Category
from app.infrastructure.repositories.categories import CategoryRepository
from app.schemas import CategoryCreate, CategoryUpdate
from app.services.unique import savepoint_as_conflict


class CategoryService:
    def __init__(self, session: AsyncSession, categories: CategoryRepository) -> None:
        self._session = session
        self._categories = categories

    async def list(self, *, active_only: bool = True) -> list[Category]:
        return await self._categories.list(active_only=active_only)

    async def get(self, category_id: UUID) -> Category:
        category = await self._categories.get(category_id)
        if category is None:
            raise NotFound("Категория не найдена")
        return category

    async def create(self, payload: CategoryCreate) -> Category:
        name = payload.name.strip()
        if not name:
            raise Conflict("Название категории не может быть пустым")
        await self._ensure_name_free(name, current=None)

        category = Category(
            name=name,
            description=self._clean_description(payload.description),
            is_active=payload.is_active,
        )
        async with savepoint_as_conflict(self._session, f"Категория «{name}» уже существует"):
            await self._categories.add(category)
        await self._session.commit()
        return category

    async def update(self, category_id: UUID, payload: CategoryUpdate) -> Category:
        category = await self.get(category_id)
        changes = payload.model_dump(exclude_unset=True)
        if not changes:
            raise Conflict("Нужно изменить хотя бы одно поле категории")

        if "name" in changes:
            name = (changes["name"] or "").strip()
            if not name:
                raise Conflict("Название категории не может быть пустым")
            await self._ensure_name_free(name, current=category)
            category.name = name
        if "description" in changes:
            category.description = self._clean_description(changes["description"])
        if "is_active" in changes:
            category.is_active = bool(changes["is_active"])

        async with savepoint_as_conflict(
            self._session, f"Категория «{category.name}» уже существует"
        ):
            await self._categories.save(category)
        await self._session.commit()
        return category

    async def deactivate(self, category_id: UUID) -> Category:
        """Мягкое удаление: тикеты обязывают ссылку, жёсткое удаление — RESTRICT."""
        category = await self.get(category_id)
        if not category.is_active:
            return category

        category.is_active = False
        await self._categories.save(category)
        await self._session.commit()
        return category

    async def _ensure_name_free(self, name: str, current: Category | None) -> None:
        existing = await self._categories.get_by_name(name)
        if existing is not None and (current is None or existing.id != current.id):
            raise Conflict(f"Категория «{name}» уже существует")

    @staticmethod
    def _clean_description(value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None
