"""idempotency keys for ticket messages

Revision ID: f2c8d5b1a7e3
Revises: e1b7c4a9d2f6
Create Date: 2026-11-24 14:10:00.000000

Повторная отправка сообщения (ретрай после таймаута, двойной клик) не должна
создавать дубль. Таблица хранит ключ клиента и id получившегося сообщения;
уникальность — на принципала, поэтому одинаковый UUID у двух сотрудников не
конфликтует. TTL 15 минут обеспечивается выгрузкой в сервисе, не constraint.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2c8d5b1a7e3"
down_revision: str | None = "e1b7c4a9d2f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "message_idempotency_keys",
        sa.Column("principal_kind", sa.String(length=10), nullable=False),
        sa.Column("principal_id", sa.UUID(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("ticket_id", sa.UUID(), nullable=False),
        sa.Column("message_id", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["tickets.id"],
            name=op.f("fk_message_idempotency_keys_ticket_id_tickets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["ticket_messages.id"],
            name=op.f("fk_message_idempotency_keys_message_id_ticket_messages"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_message_idempotency_keys")),
        sa.UniqueConstraint(
            "principal_kind",
            "principal_id",
            "idempotency_key",
            name=op.f("uq_message_idempotency_keys_principal_key"),
        ),
    )
    # Выгрузка старых ключей идёт по времени записи.
    op.create_index(
        "ix_message_idempotency_created", "message_idempotency_keys", ["created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_message_idempotency_created", table_name="message_idempotency_keys")
    op.drop_table("message_idempotency_keys")