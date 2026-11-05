"""Единая точка записи аудита.

Две колонки автора (``actor_employee_id`` / ``actor_user_id``) — деталь схемы:
её не должен повторять каждый вызывающий код, иначе легко записать Staff-актёра
в колонку сотрудников. Здесь ``Principal`` переводится в правильную колонку.

``commit`` делает вызывающий сервис: лог обязан жить в одной транзакции с
изменением, которое он описывает.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.core.security import Principal
from app.infrastructure.db.models import TicketAction, TicketLog
from app.infrastructure.repositories.logs import LogRepository

#: Размер колонки ticket_logs.text
MAX_LOG_TEXT_LENGTH = 500


def actor_columns(actor: Principal | None) -> tuple[UUID | None, UUID | None]:
    """Разложить принципала на (actor_employee_id, actor_user_id)."""
    if actor is None:
        return None, None
    if actor.kind == "employee":
        return actor.id, None
    return None, actor.id


async def add_log(
    logs: LogRepository,
    ticket_id: UUID,
    action: TicketAction,
    *,
    actor: Principal | None = None,
    text: str = "",
    details: dict[str, Any] | None = None,
) -> TicketLog:
    """Записать событие аудита (без коммита)."""
    employee_id, user_id = actor_columns(actor)
    return await logs.add(
        ticket_id,
        action,
        actor_employee_id=employee_id,
        actor_user_id=user_id,
        text=text[:MAX_LOG_TEXT_LENGTH],
        details=details,
    )
