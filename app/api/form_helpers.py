"""Разбор multipart-формы создания заявки и сообщения.

Общий код для маршрута заявителя (``POST /api/tickets``) и staff-маршрута
workspace: одна форма, один формат 422. Маршруты не дублируют эти детали —
здесь они публичные контракты слоя API.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import File, Form, HTTPException, Request, UploadFile, status
from pydantic import ValidationError
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.infrastructure.storage.local import UploadSource
from app.schemas import MessageCreate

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


def file_or_none(attachment: UploadSource | None) -> UploadSource | None:
    """Фронтенд отправляет пустое поле ``file``, когда файл не выбран."""
    if attachment is None or not (attachment.filename or "").strip():
        return None
    return attachment


async def message_payload(request: Request) -> tuple[MessageCreate, UploadSource | None]:
    """Сообщение переписки: JSON без файла или форма с вложением.

    JSON-контракт сохранён намеренно: его используют письма и интеграции, и
    ломать его ради вложений нельзя. Форма добавляет ровно одно поле —
    ``attachment``; всё остальное проверяет та же схема ``MessageCreate``.

    Разбор формы отдаёт ``starlette.UploadFile`` (FastAPI оборачивает его только
    при объявлении ``File()``-параметра), поэтому тип проверяется по базовому
    классу, а наружу идёт протокол ``UploadSource`` — сервису нужны лишь имя,
    MIME и чтение.
    """
    content_type = (request.headers.get("content-type") or "").lower()
    if content_type.startswith(
        ("multipart/form-data", "application/x-www-form-urlencoded")
    ):
        form = await request.form()
        upload = form.get("attachment")
        attachment = upload if isinstance(upload, StarletteUploadFile) else None
        try:
            data = MessageCreate.model_validate({"body": form.get("body")})
        except ValidationError as exc:
            raise form_error(exc) from exc
        return data, file_or_none(attachment)

    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Тело сообщения должно быть JSON-объектом или multipart-формой",
        ) from exc
    try:
        data = MessageCreate.model_validate(payload)
    except ValidationError as exc:
        raise form_error(exc) from exc
    return data, None
