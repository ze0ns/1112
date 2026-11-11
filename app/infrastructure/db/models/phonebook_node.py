"""Editable tree of the phonebook: branches and departments.

Источник сотрудников — Active Directory, поэтому дерево гибридное:

* узлы, созданные синхронизацией, несут ``ad_path`` — путь из строки
  ``department`` с разделителем «/»; синхронизация находит узел по нему и
  не создаёт дубликат;
* переименования и переносы, сделанные администратором, меняют только
  ``name``/``parent_id`` и никогда не трогают ``ad_path``, поэтому привязка
  сотрудников переживает ручные правки.

Контактные данные отдела/филиала живут здесь же: у узла нет источника в AD,
их заполняет администратор.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.infrastructure.db.models.employee import Employee


class PhonebookNode(TimestampMixin, UUIDPrimaryKeyMixin, Base):
    """Верхний уровень (филиал) или подразделение справочника.

    Филиал — корень дерева (``parent_id IS NULL``); подразделения вкладываются
    в филиалы и друг в друга. Пустой узел удаляется, непустой защищён
    ``RESTRICT`` и проверкой сервиса (409).
    """

    __tablename__ = "phonebook_nodes"
    __table_args__ = (
        UniqueConstraint("ad_path", name="uq_phonebook_nodes_ad_path"),
        CheckConstraint(
            "node_type IN ('branch', 'department')",
            name="ck_phonebook_nodes_type",
        ),
        # Филиал — всегда корень; подразделение может вкладываться в филиал
        # или в другое подразделение (пути AD вида «Управление/ОП …»).
        CheckConstraint(
            "node_type <> 'branch' OR parent_id IS NULL",
            name="ck_phonebook_nodes_branch_is_root",
        ),
        Index("ix_phonebook_nodes_parent_sort", "parent_id", "sort_order"),
    )

    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("phonebook_nodes.id", ondelete="RESTRICT"),
    )
    node_type: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(50))
    email: Mapped[str | None] = mapped_column(String(255))
    site: Mapped[str | None] = mapped_column(String(255))
    address: Mapped[str | None] = mapped_column(Text)
    #: Путь из AD, по которому синхронизация находит узел. NULL у узлов,
    #: созданных администратором вручную: каталог про них не знает.
    ad_path: Mapped[str | None] = mapped_column(String(1024))
    sort_order: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default=text("0")
    )
    #: Узел создан синхронизацией, а не администратором.
    is_mapped: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default=text("false")
    )

    parent: Mapped[PhonebookNode | None] = relationship(
        remote_side="PhonebookNode.id",
        back_populates="children",
        lazy="raise",
    )
    children: Mapped[list[PhonebookNode]] = relationship(
        back_populates="parent",
        cascade="save-update, merge",
        passive_deletes=True,  # RESTRICT на parent_id: БД сама откажет (409 в сервисе)
        lazy="selectin",
        order_by="PhonebookNode.sort_order, PhonebookNode.name",
    )
    employees: Mapped[list[Employee]] = relationship(
        lazy="raise",
    )

    @property
    def is_branch(self) -> bool:
        return self.node_type == "branch"
