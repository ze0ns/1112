"""Клиент интеграции с CMDB (cmdb.ptgs.ru): оборудование, закреплённое за сотрудником.

Портал ходит в CMDB сервисным токеном (scope ``ci:read``) от имени helpdesk'а:
паролей доменных учётных записей здесь не знает и в CMDB входить «под
заявителем» не может. Фильтр интеграционного эндпоинта работает только по формальной ссылке
``CI.employee_id`` — КЕ с текстовым ответственным (``managed_by``) в этот
канал не попадают; это осознанное ограничение выбранного способа интеграции.

Ошибки CMDB переводятся в доменные исключения портала: заявитель видит
``{"detail": ...}`` той же формы, что и у остального API.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.core.exceptions import Conflict, IntegrationError, NotFound, RateLimited


class CmdbClient:
    """Тонкая обёртка над ``GET /api/integration/v1/cis``.

    ``transport`` — шов для тестов (``httpx.MockTransport``): боевой код его
    не передаёт, клиент сам управляет соединением и таймаутом.
    """

    def __init__(
        self,
        base_url: str,
        token: str | None,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout
        self._transport = transport

    async def list_equipment(
        self, email: str, *, page: int = 1, page_size: int = 50
    ) -> dict[str, Any]:
        """Страница КЕ сотрудника по его email ( ``Page[IntegrationCIOut]`` )."""
        if not self._token:
            raise IntegrationError("Интеграция с CMDB не настроена: укажите сервисный токен")

        params = {"employee_email": email, "page": page, "page_size": page_size}
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.get(
                    "/api/integration/v1/cis", params=params, headers=headers
                )
        except httpx.HTTPError as exc:
            raise IntegrationError(
                "CMDB недоступна: попробуйте позже или обратитесь в ИТ-отдел"
            ) from exc

        if response.status_code == 200:
            payload = response.json()
            if isinstance(payload, dict) and isinstance(payload.get("items"), list):
                return payload
            raise IntegrationError("CMDB ответила неожиданным форматом данных")

        detail = self._detail(response)
        if response.status_code == 404:
            raise NotFound("Сотрудник не найден в CMDB: уточните данные у ИТ-отдела")
        if response.status_code in (409, 422):
            # Дубликат email в справочнике CMDB либо неизвестный статус фильтра.
            raise Conflict(detail or "CMDB отклонила запрос: уточните данные у ИТ-отдела")
        if response.status_code == 429:
            raise RateLimited("CMDB ограничила частоту запросов: подождите и повторите")
        if response.status_code == 401:
            # Сервисный токен не принят: это настройка портала, не ошибка заявителя.
            raise IntegrationError(
                "Сервисный токен CMDB отклонён: сообщите администратору"
            )
        raise IntegrationError(
            f"CMDB ответила ошибкой {response.status_code}: сообщите администратору"
        )

    @staticmethod
    def _detail(response: httpx.Response) -> str:
        """``detail`` из тела ошибки CMDB, если он есть и это строка."""
        try:
            payload = response.json()
        except ValueError:
            return ""
        detail = payload.get("detail") if isinstance(payload, dict) else None
        return detail if isinstance(detail, str) else ""