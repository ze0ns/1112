"""ORM models.

Importing this package registers every model on ``Base.metadata`` so that
Alembic autogenerate and ``configure_mappers()`` see the full schema.

Steps 5-6 extend this module with Employee, User, Ticket, TicketMessage,
TicketAttachment and TicketLog.
"""

from app.infrastructure.db.models.category import Category
from app.infrastructure.db.models.config import ADConfiguration, SMTPConfiguration
from app.infrastructure.db.models.enums import (
    SMTPEncryption,
    TicketAction,
    TicketStatus,
    UserRole,
)

__all__ = [
    "ADConfiguration",
    "Category",
    "SMTPConfiguration",
    "SMTPEncryption",
    "TicketAction",
    "TicketStatus",
    "UserRole",
]
