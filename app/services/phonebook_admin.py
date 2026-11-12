"""Админское управление структурой телефонного справочника.

Граница транзакции — сервис (репозиторий только ``flush``): коммит здесь,
чтобы карточка не могла остаться «наполовину перенесённой».

Структура — гибридная: недостающие узлы создаёт синхронизация AD, а
переименования, переносы и порядок остаются только за администратором.
Синхронизация никогда не переименовывает существующий узел, поэтому правки
живут до тех пор, пока узел не удалят (AD-узел тогда пересоздастся).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, NotFound
from app.infrastructure.db.models import PhonebookNode
from app.infrastructure.repositories.phonebook_nodes import (
    PhonebookNodeRepository,
    normalize_name,
)
from app.schemas.phonebook import AdminNodeRead, NodeCreate, NodeUpdate


class PhonebookAdminService:
    def __init__(self, session: AsyncSession, nodes: PhonebookNodeRepository) -> None:
        self._session = session
        self._nodes = nodes

    async def list_nodes(self) -> list[AdminNodeRead]:
        """Плоский список узлов со счётчиками двумя групповыми запросами.

        Порядок как в публичном дереве (``sort_order``, имя), но без
        вложенности: панель редактирует родителя отдельным полем, ей нужны
        строки, а не рекурсия.
        """
        rows = await self._nodes.all_ordered()
        children = await self._nodes.children_counts()
        employees = await self._nodes.employee_counts()
        return [
            self._to_read(
                node,
                employees_count=employees.get(node.id, 0),
                children_count=children.get(node.id, 0),
            )
            for node in rows
        ]

    async def create(self, payload: NodeCreate) -> AdminNodeRead:
        name = normalize_name(payload.name)
        if not name:
            raise Conflict("Название узла не может быть пустым")

        parent_id = payload.parent_id
        if payload.node_type == "branch":
            if parent_id is not None:
                raise Conflict("Филиал — корень дерева, у него не может быть родителя")
        elif parent_id is None:
            raise Conflict("Подразделение должно быть вложено в филиал или другой отдел")

        if parent_id is not None:
            parent = await self._nodes.get(parent_id)
            if parent is None:
                raise NotFound("Родительский узел не найден")

        node = await self._nodes.add(
            PhonebookNode(
                node_type=payload.node_type,
                name=name,
                parent_id=parent_id,
                phone=payload.phone,
                email=payload.email,
                site=payload.site,
                address=payload.address,
            )
        )
        await self._session.commit()
        return await self._single_read(node)

    async def update(self, node_id: UUID, payload: NodeUpdate) -> AdminNodeRead:
        node = await self._get(node_id)
        changes = payload.model_dump(exclude_unset=True)
        if not changes:
            raise Conflict("Нужно изменить хотя бы одно поле узла")

        if "parent_id" in changes:
            await self._move(node, changes.pop("parent_id"))

        if "name" in changes:
            name = normalize_name(changes["name"] or "")
            if not name:
                raise Conflict("Название узла не может быть пустым")
            changes["name"] = name

        for field, value in changes.items():
            setattr(node, field, value)

        await self._nodes.save(node)
        await self._session.commit()
        return await self._single_read(node)

    async def delete(self, node_id: UUID) -> None:
        node = await self._get(node_id)
        if await self._nodes.count_children(node_id):
            raise Conflict("Сначала перенесите или удалите дочерние узлы")
        if await self._nodes.count_employees(node_id):
            raise Conflict("Сначала перенесите сотрудников узла в другой отдел")

        await self._nodes.delete(node)
        await self._session.commit()

    async def order_employees(
        self, node_id: UUID, employee_ids: list[UUID]
    ) -> None:
        """Ручной порядок карточек в узле.

        Репозиторий отбрасывает чужие идентификаторы: если хотя бы один не
        совпал, порядок частичный и сохранять его нельзя — отдадим 409.
        """
        await self._get(node_id)
        applied = await self._nodes.set_employee_order(node_id, employee_ids)
        if applied != len(employee_ids):
            raise Conflict("В списке порядка есть сотрудники из других узлов")
        await self._session.commit()

    async def _get(self, node_id: UUID) -> PhonebookNode:
        node = await self._nodes.get(node_id)
        if node is None:
            raise NotFound("Узел справочника не найден")
        return node

    async def _move(self, node: PhonebookNode, new_parent_id: UUID | None) -> None:
        """Перенос узла с защитой от циклов и неузаконенных корней."""
        if new_parent_id == node.id:
            raise Conflict("Узел не может быть родителем самому себе")
        if node.node_type == "branch":
            raise Conflict("Филиал — корень дерева, его нельзя переносить")

        if new_parent_id is not None:
            parent = await self._nodes.get(new_parent_id)
            if parent is None:
                raise NotFound("Родительский узел не найден")
            if new_parent_id in await self._descendant_ids(node.id):
                raise Conflict("Нельзя перенести узел внутрь собственного поддерева")

        node.parent_id = new_parent_id

    async def _descendant_ids(self, node_id: UUID) -> set[UUID]:
        pairs = await self._nodes.hierarchy()
        children_of: dict[UUID, list[UUID]] = {}
        for id_, parent_id in pairs:
            if parent_id is not None:
                children_of.setdefault(parent_id, []).append(id_)

        seen: set[UUID] = set()
        stack = list(children_of.get(node_id, []))
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(children_of.get(current, []))
        return seen

    async def _single_read(self, node: PhonebookNode) -> AdminNodeRead:
        return self._to_read(
            node,
            employees_count=await self._nodes.count_employees(node.id),
            children_count=await self._nodes.count_children(node.id),
        )

    @staticmethod
    def _to_read(
        node: PhonebookNode,
        *,
        employees_count: int,
        children_count: int,
    ) -> AdminNodeRead:
        return AdminNodeRead(
            id=node.id,
            parent_id=node.parent_id,
            node_type=node.node_type,
            name=node.name,
            ad_path=node.ad_path,
            sort_order=node.sort_order,
            is_mapped=node.is_mapped,
            phone=node.phone,
            email=node.email,
            site=node.site,
            address=node.address,
            employees_count=employees_count,
            children_count=children_count,
        )
