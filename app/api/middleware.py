"""Middleware for handling Idempotency‑Keys and other global request processing.

Current implementation merely extracts the ``Idempotency-Key`` header and
stores it in ``request.state.idempotency_key`` for later use by services.
The middleware can be expanded later (e.g. storing/retrieving responses) but
is registered globally so that every request passes through it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Final

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

#: Длина заголовка не превышает ширину колонки ``message_idempotency_keys.
#: idempotency_key``: заведомо слишком длинный ключ игнорируется (запрос
#: выполняется как обычно, просто без дедупликации) — клиентская ошибка не
#: должна превращаться в 500 на constraint-е.
MAX_IDEMPOTENCY_KEY_LENGTH: Final = 64


class IdempotencyMiddleware(BaseHTTPMiddleware):
    """Read ``Idempotency-Key`` header and expose it via ``request.state``.

    The middleware is intentionally lightweight: it doesn't alter the
    request/response cycle and therefore has no overhead for requests that
    do not provide a key.
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        key = request.headers.get("Idempotency-Key")
        if key and len(key) <= MAX_IDEMPOTENCY_KEY_LENGTH:
            # Store key for downstream use.
            request.state.idempotency_key = key
        return await call_next(request)


# Public API of this module
__all__ = ["IdempotencyMiddleware"]
