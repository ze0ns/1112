"""Sequential human-readable ticket numbers

Revision ID: b8c3d4e5f6a7
Revises: a7b4c2e9d1f5
Create Date: 2026-11-12 14:45:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8c3d4e5f6a7"
down_revision: str | None = "a7b4c2e9d1f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Отдельная последовательность, а не max(number)+1: nextval атомарна при
#: конкурентных созданиях и не требует блокировки таблицы. Нумерация сквозная
#: по всем заявкам (включая обратную связь из справочника).
SEQUENCE_NAME = "ticket_number_seq"


def upgrade() -> None:
    op.execute(f"CREATE SEQUENCE {SEQUENCE_NAME} START WITH 1 INCREMENT BY 1")
    op.add_column(
        "tickets",
        sa.Column(
            "number",
            sa.Integer(),
            nullable=False,
            server_default=sa.text(f"nextval('{SEQUENCE_NAME}')"),
        ),
    )


def downgrade() -> None:
    op.drop_column("tickets", "number")
    op.execute(f"DROP SEQUENCE IF EXISTS {SEQUENCE_NAME}")
