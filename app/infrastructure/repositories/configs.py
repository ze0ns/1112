"""Persistence adapter for the AD and SMTP configuration singletons.

Both tables hold exactly one row (``CHECK id = 1``). This repository stores and
reads values as-is: encryption of ``bind_password`` / ``password`` belongs to
``SettingsService`` (step 18), which is the only place that knows the key.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import (
    ADConfiguration,
    DocumentConversionConfiguration,
    SMTPConfiguration,
)

SINGLETON_ID = 1

AD_FIELDS: frozenset[str] = frozenset(
    {
        "host",
        "port",
        "use_ssl",
        "base_dn",
        "bind_dn",
        "bind_password_encrypted",
        "user_filter",
        "last_sync_at",
        "last_sync_status",
        "last_sync_error",
    }
)

SMTP_FIELDS: frozenset[str] = frozenset(
    {
        "host",
        "port",
        "encryption",
        "username",
        "password_encrypted",
        "from_email",
        "it_email",
        "timeout",
    }
)

PDF_CONVERTER_FIELDS: frozenset[str] = frozenset(
    {
        "enabled",
        "llm_base_url",
        "llm_model",
        "llm_api_key_encrypted",
        "llm_system_prompt",
        "llm_temperature",
        "llm_timeout",
    }
)


def _check_fields(values: Mapping[str, Any], allowed: frozenset[str], name: str) -> None:
    unknown = sorted(set(values) - allowed)
    if unknown:
        raise ValueError(f"{name}: неизвестные поля конфигурации: {', '.join(unknown)}")


class ConfigRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_ad(self, *, create: bool = True) -> ADConfiguration:
        """Return the AD configuration row, creating a blank one on first use."""
        config = await self._session.get(ADConfiguration, SINGLETON_ID)
        if config is None:
            if not create:
                raise LookupError("ad_configuration row is missing")
            config = ADConfiguration(id=SINGLETON_ID)
            self._session.add(config)
            await self._session.flush()
        return config

    async def get_smtp(self, *, create: bool = True) -> SMTPConfiguration:
        config = await self._session.get(SMTPConfiguration, SINGLETON_ID)
        if config is None:
            if not create:
                raise LookupError("smtp_configuration row is missing")
            config = SMTPConfiguration(id=SINGLETON_ID)
            self._session.add(config)
            await self._session.flush()
        return config

    async def get_pdf_converter(self, *, create: bool = True) -> DocumentConversionConfiguration:
        """Return the PDF converter settings row, creating a blank one on first use."""
        config = await self._session.get(DocumentConversionConfiguration, SINGLETON_ID)
        if config is None:
            if not create:
                raise LookupError("document_conversion_configuration row is missing")
            config = DocumentConversionConfiguration(id=SINGLETON_ID)
            self._session.add(config)
            await self._session.flush()
        return config

    async def upsert_ad(self, values: Mapping[str, Any]) -> ADConfiguration:
        _check_fields(values, AD_FIELDS, "ad_configuration")
        config = await self.get_ad()
        for key, value in values.items():
            setattr(config, key, value)
        await self._session.flush()
        return config

    async def upsert_smtp(self, values: Mapping[str, Any]) -> SMTPConfiguration:
        _check_fields(values, SMTP_FIELDS, "smtp_configuration")
        config = await self.get_smtp()
        for key, value in values.items():
            setattr(config, key, value)
        await self._session.flush()
        return config

    async def upsert_pdf_converter(
        self, values: Mapping[str, Any]
    ) -> DocumentConversionConfiguration:
        _check_fields(values, PDF_CONVERTER_FIELDS, "document_conversion_configuration")
        config = await self.get_pdf_converter()
        for key, value in values.items():
            setattr(config, key, value)
        await self._session.flush()
        return config
