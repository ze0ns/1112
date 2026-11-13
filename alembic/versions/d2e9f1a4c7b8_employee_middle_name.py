"""employee middle name from AD cn

Revision ID: d2e9f1a4c7b8
Revises: c9d5e1f3a7b2
Create Date: 2026-11-13 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d2e9f1a4c7b8"
down_revision: str | None = "c9d5e1f3a7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Отчество живёт в AD-атрибуте cn («Фамилия Имя Отчество»); если запись
    # не разбивается на три слова — поле пустое, как у большинства сотрудников.
    op.add_column(
        "employees",
        sa.Column("middle_name", sa.String(length=100), server_default="", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("employees", "middle_name")
