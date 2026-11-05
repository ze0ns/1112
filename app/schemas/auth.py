"""Auth-схемы."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    #: Время жизни токена в секундах.
    expires_in: int = Field(ge=1)


class MeResponse(BaseModel):
    """Ответ ``GET /api/auth/me``; собирается из ``Principal``."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: Literal["employee", "user"]
    role: str
    name: str
