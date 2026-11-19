"""Клиент OpenAI-совместимого ``/chat/completions``.

Клиент ничего не знает о БД: конфигурацию (URL, модель, расшифрованный ключ)
передаёт сервис. Ключ не попадает ни в логи, ни в тексты ошибок.

Транспорт можно подменить (``transport=``) — так тесты проверяют контракт без
сети и без реальной модели.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.core.logging import get_logger

DEFAULT_TIMEOUT = 60.0
logger = get_logger(__name__)


class LLMError(RuntimeError):
    """Модель недоступна или вернула непригодный ответ."""


@dataclass(frozen=True, slots=True)
class LLMConfigData:
    """Параметры модели из ``document_conversion_configuration``."""

    base_url: str
    model: str
    api_key: str | None = None
    timeout: float = DEFAULT_TIMEOUT

    def require_usable(self) -> None:
        if not self.base_url.strip():
            raise LLMError("Не задан адрес API модели")
        if not self.model.strip():
            raise LLMError("Не задано имя модели")

    @property
    def endpoint(self) -> str:
        """``{base}/chat/completions``; полный URL допускается как есть."""
        base = self.base_url.strip().rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"


def _content_to_text(content: Any) -> str:
    """``content`` бывает строкой или списком частей (мультимодальные ответы)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return ""


class LLMClient:
    def __init__(
        self,
        config: LLMConfigData,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._transport = transport

    async def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.2,
    ) -> str:
        """Один запрос к модели; возвращает текст ответа."""
        self._config.require_usable()
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"

        body = {
            "model": self._config.model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        try:
            async with httpx.AsyncClient(
                timeout=self._config.timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(self._config.endpoint, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"Модель не ответила за {self._config.timeout:.0f} с"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"Не удалось подключиться к API модели: {exc}") from exc

        if response.status_code >= 400:
            # Тело ответа полезно для диагностики, но обрезаем и не светим ключ.
            excerpt = response.text[:300].replace("\n", " ")
            raise LLMError(f"API модели вернуло {response.status_code}: {excerpt}")

        try:
            payload = response.json()
        except ValueError as exc:
            raise LLMError("API модели вернуло не JSON") from exc

        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not choices:
            raise LLMError("Ответ модели не содержит choices")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        text = _content_to_text(message.get("content") if isinstance(message, dict) else None)
        if not text.strip():
            raise LLMError("Модель вернула пустой ответ")
        return text


__all__ = ["DEFAULT_TIMEOUT", "LLMClient", "LLMConfigData", "LLMError"]
