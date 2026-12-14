"""Персистентность ключей идемпотентности отправки сообщений.

Ключ уникален в паре ``(принципал, ключ)``: два сотрудника с одинаковым
UUID не конфликтуют. Записи живут 15 минут и выгружаются одним ``DELETE``
перед каждой новой записью — отдельный планировщик не нужен (см. модель).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import MessageIdempotencyKey

#: Записи младше этого возраста считаются живыми: дольше клиентского ретрая,
#: но таблица не растёт бесконечно.
IDEMPOTENCY_TTL = timedelta(minutes=15)


class MessageIdempotencyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(
        self, principal_kind: str, principal_id: UUID, key: str
    ) -> MessageIdempotencyKey | None:
        return await self._session.scalar(
            select(MessageIdempotencyKey).where(
                MessageIdempotencyKey.principal_kind == principal_kind,
                MessageIdempotencyKey.principal_id == principal_id,
                MessageIdempotencyKey.idempotency_key == key,
            )
        )

    async def add(self, row: MessageIdempotencyKey) -> None:
        self._session.add(row)

    async def purge_expired(self, now: datetime | None = None) -> None:
        """Удалить записи старше TTL. Вызывается перед каждой новой записью."""
        cutoff = (now or datetime.now(UTC)) - IDEMPOTENCY_TTL
        await self._session.execute(
            delete(MessageIdempotencyKey).where(MessageIdempotencyKey.created_at < cutoff)
        )