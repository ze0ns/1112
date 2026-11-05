"""Синхронизация справочника сотрудников с Active Directory.

Правила:

* ``ldap3`` синхронный — вызов обязательно уходит в рабочий поток, иначе
  обход каталога блокирует event loop;
* upsert по ``username`` (AD-имя уже в нижнем регистре);
* отсутствующих в AD **не удаляем и не деактивируем**: они могли просто попасть
  вне зоны Base DN/фильтра, а тикеты на них ссылаются через ``FK RESTRICT``;
* ``is_active`` меняется только по флагу ``ACCOUNTDISABLE`` из самого AD;
* один ``commit`` на успешную синхронизацию, частичных записей при ошибке не
  остаётся.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.infrastructure.db.models import Employee
from app.infrastructure.ldap.client import LDAPClient, LDAPConfigData, LDAPUser
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.services.settings import load_ldap_data

logger = get_logger(__name__)

_TRACKED_FIELDS = ("email", "first_name", "last_name", "department", "phone", "is_active")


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
        self, q: str | None = None, page: int = 1, size: int = 20
    ) -> tuple[list[Employee], int]:
        """Страница справочника для админ-панели.

        Чтение живёт здесь же, потому что этот сервис — владелец справочника:
        он его создаёт и обновляет по данным каталога.
        """
        return await self._employees.list(q, page, size)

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

        for user in found:
            seen.add(user.username)
            existing = known.get(user.username)
            if existing is None:
                await self._employees.add(self._new_employee(user, now))
                counts["created"] += 1
                continue

            # Снимать «был активен» нужно ДО применения: _apply уже мог
            # выставить is_active=False по флагу AD.
            was_active = existing.is_active
            changed = self._apply(existing, user)
            existing.last_synced_at = now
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

    @staticmethod
    def _new_employee(user: LDAPUser, synced_at: datetime) -> Employee:
        return Employee(
            username=user.username,
            email=user.email,
            first_name=user.first_name,
            last_name=user.last_name,
            department=user.department,
            phone=user.phone,
            is_active=user.is_active,
            last_synced_at=synced_at,
        )

    @staticmethod
    def _apply(employee: Employee, user: LDAPUser) -> bool:
        """Обновить только реально изменившиеся поля; вернуть факт изменения."""
        changed = False
        for field in _TRACKED_FIELDS:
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
