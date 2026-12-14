"""Ключи идемпотентности отправки сообщений.

Ретрай после таймаута не должен создавать второе сообщение: клиент шлёт
``Idempotency-Key``, сервер запоминает, какое сообщение получилось, и на
повторный ключ отдаёт его же.

Запись живёт 15 минут — дольше клиентского ретрая, но достаточно мало, чтобы
таблица не росла бесконечно. Выгрузка идёт одной командой ``DELETE`` при каждой
новой записи: отдельный планировщик для этого не нужен.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.mixins import UUIDPrimaryKeyMixin


class MessageIdempotencyKey(UUIDPrimaryKeyMixin, Base):
    """Один ключ одного принципала: повтор возвращает сохранённый ответ.

    Ключ уникален в паре с принципалом, а не глобально: два разных сотрудника
    могут сгенерировать одинаковый UUID, и это не должно ломать отправку.
    ``message_id`` обнуляется при удалении сообщения (``SET NULL``) — запись
    переживает удаление переписки, но повтор тогда просто создаст сообщение.
    """

    __tablename__ = "message_idempotency_keys"
    __table_args__ = (
        UniqueConstraint(
            "principal_kind",
            "principal_id",
            "idempotency_key",
            name="uq_message_idempotency_keys_principal_key",
        ),
        Index("ix_message_idempotency_created", "created_at"),
    )

    #: ``employee`` или ``user`` — те же kind, что в JWT.
    principal_kind: Mapped[str] = mapped_column(String(10), nullable=False)
    principal_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)

    ticket_id: Mapped[UUID] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("ticket_messages.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )