"""Singleton configuration tables for AD/LDAP and SMTP.

Both tables are constrained to a single row with ``id = 1``. Secrets are never
stored in plain text: only Fernet-encrypted ``*_encrypted`` columns exist.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Integer,
    SmallInteger,
    String,
    Text,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.enums import SMTPEncryption
from app.infrastructure.db.models.mixins import TimestampMixin, pg_enum

DEFAULT_USER_FILTER = "(&(objectClass=user)(sAMAccountName=*))"


class ADConfiguration(TimestampMixin, Base):
    """AD/LDAP connection settings used by the employee synchronisation job."""

    __tablename__ = "ad_configuration"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=1,
        autoincrement=False,
    )

    host: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    port: Mapped[int] = mapped_column(
        Integer, nullable=False, default=389, server_default=text("389")
    )
    use_ssl: Mapped[bool] = mapped_column(nullable=False, default=False, server_default=false())

    base_dn: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    bind_dn: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    bind_password_encrypted: Mapped[str | None] = mapped_column(Text)

    user_filter: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        default=DEFAULT_USER_FILTER,
        server_default=DEFAULT_USER_FILTER,
    )

    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_status: Mapped[str | None] = mapped_column(String(20))
    last_sync_error: Mapped[str | None] = mapped_column(Text)


class SMTPConfiguration(TimestampMixin, Base):
    """SMTP settings used for outgoing notifications and the test email."""

    __tablename__ = "smtp_configuration"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=1,
        autoincrement=False,
    )

    host: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    port: Mapped[int] = mapped_column(
        Integer, nullable=False, default=587, server_default=text("587")
    )
    encryption: Mapped[SMTPEncryption] = mapped_column(
        pg_enum(SMTPEncryption, "smtp_encryption"),
        nullable=False,
        default=SMTPEncryption.STARTTLS,
        server_default=text("'starttls'"),
    )

    username: Mapped[str | None] = mapped_column(String(255))
    password_encrypted: Mapped[str | None] = mapped_column(Text)

    from_email: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default=""
    )
    it_email: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default=""
    )
    timeout: Mapped[int] = mapped_column(
        Integer, nullable=False, default=15, server_default=text("15")
    )
