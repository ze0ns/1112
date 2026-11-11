"""employee position, mobile phone and note

Revision ID: d4e2b8a1f7c3
Revises: c3f1a7d92b64
Create Date: 2026-11-11 15:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4e2b8a1f7c3"
down_revision: str | None = "c3f1a7d92b64"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("position", sa.String(length=150), nullable=True))
    op.add_column("employees", sa.Column("mobile_phone", sa.String(length=50), nullable=True))
    op.add_column("employees", sa.Column("note", sa.String(length=500), nullable=True))


def downgrade() -> None:
    op.drop_column("employees", "note")
    op.drop_column("employees", "mobile_phone")
    op.drop_column("employees", "position")
