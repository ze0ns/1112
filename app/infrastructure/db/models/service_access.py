"""Singleton configuration for the applicant-side access policy.

Helpdesk historically let every active AD employee in through SSO. This row
decides whether that stays true (``all``) or the portal becomes a closed pool
where the administrator grants access person by person (``selected``).
"""

from __future__ import annotations

from sqlalchemy import CheckConstraint, SmallInteger, text
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.enums import ServiceAccessMode
from app.infrastructure.db.models.mixins import TimestampMixin, pg_enum


class ServiceAccessConfiguration(TimestampMixin, Base):
    """Кто считается пользователем сервиса со стороны заявителей."""

    __tablename__ = "service_access_configuration"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=1,
        autoincrement=False,
    )

    #: ``all`` — активный сотрудник AD входит свободно; ``selected`` — только
    #: те, кому доступ выдан вручную (``employees.service_access``).
    mode: Mapped[ServiceAccessMode] = mapped_column(
        pg_enum(ServiceAccessMode, "service_access_mode"),
        nullable=False,
        default=ServiceAccessMode.ALL,
        server_default=text("'all'"),
    )


__all__ = ["ServiceAccessConfiguration"]
