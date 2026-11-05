"""Repositories: the only modules that build SQLAlchemy queries.

Every adapter receives an ``AsyncSession`` in the constructor, never commits,
and returns ``(items, total)`` for paginated reads.
"""

from app.infrastructure.repositories.attachments import AttachmentRepository
from app.infrastructure.repositories.categories import CategoryRepository
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository, normalize_username
from app.infrastructure.repositories.logs import LogRepository
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.repositories.users import UserRepository, normalize_login

__all__ = [
    "AttachmentRepository",
    "CategoryRepository",
    "ConfigRepository",
    "EmployeeRepository",
    "LogRepository",
    "MessageRepository",
    "TicketRepository",
    "UserRepository",
    "normalize_login",
    "normalize_username",
]
