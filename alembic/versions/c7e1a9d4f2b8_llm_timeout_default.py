"""raise default LLM timeout for PDF conversion

Revision ID: c7e1a9d4f2b8
Revises: b3d6f8a2c4e1
Create Date: 2026-11-19 11:15:00.000000

Трёхстраничный скан с OCR — это ~14 тыс. символов, и модель отвечает
50–60 секунд. Старый дефолт 60 с обрывал запрос и включал fallback,
из-за чего пользователь получал неструктурированный текст.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e1a9d4f2b8"
down_revision: str | None = "b3d6f8a2c4e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "document_conversion_configuration",
        "llm_timeout",
        existing_type=sa.Integer(),
        existing_nullable=False,
        server_default=sa.text("180"),
    )


def downgrade() -> None:
    op.alter_column(
        "document_conversion_configuration",
        "llm_timeout",
        existing_type=sa.Integer(),
        existing_nullable=False,
        server_default=sa.text("60"),
    )
