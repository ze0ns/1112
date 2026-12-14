"""Local accounts for the staff workspace (engineers and the admin)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, text, true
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

    #: Защита от подбора пароля: счётчик неудачных входов и момент временной
    #: блокировки учётной записи. Сбрасывается успешным входом.
    failed_attempts: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default=text("0")
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Момент последней смены пароля (усечён до секунды — см.
    #: ``security.password_change_timestamp``). JWT с ``iat`` раньше этого
    #: момента считается устаревшим: смена пароля гасит все выданные сессии.
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
