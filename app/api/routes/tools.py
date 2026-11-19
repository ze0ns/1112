"""Инструменты сервиса: конвертер PDF -> Word/Excel.

Доступ — ``require_pdf_tool``: учётная запись ИТ-отдела либо сотрудник, которому
выдан доступ к сервису (``employees.service_access``). Инструмент платный (OCR +
запрос к модели), поэтому открыт адресно, а не всем заявителям.

Конвертация синхронная (OCR + запрос к модели), поэтому лимиты страниц и
размера проверяются до запуска конвейера.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import FileResponse

from app.api.deps import PdfConversionDep, PdfToolDep
from app.core.config import settings
from app.core.exceptions import FileTooLarge, InvalidFileType
from app.schemas import PdfConversionResult

router = APIRouter(prefix="/api/workspace/tools", tags=["tools"])

PDF_MAGIC = b"%PDF-"
DOWNLOAD_MEDIA: dict[str, str] = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


@router.post(
    "/pdf/convert",
    response_model=PdfConversionResult,
    summary="Преобразовать PDF в Word и Excel",
)
async def convert_pdf(
    principal: PdfToolDep,
    service: PdfConversionDep,
    file: Annotated[UploadFile, File(description="PDF-файл (текстовый или сканы)")],
    force_ocr: Annotated[
        bool,
        Form(description="Распознать все страницы заново, игнорируя текстовый слой"),
    ] = False,
) -> PdfConversionResult:
    content = await file.read()
    if not content:
        raise InvalidFileType("Файл пуст")
    if len(content) > settings.pdf_max_size:
        raise FileTooLarge(
            f"PDF больше {settings.pdf_max_size // (1024 * 1024)} МБ"
        )
    if not content.startswith(PDF_MAGIC):
        raise InvalidFileType("Это не PDF: файл должен начинаться с %PDF-")

    filename = Path(file.filename or "document.pdf").name
    if not filename.lower().endswith(".pdf"):
        filename += ".pdf"

    root = Path(settings.pdf_conversion_dir)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf", dir=root) as tmp:
        tmp.write(content)
        source = Path(tmp.name)
    try:
        return await service.convert(
            source=source,
            filename=filename,
            principal=principal,
            force_ocr=force_ocr,
        )
    finally:
        source.unlink(missing_ok=True)


@router.get(
    "/pdf/{job_id}/download/{fmt}",
    summary="Скачать результат конвертации",
    response_class=FileResponse,
)
async def download_result(
    job_id: UUID,
    fmt: Literal["docx", "xlsx"],
    principal: PdfToolDep,
    service: PdfConversionDep,
) -> FileResponse:
    path = service.job_file(job_id, fmt, principal)
    return FileResponse(
        path,
        media_type=DOWNLOAD_MEDIA[fmt],
        filename=service.download_name(job_id, fmt),
    )


__all__ = ["router"]
