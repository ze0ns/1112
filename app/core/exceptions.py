"""Domain-level errors raised by services and mapped to HTTP by the app.

Services raise these without importing FastAPI semantics into business logic.
``register_error_handlers`` is the single place where ``DomainError`` becomes a
JSON response, so the API keeps one error shape: ``{"detail": "..."}``
(see PLAN.md section 7).

The application assembly (step 24) installs the handlers on the real app; tests
install them on a test app.
"""

from __future__ import annotations

from collections.abc import Awaitable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse


class DomainError(Exception):
    """Base class for expected failures of the business layer."""

    status_code: int = 500
    default_detail = "Внутренняя ошибка сервера"
    headers: dict[str, str] | None = None

    def __init__(self, detail: str | None = None, *, headers: dict[str, str] | None = None) -> None:
        self.detail = detail or self.default_detail
        self.headers = self.__class__.headers if headers is None else headers
        super().__init__(self.detail)


class NotFound(DomainError):
    """Also used for objects the caller is not allowed to know about."""

    status_code = 404
    default_detail = "Объект не найден"


class Conflict(DomainError):
    status_code = 409
    default_detail = "Действие противоречит текущему состоянию объекта"


class Forbidden(DomainError):
    status_code = 403
    default_detail = "Недостаточно прав для выполнения действия"


class RateLimited(DomainError):
    """Публичные формы без авторизации: лимит отправок в единицу времени.

    ``Retry-After`` выставляется в месте raise — окно троттлинга знает сервис,
    а не базовый класс.
    """

    status_code = 429
    default_detail = "Слишком много обращений подряд, попробуйте позже"


class Unauthorized(DomainError):
    status_code = 401
    default_detail = "Требуется авторизация"
    headers = {"WWW-Authenticate": "Bearer"}


class IntegrationError(DomainError):
    """AD/SMTP unavailable or misconfigured: the API itself is healthy."""

    status_code = 502
    default_detail = "Внешняя система недоступна"


class FileTooLarge(DomainError):
    status_code = 413
    default_detail = "Файл превышает допустимый размер"


class InvalidFileType(DomainError):
    status_code = 415
    default_detail = "Тип файла не поддерживается"


def register_error_handlers(app: FastAPI) -> None:
    """Map ``DomainError`` to the unified JSON error body."""

    @app.exception_handler(DomainError)
    async def _domain_error_handler(
        request: Request, exc: DomainError
    ) -> Awaitable[Response] | Response:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )
