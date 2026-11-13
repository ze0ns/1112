"""Разбор multipart-формы создания заявки.

Общий код для маршрута заявителя (``POST /api/tickets``) и staff-маршрута
workspace: одна форма, один формат 422. Маршруты не дублируют эти детали —
здесь они публичные контракты слоя API.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import File, Form, HTTPException, UploadFile, status
from pydantic import ValidationError

FormFields = Annotated[str, Form()]
CategoryId = Annotated[str, Form()]
OptionalFile = Annotated[UploadFile | None, File()]


def form_error(exc: ValidationError) -> HTTPException:
    """422 в той же форме, что и у автоматической валидации FastAPI."""
    detail: list[dict[str, Any]] = [
        {"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]}
        for error in exc.errors()
    ]
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)


def file_or_none(attachment: UploadFile | None) -> UploadFile | None:
    """Фронтенд отправляет пустое поле ``file``, когда файл не выбран."""
    if attachment is None or not (attachment.filename or "").strip():
        return None
    return attachment
