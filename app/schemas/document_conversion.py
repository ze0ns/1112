"""Схемы инструмента «PDF -> Word/Excel» и его настроек.

Ключ модели — секрет: в Read вместо значения уходит флаг ``llm_api_key_set``,
а в Update пустая строка означает «не менять» (как у паролей AD/SMTP).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.common import with_secret_flag

MAX_API_KEY_LENGTH = 512
MAX_PROMPT_LENGTH = 20000

PdfKind = Literal["text", "scanned", "mixed"]


class PdfConverterConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    enabled: bool
    llm_base_url: str
    llm_model: str
    llm_api_key_set: bool = False
    llm_system_prompt: str
    llm_temperature: Decimal
    llm_timeout: int

    @model_validator(mode="before")
    @classmethod
    def _mask_secret(cls, data: Any) -> dict[str, Any]:
        return with_secret_flag(data, "llm_api_key_encrypted", "llm_api_key_set")


class PdfConverterConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    llm_base_url: str | None = Field(default=None, max_length=500)
    llm_model: str | None = Field(default=None, max_length=200)
    #: API-ключ; пусто = не менять.
    llm_api_key: str | None = Field(default=None, max_length=MAX_API_KEY_LENGTH)
    llm_system_prompt: str | None = Field(default=None, max_length=MAX_PROMPT_LENGTH)
    llm_temperature: Decimal | None = Field(default=None, ge=0, le=2, decimal_places=2)
    llm_timeout: int | None = Field(default=None, ge=5, le=300)

    @field_validator("llm_base_url", "llm_model", "llm_system_prompt")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return None if value is None else value.strip()

    @model_validator(mode="after")
    def _require_a_change(self) -> PdfConverterConfigUpdate:
        if not self.model_fields_set:
            raise ValueError("Нужно изменить хотя бы один параметр")
        return self


class PdfConverterTestResult(BaseModel):
    ok: bool
    model: str
    latency_ms: int
    reply: str


class PdfConversionResult(BaseModel):
    """Итог конвертации: метаданные и ссылки на готовые файлы."""

    job_id: UUID
    filename: str
    kind: PdfKind
    pages: int
    text_pages: int
    image_pages: int
    ocr_used: bool
    llm_used: bool
    warnings: list[str] = Field(default_factory=list)
    docx_url: str
    xlsx_url: str


__all__ = [
    "PdfConversionResult",
    "PdfConverterConfigRead",
    "PdfConverterConfigUpdate",
    "PdfConverterTestResult",
]
