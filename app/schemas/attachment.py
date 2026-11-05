"""Схемы вложений.

``stored_path`` — путь внутри хранилища — в API **не отдаётся**: он ничего не
значит для клиента, а его знание упрощает жизнь атакующему.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class AttachmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    content_type: str
    size_bytes: int
    created_at: datetime
    message_id: UUID | None = None
