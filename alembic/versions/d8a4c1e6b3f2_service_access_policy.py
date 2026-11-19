"""service access policy for applicants

Revision ID: d8a4c1e6b3f2
Revises: c7e1a9d4f2b8
Create Date: 2026-11-19 11:30:00.000000

Доступ заявителей к сервису становится управляемым: singleton с режимом
(``all`` — как раньше, ``selected`` — только избранные) и личное разрешение
у карточки сотрудника. Режим по умолчанию ``all``, колонка — ``false``, поэтому
деплой никого не выкидывает: закрытый список включается администратором вручную,
когда разрешения выданы.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8a4c1e6b3f2"
down_revision: str | None = "c7e1a9d4f2b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACCESS_MODE = sa.Enum("all", "selected", name="service_access_mode")


def upgrade() -> None:
    # Тип enum создаётся вместе с таблицей (как в initial schema): явный
    # ACCESS_MODE.create() дал бы второй CREATE TYPE и «type already exists».
    op.create_table(
        "service_access_configuration",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column(
            "mode",
            ACCESS_MODE,
            server_default=sa.text("'all'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name="singleton"),
        sa.PrimaryKeyConstraint("id", name="pk_service_access_configuration"),
    )
    # Строка существует всегда: чтение без create() не должно встречать пустоту.
    op.execute(
        "insert into service_access_configuration (id, mode) values (1, 'all')"
    )

    op.add_column(
        "employees",
        sa.Column(
            "service_access",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    # Закрытый список выбирают именно по этому признаку.
    op.create_index(
        "ix_employees_service_access", "employees", ["service_access"]
    )


def downgrade() -> None:
    op.drop_index("ix_employees_service_access", table_name="employees")
    op.drop_column("employees", "service_access")
    op.drop_table("service_access_configuration")
    # Native enum переживает DROP TABLE — убираем явно, как в initial schema.
    op.execute("DROP TYPE IF EXISTS service_access_mode")
