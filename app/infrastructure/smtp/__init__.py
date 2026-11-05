"""Пакет отправки почты (асинхронный aiosmtplib-клиент)."""

from app.infrastructure.smtp.client import (
    DEFAULT_TIMEOUT,
    RecipientError,
    SMTPClient,
    SMTPConfigData,
    normalize_recipients,
)

__all__ = [
    "DEFAULT_TIMEOUT",
    "RecipientError",
    "SMTPClient",
    "SMTPConfigData",
    "normalize_recipients",
]
