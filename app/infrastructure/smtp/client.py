"""Отправка писем через aiosmtplib.

Клиент асинхронный и ничего не знает о БД: конфигурацию (`host`, зашифрованный
пароль) ему передаёт сервис, а расшифровкой занимается вызывающий слой.

Пароль не попадает ни в логи, ни в текст ошибок.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any

import aiosmtplib
from aiosmtplib.errors import SMTPException

from app.core.exceptions import IntegrationError
from app.core.logging import get_logger
from app.infrastructure.db.models.enums import SMTPEncryption

DEFAULT_TIMEOUT = 15.0
logger = get_logger(__name__)


class RecipientError(ValueError):
    """Получателей нет: это проблема данных/конфигурации, а не почтового сервера."""


@dataclass(frozen=True, slots=True)
class SMTPConfigData:
    """Параметры SMTP из ``smtp_configuration`` (пароль уже расшифрованный)."""

    host: str
    port: int = 587
    encryption: SMTPEncryption = SMTPEncryption.STARTTLS
    username: str | None = None
    password: str | None = None
    from_email: str = ""
    timeout: float = DEFAULT_TIMEOUT

    def require_usable(self) -> None:
        """Проверка конфигурации до подключения к серверу."""
        if not self.host.strip():
            raise IntegrationError("SMTP не настроен: укажите адрес почтового сервера")
        if not self.from_email.strip():
            raise IntegrationError("SMTP не настроен: укажите адрес отправителя (From Email)")
        if self.timeout <= 0:
            raise IntegrationError("Таймаут SMTP должен быть положительным")
        if self.password and not self.username:
            raise IntegrationError("SMTP: пароль задан без имени пользователя")

    @property
    def normalized_encryption(self) -> SMTPEncryption:
        """Принимает и enum, и сырое значение из БД/формы."""
        return SMTPEncryption(self.encryption)

    @property
    def tls_options(self) -> dict[str, Any]:
        """Соответствие режима шифрования параметров aiosmtplib.

        ``ssl`` — явный TLS (SMTPS, handshake до EHLO), ``starttls`` — обновление после
        EHLO, ``none`` — без шифрования (только для изолированного relay).
        """
        encryption = self.normalized_encryption
        if encryption is SMTPEncryption.SSL:
            return {"use_tls": True, "start_tls": False}
        if encryption is SMTPEncryption.STARTTLS:
            return {"use_tls": False, "start_tls": True}
        return {"use_tls": False, "start_tls": False}


def normalize_recipients(to: str | Sequence[str]) -> tuple[str, ...]:
    """Строка или список -> кортеж непустых адресов без дублей.

    Пустой список — ошибка вызывающего кода (например, ``it_email`` не заполнен),
    а не сбой сервера: ``RecipientError`` нельзя перепутать с ``IntegrationError``.
    """
    raw: Sequence[str] = (to,) if isinstance(to, str) else to
    cleaned = tuple(dict.fromkeys(item.strip() for item in raw if item and item.strip()))
    if not cleaned:
        raise RecipientError("Не задан получатель письма")
    return cleaned


class SMTPClient:
    """Один SMTP-сервер, одна отправка за вызов."""

    def __init__(self, config: SMTPConfigData) -> None:
        self._config = config

    def build_message(
        self,
        to: tuple[str, ...],
        subject: str,
        text: str,
        html: str | None = None,
    ) -> EmailMessage:
        message = EmailMessage()
        message["From"] = self._config.from_email
        message["To"] = ", ".join(to)
        message["Subject"] = subject
        message.set_content(text)
        if html:
            # alternatives: text/plain (already set) + text/html
            message.add_alternative(html, subtype="html")
        return message

    async def send(
        self,
        to: str | Sequence[str],
        subject: str,
        text: str,
        html: str | None = None,
    ) -> str:
        """Отправить письмо; возвращает ``message-id`` из ответа сервера."""
        self._config.require_usable()
        recipients = normalize_recipients(to)
        message = self.build_message(recipients, subject, text, html)

        options: dict[str, Any] = {
            "hostname": self._config.host,
            "port": self._config.port,
            "timeout": self._config.timeout,
            **self._config.tls_options,
        }
        if self._config.username:
            options["username"] = self._config.username
        if self._config.password:
            options["password"] = self._config.password

        try:
            responses, message_id = await aiosmtplib.send(message, **options)
        except (SMTPException, OSError) as exc:
            logger.warning(
                "SMTP send failed: %s (host=%s port=%s encryption=%s recipients=%s)",
                type(exc).__name__,
                self._config.host,
                self._config.port,
                self._config.normalized_encryption.value,
                len(recipients),
            )
            raise IntegrationError(
                f"Почтовый сервер недоступен: {type(exc).__name__}: {self._scrub(str(exc))}"
            ) from exc

        logger.info(
            "SMTP sent message-id=%s recipients=%s responses=%s",
            message_id,
            len(recipients),
            len(responses),
        )
        return message_id

    def _scrub(self, text: str) -> str:
        """Избежать утечки пароля даже в тексте ответа сервера."""
        if self._config.password and self._config.password in text:
            return text.replace(self._config.password, "***")
        return text
