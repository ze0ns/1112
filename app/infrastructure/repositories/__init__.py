"""Repositories: the only modules that build SQLAlchemy queries.

Every adapter receives an ``AsyncSession`` in the constructor, never commits,
and returns ``(items, total)`` for paginated reads.
"""

from app.infrastructure.repositories.categories import CategoryRepository
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository, normalize_username
from app.infrastructure.repositories.users import UserRepository, normalize_login

__all__ = [
    "CategoryRepository",
    "ConfigRepository",
    "EmployeeRepository",
    "UserRepository",
    "normalize_login",
    "normalize_username",
]
