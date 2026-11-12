"""Телефонный справочник.

Два источника дерева:

* старое рабочее место ИТ-отдела собирает иерархию разбором строк AD
  (``build_department_tree``) — структура там всегда совпадает с каталогом;
* публичный справочник читает редактируемую таблицу узлов
  (``phonebook_nodes``): админская структура и ручной порядок приоритетны,
  а синхронизация лишь создаёт недостающие узлы.

В обеих версиях отдаются только активные сотрудники, а служебные поля
(``is_active``, ``last_synced_at``) в контракт не попадают.
"""

from __future__ import annotations

from uuid import UUID

from app.infrastructure.db.models import Employee, PhonebookNode
from app.infrastructure.repositories.employees import (
    NO_DEPARTMENT_PATH,
    SERVICE_ACCOUNT_PREFIX,
    EmployeeRepository,
)
from app.infrastructure.repositories.phonebook_nodes import PhonebookNodeRepository
from app.schemas.employee import DepartmentNode
from app.schemas.phonebook import NO_DEPARTMENT_NAME, PublicNode


def build_department_tree(counts: list[tuple[str, int]]) -> list[DepartmentNode]:
    """Собрать дерево из пар «путь — количество сотрудников».

    Промежуточные узлы создаются, даже если в них нет прямых сотрудников:
    ``A/B`` без записей в ``A`` всё равно должно быть видно в дереве. Счётчик
    узла агрегирует всё поддерево, иначе клик по родителю показывал бы меньше
    людей, чем есть на самом деле.

    Сотрудники без отдела получают отдельный узел с псевдо-путём
    :data:`NO_DEPARTMENT_PATH`: иначе они выпадали бы из навигации.
    """
    nodes: dict[str, DepartmentNode] = {}
    roots: list[DepartmentNode] = []

    for path, count in counts:
        if not path.strip():
            roots.append(
                DepartmentNode(name="Без отдела", path=NO_DEPARTMENT_PATH, count=count)
            )
            continue

        segments = [segment.strip() for segment in path.split("/") if segment.strip()]
        if not segments:
            continue

        prefix = ""
        parent: DepartmentNode | None = None
        for segment in segments:
            prefix = segment if not prefix else f"{prefix}/{segment}"
            node = nodes.get(prefix)
            if node is None:
                node = DepartmentNode(name=segment, path=prefix)
                nodes[prefix] = node
                if parent is None:
                    roots.append(node)
                else:
                    parent.children.append(node)
            node.count += count
            parent = node

    def sort_level(items: list[DepartmentNode]) -> None:
        items.sort(key=lambda item: item.name.casefold())
        for item in items:
            sort_level(item.children)

    sort_level(roots)
    return roots


class PhonebookService:
    def __init__(
        self,
        employees: EmployeeRepository,
        nodes: PhonebookNodeRepository | None = None,
    ) -> None:
        self._employees = employees
        self._nodes = nodes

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

    async def tree(self) -> list[DepartmentNode]:
        return build_department_tree(await self._employees.department_counts())

    # --- Публичный справочник: дерево из редактируемых узлов ---

    async def public_tree(self) -> list[PublicNode]:
        """Дерево справочника с числом активных сотрудников в поддереве.

        Узлы уже отсортированы запросом репозитория (``sort_order``, имя),
        поэтому вложение в плоском порядке сохраняет ручной порядок
        администратора. Пустые узлы остаются: структура задаётся админом
        и должна быть видна, даже если отдел пока без людей.
        """
        if self._nodes is None:  # pragma: no cover — защита от старой сборки
            raise RuntimeError("PhonebookService создан без репозитория узлов")

        rows = await self._nodes.all()

        # Два прохода: плоский порядок отсортирован по (sort_order, имя), и
        # потомок с меньшим sort_order идёт раньше родителя — при создании
        # «на лету» он бы провалился в корень.
        built: dict[UUID, PublicNode] = {
            node.id: PublicNode(
                id=node.id,
                name=node.name,
                node_type=node.node_type,
                count=sum(
                    1
                    for e in node.employees
                    if e.is_active and not e.username.startswith(SERVICE_ACCOUNT_PREFIX)
                ),
                phone=node.phone,
                email=node.email,
                site=node.site,
                address=node.address,
            )
            for node in rows
        }
        roots: list[PublicNode] = []
        for node in rows:
            public = built[node.id]
            parent = built.get(node.parent_id) if node.parent_id else None
            if parent is None:
                roots.append(public)
            else:
                parent.children.append(public)

        # Счётчик поддерева: пост-обход от листьев к корню. Плоский порядок
        # строк не гарантирует, что потомок идёт раньше предка, поэтому
        # «reversed» здесь давал бы недосчёт на перемешанных sort_order.
        def accumulate(node: PublicNode) -> int:
            total = node.count
            for child in node.children:
                total += accumulate(child)
            node.count = total
            return total

        for root in roots:
            accumulate(root)

        # Сотрудники без узла не входят ни в одну коллекцию ``employees``:
        # FK пуст, поэтому их считает отдельный запрос.
        unassigned_count = (
            await self._employees.phonebook_without_node(None, 1, 1)
        )[1]
        if unassigned_count:
            roots.append(
                PublicNode(
                    name=NO_DEPARTMENT_NAME,
                    node_type="department",
                    count=unassigned_count,
                )
            )
        return roots

    async def public_entries(
        self,
        q: str | None = None,
        node_id: UUID | None = None,
        unassigned: bool = False,
        page: int = 1,
        size: int = 50,
    ) -> tuple[list[Employee], int]:
        """Карточки сотрудников узла (вместе с поддеревом) или все подряд.

        ``unassigned`` выбирает «Без отдела» — сотрудников без узла; их
        нельзя выбрать идентификатором, потому что строки в БД у узла нет.
        """
        if unassigned:
            return await self._employees.phonebook_without_node(q, page, size)
        if node_id is not None:
            ids = await self._subtree_ids(node_id)
            if not ids:
                return [], 0  # узла нет или он без людей
            return await self._employees.phonebook_in_nodes(ids, q, page, size)
        return await self._employees.phonebook(q, None, page, size)

    async def _subtree_ids(self, node_id: UUID) -> list[UUID]:
        """Идентификаторы узла и всех его потомков одним проходом."""
        if self._nodes is None:  # pragma: no cover — защита от старой сборки
            raise RuntimeError("PhonebookService создан без репозитория узлов")
        rows = await self._nodes.all()
        children_of: dict[UUID | None, list[PhonebookNode]] = {}
        target = None
        for node in rows:
            children_of.setdefault(node.parent_id, []).append(node)
            if node.id == node_id:
                target = node
        if target is None:
            return []
        subtree: list[UUID] = []
        stack = [target]
        while stack:
            current = stack.pop()
            subtree.append(current.id)
            stack.extend(children_of.get(current.id, []))
        return subtree
