"""phonebook structure: editable branch/department tree

Revision ID: a7b4c2e9d1f5
Revises: e5f3c9d2a8b1
Create Date: 2026-11-11 17:40:00.000000

"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

revision: str = "a7b4c2e9d1f5"
down_revision: str | None = "e5f3c9d2a8b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Детерминированные UUID сидов: повторный upgrade не плодит дубликаты,
# а downgrade->upgrade возвращает те же строки.
ROOT_BRANCH_ID = "00000000-0000-0000-0000-000000000001"
FEEDBACK_EMPLOYEE_ID = "00000000-0000-0000-0000-000000000002"
FEEDBACK_CATEGORY_ID = "00000000-0000-0000-0000-000000000003"

ROOT_BRANCH_NAME = "Организация"
FEEDBACK_CATEGORY_NAME = "Обратная связь"
FEEDBACK_USERNAME = "svc-feedback"


def upgrade() -> None:
    op.create_table(
        "phonebook_nodes",
        sa.Column("id", PG_UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "parent_id",
            PG_UUID(as_uuid=True),
            sa.ForeignKey(
                "phonebook_nodes.id",
                name="fk_phonebook_nodes_parent_id_phonebook_nodes",
                ondelete="RESTRICT",
            ),
            nullable=True,
        ),
        sa.Column("node_type", sa.String(length=20), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("phone", sa.String(length=50), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("site", sa.String(length=255), nullable=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("ad_path", sa.String(length=1024), nullable=True),
        sa.Column(
            "sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "is_mapped", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("ad_path", name="uq_phonebook_nodes_ad_path"),
        sa.CheckConstraint(
            "node_type IN ('branch', 'department')", name="ck_phonebook_nodes_type"
        ),
        sa.CheckConstraint(
            "node_type <> 'branch' OR parent_id IS NULL",
            name="ck_phonebook_nodes_branch_is_root",
        ),
    )
    op.create_index(
        "ix_phonebook_nodes_parent_sort",
        "phonebook_nodes",
        ["parent_id", "sort_order"],
    )

    op.add_column(
        "employees",
        sa.Column(
            "node_id",
            PG_UUID(as_uuid=True),
            sa.ForeignKey(
                "phonebook_nodes.id",
                name="fk_employees_node_id_phonebook_nodes",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
    )
    op.create_index("ix_employees_node_id", "employees", ["node_id"])
    op.add_column(
        "employees",
        sa.Column(
            "sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
    )

    _seed()


def _seed() -> None:
    """Корневой филиал, служебный заявитель и категория обратной связи.

    Всё — «если не существует»: миграция обязана быть идемпотентной на любой
    копии базы, включая восстановленную из частичного дампа.
    """
    connection = op.get_bind()
    connection.execute(
        sa.text(
            """
            INSERT INTO phonebook_nodes (id, node_type, name, sort_order)
            VALUES (:id, 'branch', :name, 0)
            ON CONFLICT (id) DO NOTHING
            """
        ),
        {"id": uuid.UUID(ROOT_BRANCH_ID), "name": ROOT_BRANCH_NAME},
    )
    connection.execute(
        sa.text(
            """
            INSERT INTO employees
                (id, username, first_name, last_name, is_active, sort_order)
            VALUES (:id, :username, :first_name, :last_name, false, 0)
            ON CONFLICT (username) DO NOTHING
            """
        ),
        {
            "id": uuid.UUID(FEEDBACK_EMPLOYEE_ID),
            "username": FEEDBACK_USERNAME,
            "first_name": "Служебный",
            "last_name": "Обратная связь",
        },
    )
    connection.execute(
        sa.text(
            """
            INSERT INTO categories (id, name, is_active)
            VALUES (:id, :name, true)
            ON CONFLICT (name) DO NOTHING
            """
        ),
        {"id": uuid.UUID(FEEDBACK_CATEGORY_ID), "name": FEEDBACK_CATEGORY_NAME},
    )


def downgrade() -> None:
    op.drop_column("employees", "sort_order")
    op.drop_index("ix_employees_node_id", table_name="employees")
    op.drop_column("employees", "node_id")
    op.drop_index("ix_phonebook_nodes_parent_sort", table_name="phonebook_nodes")
    op.drop_table("phonebook_nodes")
    # Сиды «Обратная связь» и svc-feedback остаются: на них могут ссылаться
    # заявки, а RESTRICT не даст удалить используемые строки. Чистим только то,
    # что заведомо не используется: пустую категорию и пустого служебного
    # сотрудника без заявок удаляем аккуратно, иначе оставляем.
    connection = op.get_bind()
    connection.execute(
        sa.text(
            """
            DELETE FROM categories c
            WHERE c.name = :name
              AND NOT EXISTS (SELECT 1 FROM tickets t WHERE t.category_id = c.id)
            """
        ),
        {"name": FEEDBACK_CATEGORY_NAME},
    )
    connection.execute(
        sa.text(
            """
            DELETE FROM employees e
            WHERE e.username = :username
              AND NOT EXISTS (SELECT 1 FROM tickets t WHERE t.employee_id = e.id)
            """
        ),
        {"username": FEEDBACK_USERNAME},
    )
