"""employee messenger field

Revision ID: e5f3c9d2a8b1
Revises: d4e2b8a1f7c3
Create Date: 2026-11-11 16:30:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5f3c9d2a8b1"
down_revision: str | None = "d4e2b8a1f7c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("messenger", sa.String(length=100), nullable=True))


def downgrade() -> None:
    op.drop_column("employees", "messenger")
