"""ORM models.

Importing this package registers every model on ``Base.metadata`` so that
Alembic autogenerate and ``configure_mappers()`` see the full schema.

Steps 5-6 extend this module with Employee, User, Ticket, TicketMessage,
TicketAttachment and TicketLog.
"""

from app.infrastructure.db.models.attachment import TicketAttachment
from app.infrastructure.db.models.category import Category
from app.infrastructure.db.models.config import ADConfiguration, SMTPConfiguration
from app.infrastructure.db.models.document_conversion import (
    DEFAULT_SYSTEM_PROMPT,
    DocumentConversionConfiguration,
)
from app.infrastructure.db.models.employee import Employee
from app.infrastructure.db.models.enums import (
    ServiceAccessMode,
    SMTPEncryption,
    TicketAction,
    TicketStatus,
    UserRole,
)
from app.infrastructure.db.models.idempotency import MessageIdempotencyKey
from app.infrastructure.db.models.log import TicketLog
from app.infrastructure.db.models.message import TicketMessage
from app.infrastructure.db.models.phonebook_node import PhonebookNode
from app.infrastructure.db.models.phonebook_organization import PhonebookOrganization
from app.infrastructure.db.models.service_access import ServiceAccessConfiguration
from app.infrastructure.db.models.ticket import Ticket
from app.infrastructure.db.models.user import User

__all__ = [
    "ADConfiguration",
    "Category",
    "DEFAULT_SYSTEM_PROMPT",
    "DocumentConversionConfiguration",
    "Employee",
    "MessageIdempotencyKey",
    "PhonebookNode",
    "PhonebookOrganization",
    "ServiceAccessConfiguration",
    "ServiceAccessMode",
    "SMTPConfiguration",
    "SMTPEncryption",
    "Ticket",
    "TicketAction",
    "TicketAttachment",
    "TicketLog",
    "TicketMessage",
    "TicketStatus",
    "User",
    "UserRole",
]
