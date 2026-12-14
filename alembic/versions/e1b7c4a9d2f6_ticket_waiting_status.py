"""ticket status waiting for applicant

Revision ID: e1b7c4a9d2f6
Revises: d8a4c1e6b3f2
Create Date: 2026-11-24 13:40:00.000000

Статус «ждёт заявителя»: инженер ответил и ждёт реакции, заявка остаётся за
ним. Значение добавляется в существующий PG-enum — операция аддитивная, строки
не переписываются и деплой не меняет ни одной заявки.

Отдельной колонки ``waiting_since`` нет: время перехода есть в аудите
(``ticket_logs``), а индекс ``ix_tickets_status_created`` уже покрывает фильтр
пула по новому статусу.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e1b7c4a9d2f6"
down_revision: str | None = "d8a4c1e6b3f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Порядок значений в типе после отката — как в initial schema.
OLD_VALUES = ("new", "in_progress", "closed")


def upgrade() -> None:
    # ADD VALUE нельзя использовать в той же транзакции, где значение пишется в
    # строки, поэтому миграция только расширяет тип. IF NOT EXISTS делает
    # повторный прогон безопасным (тип мог быть расширен вручную).
    op.execute("ALTER TYPE ticket_status ADD VALUE IF NOT EXISTS 'waiting'")


def downgrade() -> None:
    # Postgres не умеет DROP VALUE: значение уходит только пересозданием типа.
    # Сначала проверяем, что терять нечего — иначе откат молча испортил бы
    # заявки, которые сейчас ждут заявителя.
    bind = op.get_bind()
    used = bind.execute(
        sa.text("SELECT count(*) FROM tickets WHERE status = 'waiting'")
    ).scalar_one()
    if used:
        raise RuntimeError(
            f"Нельзя убрать статус 'waiting': {used} заявок в этом статусе. "
            "Переведите их в 'in_progress' или 'closed' и повторите откат."
        )

    values = ", ".join(f"'{value}'" for value in OLD_VALUES)
    op.execute("ALTER TYPE ticket_status RENAME TO ticket_status_old")
    op.execute(f"CREATE TYPE ticket_status AS ENUM ({values})")
    op.execute("ALTER TABLE tickets ALTER COLUMN status DROP DEFAULT")
    op.execute(
        "ALTER TABLE tickets ALTER COLUMN status TYPE ticket_status "
        "USING status::text::ticket_status"
    )
    op.execute("ALTER TABLE tickets ALTER COLUMN status SET DEFAULT 'new'")
    op.execute("DROP TYPE ticket_status_old")