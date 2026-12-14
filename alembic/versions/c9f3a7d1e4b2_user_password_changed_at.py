"""password change invalidates issued JWTs

Revision ID: c9f3a7d1e4b2
Revises: b8e2f4a6c9d1
Create Date: 2026-12-10 16:40:00.000000

Смена пароля должна гасить уже выданные сессии: токен с ``iat`` раньше
``password_changed_at`` отклоняется на входе в приложение (``deps``).
У старых записей значение NULL — до внедрения функции пароли не менялись
таким образом, и существующие токены продолжают работать.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9f3a7d1e4b2"
down_revision: str | None = "b8e2f4a6c9d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("users", "password_changed_at")