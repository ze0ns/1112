"""Ticket categories."""

from __future__ import annotations

from sqlalchemy import String, true
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class Category(TimestampMixin, UUIDPrimaryKeyMixin, Base):
    """Ticket category available to requesters.

    Categories are deactivated rather than deleted: existing tickets keep a
    valid ``category_id`` (FK is ``RESTRICT``).
    """

    __tablename__ = "categories"

    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(String(500))
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default=true())
