"""Local accounts for the staff workspace (engineers and the admin)."""

from __future__ import annotations

from sqlalchemy import String, true
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.enums import UserRole
from app.infrastructure.db.models.mixins import UUIDPrimaryKeyMixin, pg_enum


class User(UUIDPrimaryKeyMixin, Base):
    """Local engineer/admin account authenticated with login + password.

    Only the password hash is stored. ``role`` is a native PostgreSQL enum so
    that the admin/engineer distinction is enforced at the database level too.
    """

    __tablename__ = "users"

    login: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(pg_enum(UserRole, "user_role"), nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default=true())
