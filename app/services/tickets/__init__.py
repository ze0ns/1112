"""Сервисы тикетов: чтение, создание, переписка и жизненный цикл."""

from app.services.tickets.creation import TicketCreationService
from app.services.tickets.queries import TicketQueryService

__all__ = ["TicketCreationService", "TicketQueryService"]
