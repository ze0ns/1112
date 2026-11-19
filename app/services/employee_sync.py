"""Синхронизация справочника сотрудников с Active Directory.

Правила:

* ``ldap3`` синхронный — вызов обязательно уходит в рабочий поток, иначе
  обход каталога блокирует event loop;
* upsert по ``username`` (AD-имя уже в нижнем регистре);
* отсутствующих в AD **не удаляем и не деактивируем**: они могли просто попасть
  вне зоны Base DN/фильтра, а тикеты на них ссылаются через ``FK RESTRICT``;
* ``is_active`` меняется только по флагу ``ACCOUNTDISABLE`` из самого AD;
* размещение в дереве справочника: сотрудник попадает в узел по пути
  своего отдела (``ensure_path`` создаёт недостающие узлы). Если
  администратор закрепил размещение (``node_id`` в ``manual_fields``),
  синхронизация его не трогает;
* один ``commit`` на успешную синхронизацию, частичных записей при ошибке не
  остаётся.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, NotFound
from app.core.logging import get_logger
from app.infrastructure.db.models import Employee, PhonebookNode
from app.infrastructure.ldap.client import LDAPClient, LDAPConfigData, LDAPUser
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.phonebook_nodes import (
    PhonebookNodeRepository,
    normalize_path,
)
from app.schemas.employee import EmployeeUpdate
from app.services.settings import load_ldap_data

logger = get_logger(__name__)

_TRACKED_FIELDS = (
    "email",
    "first_name",
    "last_name",
    "middle_name",
    "department",
    "position",
    "phone",
    "mobile_phone",
    "note",
    "organization",
    "is_active",
)


@dataclass(frozen=True, slots=True)
class SyncResult:
    """Итоги прохода: сколько записей тронули и почему."""

    total: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    deactivated: int = 0
    outside_scope: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "total": self.total,
            "created": self.created,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "deactivated": self.deactivated,
            "outside_scope": self.outside_scope,
        }


class EmployeeSyncService:
    def __init__(
        self,
        session: AsyncSession,
        employees: EmployeeRepository,
        configs: ConfigRepository,
    ) -> None:
        self._session = session
        self._employees = employees
        self._configs = configs

    async def list_directory(
        self,
        q: str | None = None,
        page: int = 1,
        size: int = 20,
        access: str | None = None,
    ) -> tuple[list[Employee], int]:
        """Страница справочника для админ-панели.

        ``access`` — ``granted`` или ``revoked``: фильтр по тому, кому уже выдан
        доступ к сервису. Чтение живёт здесь же, потому что этот сервис —
        владелец справочника: он его создаёт и обновляет по данным каталога.
        """
        return await self._employees.list(q, page, size, access=access)

    async def get(self, employee_id: UUID) -> Employee:
        employee = await self._employees.get_by_id(employee_id)
        if employee is None:
            raise NotFound("Сотрудник не найден")
        return employee

    async def update_employee(
        self, employee_id: UUID, payload: EmployeeUpdate, *, actor: str
    ) -> Employee:
        """Ручная правка карточки администратором.

        Изменённые поля запоминаются в ``manual_fields``: иначе следующая
        синхронизация вернула бы данные каталога, и правка «добавочный 3081»
        жила бы до первого обхода AD. Правка и признак фиксируются одним
        коммитом — карточка не может остаться «наполовину ручной».
        """
        employee = await self.get(employee_id)
        changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
        if not changes:
            raise Conflict("Нужно изменить хотя бы одно поле карточки")

        if "node_id" in changes and changes["node_id"] is not None:
            # Перенос в несуществующий узел молча оставил бы карточку «Без
            # отдела»: проверяем раньше, чем менять любые поля.
            node_repo = PhonebookNodeRepository(self._session)
            if await node_repo.get(changes["node_id"]) is None:
                raise NotFound("Узел справочника не найден")

        manual = set(employee.manual_fields or [])
        for field, value in changes.items():
            setattr(employee, field, value)
            manual.add(field)
        employee.manual_fields = sorted(manual)

        await self._employees.save(employee)
        await self._session.commit()
        logger.info(
            "employee card updated: actor=%s username=%s fields=%s",
            actor,
            employee.username,
            ",".join(sorted(changes)),
        )
        return employee

    async def reset_manual(self, employee_id: UUID, *, actor: str) -> Employee:
        """Разрешить синхронизации снова управлять всеми полями карточки.

        Значения не перечитываются из AD здесь же: следующий проход каталога
        приведёт их к данным каталога. Отдельный вызов нужен, чтобы админ
        понимал, что «закрепление» снято, и не ждал этого молча.
        """
        employee = await self.get(employee_id)
        if not employee.manual_fields:
            return employee

        employee.manual_fields = []
        await self._employees.save(employee)
        await self._session.commit()
        logger.info(
            "employee manual overrides reset: actor=%s username=%s",
            actor,
            employee.username,
        )
        return employee

    async def remove_from_phonebook(self, employee_id: UUID, *, actor: str) -> Employee:
        """Убрать карточку из справочника: снять активность и закрепить флаг.

        Жёсткое удаление невозможно: заявки ссылаются на сотрудника через FK
        RESTRICT (``tickets.employee_id``), а синхронизация по ``username``
        пересоздала бы удалённую запись при следующем проходе. Поэтому
        «удаление из справочника» = ``is_active=False`` + закрепление флага в
        ``manual_fields``: иначе следующий проход AD (учётка активна) вернул
        бы карточку. Все выборки справочника уже фильтруют по ``is_active``,
        поэтому разделы и карточки исчезают без изменения запросов. Возврат —
        :meth:`restore_to_phonebook`.
        """
        employee = await self.get(employee_id)
        if not employee.is_active and "is_active" in (employee.manual_fields or []):
            return employee  # уже скрыт и закреплен: повторное удаление не меняет состояние

        employee.is_active = False
        manual = set(employee.manual_fields or [])
        manual.add("is_active")
        employee.manual_fields = sorted(manual)
        await self._employees.save(employee)
        await self._session.commit()
        logger.info(
            "employee removed from phonebook: actor=%s username=%s",
            actor,
            employee.username,
        )
        return employee

    async def restore_to_phonebook(self, employee_id: UUID, *, actor: str) -> Employee:
        """Вернуть карточку в справочник: вернуть активность и снять закрепление.

        ``is_active=True`` проставляется явно; флаг убирается из
        ``manual_fields``, чтобы следующий проход AD снова управлял активностью
        по каталогу (если учётка отключена в AD — синхронизация честно вернёт
        ``is_active=False``).
        """
        employee = await self.get(employee_id)
        if employee.is_active and "is_active" not in (employee.manual_fields or []):
            return employee  # уже показывается и не закреплено: менять нечего

        employee.is_active = True
        employee.manual_fields = [
            field for field in (employee.manual_fields or []) if field != "is_active"
        ]
        await self._employees.save(employee)
        await self._session.commit()
        logger.info(
            "employee restored to phonebook: actor=%s username=%s",
            actor,
            employee.username,
        )
        return employee

    async def sync_all(self) -> SyncResult:
        """Один проход каталога. Исключение = никаких записей в БД."""
        ldap_config = await self._connection_data()

        client = LDAPClient(ldap_config)
        # Блокирующий ldap3 уводим из event loop: иначе весь процесс стоит.
        found: list[LDAPUser] = await asyncio.to_thread(client.fetch_all)

        known = await self._employees.all_by_username()
        now = datetime.now(UTC)
        seen: set[str] = set()
        counts: dict[str, int] = {"created": 0, "updated": 0, "unchanged": 0, "deactivated": 0}

        nodes = PhonebookNodeRepository(self._session)
        # Филиал для AD-отделов нужен один на весь проход; цепочки узлов
        # кешируются по строке отдела, чтобы не ходить в БД на каждого
        # сотрудника (в филиале десятки человек одного отдела).
        root = await nodes.ensure_root_branch()
        chains: dict[str, dict[str, PhonebookNode]] = {}

        for user in found:
            seen.add(user.username)
            existing = known.get(user.username)
            if existing is None:
                node = await self._node_for(user.department, root, nodes, chains)
                await self._employees.add(self._new_employee(user, now, node))
                counts["created"] += 1
                continue

            # Снимать «был активен» нужно ДО применения: _apply уже мог
            # выставить is_active=False по флагу AD.
            old_department = existing.department
            was_active = existing.is_active
            changed = self._apply(existing, user)
            existing.last_synced_at = now
            if "node_id" in (existing.manual_fields or []):
                # Администратор перенёс карточку руками: каталог про это не знает.
                pass
            else:
                moved = await self._place(
                    existing, old_department, root, nodes, chains
                )
                changed = changed or moved
            if changed:
                counts["updated"] += 1
                if was_active and not existing.is_active:
                    counts["deactivated"] += 1
            else:
                counts["unchanged"] += 1
            await self._employees.save(existing)

        result = SyncResult(
            total=len(found),
            created=counts["created"],
            updated=counts["updated"],
            unchanged=counts["unchanged"],
            deactivated=counts["deactivated"],
            outside_scope=len(set(known) - seen),
        )
        await self._configs.upsert_ad(
            {"last_sync_at": now, "last_sync_status": "ok", "last_sync_error": None}
        )
        await self._session.commit()
        logger.info("AD sync finished: %s", result.as_dict())
        return result

    async def sync_and_record(self) -> SyncResult:
        """``sync_all`` с фиксацией результата в настройках.

        При неудаче транзакция откатывается (частичных сотрудников не остаётся),
        а причина пишется отдельным коммитом, чтобы админ увидел её в интерфейсе.
        """
        try:
            return await self.sync_all()
        except Exception as exc:
            await self._session.rollback()
            await self._configs.upsert_ad(
                {
                    "last_sync_status": "error",
                    "last_sync_error": self._describe(exc),
                }
            )
            await self._session.commit()
            logger.warning("AD sync failed: %s", self._describe(exc))
            raise

    async def _connection_data(self) -> LDAPConfigData:
        return await load_ldap_data(self._configs)

    async def _chain_for(
        self,
        department: str,
        root: PhonebookNode,
        nodes: PhonebookNodeRepository,
        chains: dict[str, dict[str, PhonebookNode]],
    ) -> dict[str, PhonebookNode]:
        """Цепочка узлов отдела; кеш — по сырой строке AD на один проход.

        Разные написания («Отдел / Кадры» и «Отдел/Кадры») сводятся
        ``ensure_path`` к одним и тем же узлам, а повторные сотрудники того же
        отдела не ходят в БД.
        """
        chain = chains.get(department)
        if chain is None:
            chain = await nodes.ensure_path(department, root)
            chains[department] = chain
        return chain

    async def _node_for(
        self,
        department: str | None,
        root: PhonebookNode,
        nodes: PhonebookNodeRepository,
        chains: dict[str, dict[str, PhonebookNode]],
    ) -> PhonebookNode | None:
        """Узел для отдела новой карточки; недостающая цепочка создаётся."""
        if not department:
            return None
        chain = await self._chain_for(department, root, nodes, chains)
        return chain.get("/".join(normalize_path(department)))

    async def _place(
        self,
        employee: Employee,
        old_department: str | None,
        root: PhonebookNode,
        nodes: PhonebookNodeRepository,
        chains: dict[str, dict[str, PhonebookNode]],
    ) -> bool:
        """Перенести сотрудника в узел его отдела. Вернуть факт переноса.

        ``ensure_path`` ходит в БД, поэтому при неизменившемся отделе и
        непустом ``node_id`` расстановка прошлого прохода считается
        действительной: узел ищется по ``ad_path``, который админские правки
        не меняют. Исчезнувший узел (админ удалил, FK обнулил) пересчитывается.
        """
        if not employee.department:
            if employee.node_id is not None:
                employee.node_id = None
                return True
            return False
        if old_department == employee.department and employee.node_id is not None:
            return False

        chain = await self._chain_for(employee.department, root, nodes, chains)
        node = chain.get("/".join(normalize_path(employee.department)))
        if node is None:
            return False  # пустые сегменты отдела не порождают узлов
        if employee.node_id != node.id:
            employee.node_id = node.id
            return True
        return False

    @staticmethod
    def _new_employee(
        user: LDAPUser, synced_at: datetime, node: PhonebookNode | None
    ) -> Employee:
        return Employee(
            username=user.username,
            email=user.email,
            first_name=user.first_name,
            last_name=user.last_name,
            middle_name=user.middle_name,
            department=user.department,
            position=user.position,
            phone=user.phone,
            mobile_phone=user.mobile_phone,
            note=user.note,
            is_active=user.is_active,
            node_id=node.id if node is not None else None,
            last_synced_at=synced_at,
        )

    @staticmethod
    def _apply(employee: Employee, user: LDAPUser) -> bool:
        """Обновить только реально изменившиеся поля; вернуть факт изменения.

        Поля из ``manual_fields`` не трогаются: администратор уже решил, что
        для этой карточки источник истины — ручная правка, а не каталог.
        """
        changed = False
        manual = set(employee.manual_fields or [])
        for field in _TRACKED_FIELDS:
            if field in manual:
                continue
            current = getattr(employee, field)
            incoming = getattr(user, field)
            if current != incoming:
                setattr(employee, field, incoming)
                changed = True
        return changed

    @staticmethod
    def _describe(exc: Exception) -> str:
        detail = str(exc).strip() or type(exc).__name__
        return f"{type(exc).__name__}: {detail}"[:1000]
