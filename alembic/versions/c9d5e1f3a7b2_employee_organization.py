"""employee organization + phonebook section headers

Revision ID: c9d5e1f3a7b2
Revises: b8c3d4e5f6a7
Create Date: 2026-11-13 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

revision: str = "c9d5e1f3a7b2"
down_revision: str | None = "b8c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Разделы публичного справочника формируются из поля «организация»
    # карточки сотрудника (AD-атрибут company).
    op.add_column("employees", sa.Column("organization", sa.String(255)))
    op.create_index(
        "ix_employees_org_active",
        "employees",
        ["organization", "is_active"],
    )
    op.create_index(
        "ix_employees_dept_active",
        "employees",
        ["department", "is_active"],
    )
    # Шапка раздела: логотип и контакты уровня организации; заполняет админ.
    op.create_table(
        "phonebook_organizations",
        sa.Column("id", PG_UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(50)),
        sa.Column("email", sa.String(255)),
        sa.Column("site", sa.String(255)),
        sa.Column("address", sa.Text()),
        sa.Column("logo_path", sa.String(255)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("name", name="uq_phonebook_organizations_name"),
    )


def downgrade() -> None:
    op.drop_table("phonebook_organizations")
    op.drop_index("ix_employees_dept_active", table_name="employees")
    op.drop_index("ix_employees_org_active", table_name="employees")
    op.drop_column("employees", "organization")
