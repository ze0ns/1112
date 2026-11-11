"""Телефонный справочник рабочего места.

Сервис только читает: источник данных — справочник сотрудников, который
наполняется синхронизацией с AD. Отдаются лишь активные записи; служебные
поля (``is_active``, ``last_synced_at``) в контракт не попадают.

Иерархия отделов не хранится отдельной таблицей: в AD отдел — плоская строка
вида ``Администрация/ОП "Офис на ул. Мира, д.1"``. Дерево собирается разбором
сегментов, поэтому оно всегда совпадает с каталогом и не требует миграций при
появлении нового подразделения.
"""

from __future__ import annotations

from app.infrastructure.db.models import Employee
from app.infrastructure.repositories.employees import (
    NO_DEPARTMENT_PATH,
    EmployeeRepository,
)
from app.schemas.employee import DepartmentNode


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

    async def tree(self) -> list[DepartmentNode]:
        return build_department_tree(await self._employees.department_counts())
