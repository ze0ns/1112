"""Header of a public phonebook section («организация»).

Разделы справочника — это различные значения ``Employee.organization``:
сотрудники — источник структуры, поэтому отдельной сущности раздела
дерева не нужно. Но у шапки раздела (логотип, телефон, адрес — как в
демо-справочнике) нет источника в AD, её заполняет администратор.

``name`` совпадает со значением ``Employee.organization`` (UNIQUE);
строка создаётся при первой правке шапки, её отсутствие означает
«шапки нет — показываем только название раздела».
"""

from __future__ import annotations

from sqlalchemy import String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class PhonebookOrganization(TimestampMixin, UUIDPrimaryKeyMixin, Base):
    """Шапка раздела публичного справочника.

    Путь наружу не отдаётся: логотип доступен только через
    ``GET /api/phonebook/organizations/{name}/logo``.
    """

    __tablename__ = "phonebook_organizations"
    __table_args__ = (
        UniqueConstraint("name", name="uq_phonebook_organizations_name"),
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(50))
    email: Mapped[str | None] = mapped_column(String(255))
    site: Mapped[str | None] = mapped_column(String(255))
    address: Mapped[str | None] = mapped_column(Text)
    #: Имя файла логотипа внутри var/uploads/phonebook/. NULL — шапка без логотипа.
    logo_path: Mapped[str | None] = mapped_column(String(255))
