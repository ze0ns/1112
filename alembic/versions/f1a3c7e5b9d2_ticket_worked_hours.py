"""ticket worked hours

Revision ID: f1a3c7e5b9d2
Revises: d2e9f1a4c7b8
Create Date: 2026-11-17 10:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1a3c7e5b9d2"
down_revision: str | None = "d2e9f1a4c7b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Отработанные часы ставит исполнитель при закрытии; необязательно,
    # поэтому колонка допускает NULL без server_default.
    op.add_column("tickets", sa.Column("worked_hours", sa.Numeric(6, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("tickets", "worked_hours")
