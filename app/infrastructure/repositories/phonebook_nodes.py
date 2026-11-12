"""Persistence adapter for the editable phonebook tree.

Репозиторий не коммитит: граница транзакции — сервис. Единственное место,
где он сам защищает транзакцию — ``ensure_path``: гонка двух синхронизаций
может столкнуть два ``INSERT`` с одинаковым ``ad_path``, и провал должен
локализоваться в SAVEPOINT, а не ломать весь проход каталога.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.infrastructure.db.models import Employee, PhonebookNode
from app.services.unique import savepoint_as_conflict


def normalize_name(name: str) -> str:
    """Пробелы по краям и двойные пробелы внутри не должны жить в дереве."""
    return " ".join(name.split())


def normalize_path(path: str) -> list[str]:
    """«Управление/ ОП «ПГС»» -> [«Управление», «ОП «ПГС»»].

    Пустые и состоящие из одних разделителей сегменты выбрасываются: AD-строки
    бывают с висячим «/» и двойными пробелами, а дерево не должно получать
    пустые узлы.
    """
    return [normalize_name(segment) for segment in path.split("/") if normalize_name(segment)]


class PhonebookNodeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def all(self) -> list[PhonebookNode]:
        """Всё дерево плоским списком с сотрудниками одним заходом.

        Список страницам заявок не нужен, поэтому ``employees`` объявлен
        ``lazy="raise"``: загрузить его можно только явно, здесь.
        """
        stmt = (
            select(PhonebookNode)
            .options(selectinload(PhonebookNode.employees))
            .order_by(PhonebookNode.sort_order, PhonebookNode.name)
        )
        return list((await self._session.scalars(stmt)).all())

    async def get(self, node_id: UUID) -> PhonebookNode | None:
        return await self._session.get(PhonebookNode, node_id)

    async def get_by_ad_path(self, ad_path: str) -> PhonebookNode | None:
        return await self._session.scalar(
            select(PhonebookNode).where(PhonebookNode.ad_path == ad_path)
        )

    async def get_by_name(self, name: str) -> PhonebookNode | None:
        name = normalize_name(name)
        return await self._session.scalar(
            select(PhonebookNode).where(PhonebookNode.name == name)
        )

    async def add(self, node: PhonebookNode) -> PhonebookNode:
        node.name = normalize_name(node.name)
        if node.ad_path:
            node.ad_path = normalize_name(node.ad_path)
        self._session.add(node)
        await self._session.flush()
        return node

    async def save(self, node: PhonebookNode) -> PhonebookNode:
        node.name = normalize_name(node.name)
        await self._session.flush()
        return node

    async def delete(self, node: PhonebookNode) -> None:
        """RESTRICT на FK защищает непустой узел; сервис проверяет это сам (409)."""
        await self._session.delete(node)
        await self._session.flush()

    async def count_children(self, node_id: UUID) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(PhonebookNode)
                .where(PhonebookNode.parent_id == node_id)
            )
            or 0
        )

    async def count_employees(self, node_id: UUID) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(Employee)
                .where(Employee.node_id == node_id)
            )
            or 0
        )

    async def all_ordered(self) -> list[PhonebookNode]:
        """Плоский список узлов без сотрудников — для админ-списка.

        ``all()`` тянет сотрудников selectinload-ом: для подсчётов он не
        нужен, поэтому админский список читает их отдельными групповыми
        запросами (``children_counts`` / ``employee_counts``).
        """
        stmt = select(PhonebookNode).order_by(PhonebookNode.sort_order, PhonebookNode.name)
        return list((await self._session.scalars(stmt)).all())

    async def children_counts(self) -> dict[UUID, int]:
        """Число дочерних узлов у каждого родителя одним групповым запросом."""
        rows = await self._session.execute(
            select(PhonebookNode.parent_id, func.count()).group_by(PhonebookNode.parent_id)
        )
        return {parent_id: count for parent_id, count in rows.all() if parent_id is not None}

    async def employee_counts(self) -> dict[UUID, int]:
        """Число сотрудников (любых, включая отключённых) у каждого узла."""
        rows = await self._session.execute(
            select(Employee.node_id, func.count()).group_by(Employee.node_id)
        )
        return {node_id: count for node_id, count in rows.all() if node_id is not None}

    async def hierarchy(self) -> list[tuple[UUID, UUID | None]]:
        """Пары «узел — родитель» без гидрации объектов: для проверки циклов."""
        rows = await self._session.execute(select(PhonebookNode.id, PhonebookNode.parent_id))
        return [(id_, parent_id) for id_, parent_id in rows.all()]

    async def ensure_path(
        self, department: str, root_branch: PhonebookNode
    ) -> dict[str, PhonebookNode]:
        """Гарантировать узлы для пути AD и вернуть map «путь → узел».

        Отсутствующие сегменты создаются подразделениями, прицепленными к
        ``root_branch`` (первый сегмент) или к предыдущему сегменту. Уже
        существующие узлы не переименовываются: админская правка приоритетна.
        """
        segments = normalize_path(department)
        if not segments:
            return {}

        wanted_paths: list[str] = []
        prefix = ""
        for segment in segments:
            prefix = segment if not prefix else f"{prefix}/{segment}"
            wanted_paths.append(prefix)

        rows = await self._session.execute(
            select(PhonebookNode).where(PhonebookNode.ad_path.in_(wanted_paths))
        )
        nodes: dict[str, PhonebookNode] = {
            node.ad_path: node for node in rows.scalars().all()
        }

        parent_id = root_branch.id
        for path in wanted_paths:
            node = nodes.get(path)
            if node is None:
                node = PhonebookNode(
                    node_type="department",
                    name=normalize_name(path.rsplit("/", 1)[-1]),
                    ad_path=path,
                    is_mapped=True,
                    # parent_id напрямую: присвоение parent= мутирует коллекцию
                    # children у родителя, и UoW выдаёт предупреждение о
                    # каскаде на ещё не добавленный объект.
                    parent_id=parent_id,
                )
                # Гонка двух синхронизаций: провал уникальности не должен
                # ломать весь проход каталога, поэтому вставка в SAVEPOINT.
                async with savepoint_as_conflict(
                    self._session, f"Отдел «{path}» уже создан другой синхронизацией"
                ):
                    self._session.add(node)
                    await self._session.flush()
                    nodes[path] = node
            parent_id = node.id
        return nodes

    async def ensure_root_branch(self) -> PhonebookNode:
        """Корневой филиал для AD-отделов; создаётся, если его нет."""
        node = await self._session.scalar(
            select(PhonebookNode)
            .where(
                PhonebookNode.parent_id.is_(None),
                PhonebookNode.node_type == "branch",
                PhonebookNode.is_mapped.is_(False),
                PhonebookNode.ad_path.is_(None),
            )
            .order_by(PhonebookNode.created_at)
            .limit(1)
        )
        if node is None:
            node = await self.add(
                PhonebookNode(node_type="branch", name="Организация")
            )
        return node

    async def set_employee_order(
        self, node_id: UUID, ordered_ids: list[UUID]
    ) -> int:
        """Расставить ``sort_order`` сотрудникам узла; вернуть число затронутых.

        Идентификаторы из другого отдела молча не применяются: возвращённое
        число позволяет сервису отдать 409, а не сохранить частичный порядок.
        Позиции плотные (1, 2, 3…): чужой id не оставляет дыр в нумерации.
        """
        rows = await self._session.scalars(
            select(Employee.id).where(
                Employee.id.in_(ordered_ids), Employee.node_id == node_id
            )
        )
        members = set(rows.all())
        ordered_members = [eid for eid in ordered_ids if eid in members]

        for position, employee_id in enumerate(ordered_members, start=1):
            await self._session.execute(
                update(Employee)
                .where(Employee.id == employee_id, Employee.node_id == node_id)
                .values(sort_order=position)
            )
        await self._session.flush()
        return len(ordered_members)