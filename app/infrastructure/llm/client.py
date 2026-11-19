"""Клиент OpenAI-совместимого ``/chat/completions``.

Клиент ничего не знает о БД: конфигурацию (URL, модель, расшифрованный ключ)
передаёт сервис. Ключ не попадает ни в логи, ни в тексты ошибок.

Транспорт можно подменить (``transport=``) — так тесты проверяют контракт без
сети и без реальной модели.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.logging import get_logger

DEFAULT_TIMEOUT = 60.0
#: Сколько символов тела ответа писать в лог при ошибке/непонятном ответе.
LOG_BODY_LIMIT = 500
logger = get_logger(__name__)


def safe_endpoint(url: str) -> str:
    """URL для лога без query, fragment и учётных данных.

    Базовый адрес модели может содержать токен в query (``?api_key=...``) или
    логин/пароль в netloc — в журнал они попадать не должны.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<invalid url>"
    host = parts.hostname
    if not parts.scheme or not host:
        return "<invalid url>"
    try:
        port_number = parts.port
    except ValueError:
        return "<invalid url>"
    port = f":{port_number}" if port_number else ""
    return f"{parts.scheme}://{host}{port}{parts.path}"


def _excerpt(value: str, limit: int = LOG_BODY_LIMIT) -> str:
    """Однострочный обрезанный фрагмент тела ответа для журнала."""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _request_id(response: httpx.Response) -> str:
    """Идентификатор запроса на стороне провайдера — полезен в поддержке."""
    for header in ("x-request-id", "request-id", "x-amzn-requestid"):
        value = response.headers.get(header)
        if value:
            return value[:100]
    return "-"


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
        """Один запрос к модели; возвращает текст ответа.

        В журнал пишутся адрес (без секретов), модель, размеры промтов, статус,
        задержка и тело ответа при ошибке — по ним видно, почему модель не
        ответила. Сами тексты документа и API-ключ не логируются.
        """
        try:
            self._config.require_usable()
        except LLMError as exc:
            logger.warning("llm request rejected: %s", exc)
            raise

        endpoint = safe_endpoint(self._config.endpoint)
        logger.info(
            "llm request: endpoint=%s model=%s timeout=%.0fs temperature=%s "
            "system_chars=%d user_chars=%d key=%s",
            endpoint,
            self._config.model,
            self._config.timeout,
            temperature,
            len(system_prompt),
            len(user_prompt),
            "set" if self._config.api_key else "none",
        )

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

        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                timeout=self._config.timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(self._config.endpoint, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.warning(
                "llm timeout: endpoint=%s model=%s timeout=%.0fs elapsed_ms=%d error=%s: %s",
                endpoint,
                self._config.model,
                self._config.timeout,
                elapsed_ms,
                type(exc).__name__,
                exc or "no details",
            )
            logger.debug("llm timeout traceback", exc_info=True)
            raise LLMError(
                f"Модель не ответила за {self._config.timeout:.0f} с "
                f"(таймаут; модель {self._config.model})"
            ) from exc
        except httpx.HTTPError as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.warning(
                "llm connection error: endpoint=%s model=%s elapsed_ms=%d error=%s: %s",
                endpoint,
                self._config.model,
                elapsed_ms,
                type(exc).__name__,
                exc or "no details",
            )
            logger.debug("llm connection traceback", exc_info=True)
            raise LLMError(
                f"Не удалось подключиться к API модели ({type(exc).__name__}): {exc}"
            ) from exc

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        request_id = _request_id(response)

        if response.status_code >= 400:
            # Тело ответа полезно для диагностики, но обрезаем и не светим ключ.
            excerpt = _excerpt(response.text)
            logger.warning(
                "llm http error: endpoint=%s model=%s status=%s latency_ms=%d "
                "request_id=%s content_type=%r body=%r",
                endpoint,
                self._config.model,
                response.status_code,
                elapsed_ms,
                request_id,
                response.headers.get("content-type", ""),
                excerpt,
            )
            raise LLMError(f"API модели вернуло {response.status_code}: {excerpt}")

        try:
            payload = response.json()
        except ValueError as exc:
            logger.warning(
                "llm non-json response: endpoint=%s model=%s status=%s latency_ms=%d "
                "request_id=%s content_type=%r body=%r",
                endpoint,
                self._config.model,
                response.status_code,
                elapsed_ms,
                request_id,
                response.headers.get("content-type", ""),
                _excerpt(response.text),
            )
            raise LLMError(
                "API модели вернуло не JSON "
                f"(status={response.status_code}, "
                f"content-type={response.headers.get('content-type', '?')}): "
                f"{_excerpt(response.text, 200)}"
            ) from exc

        if not isinstance(payload, dict):
            logger.warning(
                "llm unexpected payload: model=%s status=%s latency_ms=%d type=%s body=%r",
                self._config.model,
                response.status_code,
                elapsed_ms,
                type(payload).__name__,
                _excerpt(response.text),
            )
            raise LLMError("Ответ модели не является JSON-объектом")

        choices = payload.get("choices")
        if not choices:
            logger.warning(
                "llm response without choices: model=%s status=%s latency_ms=%d "
                "request_id=%s keys=%s body=%r",
                self._config.model,
                response.status_code,
                elapsed_ms,
                request_id,
                sorted(payload)[:10],
                _excerpt(response.text),
            )
            raise LLMError("Ответ модели не содержит choices")

        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        finish_reason = choice.get("finish_reason")
        text = _content_to_text(message.get("content") if isinstance(message, dict) else None)
        if not text.strip():
            logger.warning(
                "llm empty content: model=%s status=%s latency_ms=%d request_id=%s "
                "finish_reason=%s message=%r body=%r",
                self._config.model,
                response.status_code,
                elapsed_ms,
                request_id,
                finish_reason,
                _excerpt(repr(message), 300),
                _excerpt(response.text),
            )
            raise LLMError(
                "Модель вернула пустой ответ"
                + (f" (finish_reason={finish_reason})" if finish_reason else "")
            )

        logger.info(
            "llm response: endpoint=%s model=%s status=%s latency_ms=%d chars=%d "
            "finish_reason=%s request_id=%s",
            endpoint,
            self._config.model,
            response.status_code,
            elapsed_ms,
            len(text),
            finish_reason,
            request_id,
        )
        return text


__all__ = [
    "DEFAULT_TIMEOUT",
    "LOG_BODY_LIMIT",
    "LLMClient",
    "LLMConfigData",
    "LLMError",
    "safe_endpoint",
]
