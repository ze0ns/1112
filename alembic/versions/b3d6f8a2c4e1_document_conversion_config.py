"""document conversion configuration

Revision ID: b3d6f8a2c4e1
Revises: f1a3c7e5b9d2
Create Date: 2026-11-19 10:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.infrastructure.db.models.document_conversion import DEFAULT_SYSTEM_PROMPT

revision: str = "b3d6f8a2c4e1"
down_revision: str | None = "f1a3c7e5b9d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Singleton-настройки инструмента «PDF -> Word/Excel»: ключ модели
    # хранится только в зашифрованном виде (Fernet, как у AD/SMTP).
    op.create_table(
        "document_conversion_configuration",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("llm_base_url", sa.String(length=500), server_default="", nullable=False),
        sa.Column("llm_model", sa.String(length=200), server_default="", nullable=False),
        sa.Column("llm_api_key_encrypted", sa.Text(), nullable=True),
        sa.Column(
            "llm_system_prompt",
            sa.Text(),
            server_default=DEFAULT_SYSTEM_PROMPT,
            nullable=False,
        ),
        sa.Column(
            "llm_temperature",
            sa.Numeric(precision=3, scale=2),
            server_default=sa.text("0.20"),
            nullable=False,
        ),
        sa.Column("llm_timeout", sa.Integer(), server_default=sa.text("60"), nullable=False),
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
        sa.CheckConstraint(
            "llm_temperature >= 0 AND llm_temperature <= 2",
            name="llm_temperature_range",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("document_conversion_configuration")
