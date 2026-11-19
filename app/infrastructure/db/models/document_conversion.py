"""Singleton configuration for the PDF -> Word/Excel converter.

The converter calls an OpenAI-compatible chat-completions endpoint. As with the
AD/SMTP singletons, the API key is never stored in plain text: only the Fernet
encrypted ``llm_api_key_encrypted`` column exists.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.mixins import TimestampMixin

DEFAULT_SYSTEM_PROMPT = (
    "Ты — помощник, который превращает текст документа в структурированный JSON "
    "для последующей сборки файлов Word и Excel. Верни строго один JSON-объект "
    "без пояснений и без markdown-разметки:\n"
    '{"title": "Заголовок документа", "blocks": [\n'
    '  {"type": "heading", "level": 1, "text": "Раздел"},\n'
    '  {"type": "paragraph", "text": "Абзац текста"},\n'
    '  {"type": "list", "items": ["Пункт 1", "Пункт 2"]},\n'
    '  {"type": "table", "title": "Название таблицы", '
    '"columns": ["Колонка 1", "Колонка 2"], "rows": [["a", "b"]]}\n'
    "]}\n"
    "Правила: сохраняй порядок и смысл исходного текста, не выдумывай данные; "
    "таблицы оформляй блоком table, перечисления — блоком list; если текст "
    "не содержит таблиц, верни пустой список блоков table."
)


class DocumentConversionConfiguration(TimestampMixin, Base):
    """Settings of the staff-only PDF conversion tool."""

    __tablename__ = "document_conversion_configuration"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint(
            "llm_temperature >= 0 AND llm_temperature <= 2",
            name="llm_temperature_range",
        ),
    )

    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=1,
        autoincrement=False,
    )

    #: Общий выключатель инструмента (кнопка в интерфейсе остаётся, запрос — 503).
    enabled: Mapped[bool] = mapped_column(nullable=False, default=True, server_default=true())

    #: Базовый URL OpenAI-совместимого API, например ``https://api.openai.com/v1``.
    llm_base_url: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    llm_model: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", server_default=""
    )
    llm_api_key_encrypted: Mapped[str | None] = mapped_column(Text)

    llm_system_prompt: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=DEFAULT_SYSTEM_PROMPT,
        server_default=DEFAULT_SYSTEM_PROMPT,
    )
    llm_temperature: Mapped[Decimal] = mapped_column(
        Numeric(3, 2),
        nullable=False,
        default=Decimal("0.20"),
        server_default=text("0.20"),
    )
    #: Таймаут одного запроса к модели, секунды. Скан на 3 страницы после OCR —
    #: ~14 тыс. символов, ответ занимает 50–60 с, поэтому дефолт с запасом.
    llm_timeout: Mapped[int] = mapped_column(
        Integer, nullable=False, default=180, server_default=text("180")
    )

    #: Пустая модель или URL — «LLM не настроена»: конвертер работает без неё.
    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_model)


__all__ = ["DEFAULT_SYSTEM_PROMPT", "DocumentConversionConfiguration"]
