"""login lockout counters

Revision ID: b8e2f4a6c9d1
Revises: f2c8d5b1a7e3
Create Date: 2026-12-10 15:20:00.000000

Защита локального входа от подбора пароля: в таблице users хранятся счётчик
неудачных попыток и момент временной блокировки. Сбрасывается успешным
входом; блокировка истекает сама, через ``LOGIN_LOCKOUT_MINUTES``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8e2f4a6c9d1"
down_revision: str | None = "f2c8d5b1a7e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("failed_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column("users", sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "locked_until")
    op.drop_column("users", "failed_attempts")
