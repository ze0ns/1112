"""Админ: конфигурация AD/SMTP и проверка почты.

Секреты наружу не отдаются ни в каком виде: вместо значения — флаг
``*_password_set`` (схемы ``*Read``).
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import AdminDep, PdfConversionDep, SettingsServiceDep
from app.schemas import (
    LDAPConfigRead,
    LDAPConfigUpdate,
    PdfConverterConfigRead,
    PdfConverterConfigUpdate,
    PdfConverterTestResult,
    SMTPConfigRead,
    SMTPConfigUpdate,
    SMTPTestRequest,
    SMTPTestResult,
)

router = APIRouter(prefix="/config", tags=["admin"])


@router.get("/ldap", response_model=LDAPConfigRead, summary="Параметры Active Directory")
async def get_ldap(principal: AdminDep, service: SettingsServiceDep) -> LDAPConfigRead:
    return await service.get_ldap()


@router.put("/ldap", response_model=LDAPConfigRead, summary="Сохранить параметры AD")
async def update_ldap(
    payload: LDAPConfigUpdate, principal: AdminDep, service: SettingsServiceDep
) -> LDAPConfigRead:
    return await service.update_ldap(payload)


@router.get("/smtp", response_model=SMTPConfigRead, summary="Параметры SMTP")
async def get_smtp(principal: AdminDep, service: SettingsServiceDep) -> SMTPConfigRead:
    return await service.get_smtp()


@router.put("/smtp", response_model=SMTPConfigRead, summary="Сохранить параметры SMTP")
async def update_smtp(
    payload: SMTPConfigUpdate, principal: AdminDep, service: SettingsServiceDep
) -> SMTPConfigRead:
    return await service.update_smtp(payload)


@router.get(
    "/pdf-converter",
    response_model=PdfConverterConfigRead,
    summary="Настройки конвертера PDF",
)
async def get_pdf_converter(
    principal: AdminDep, service: PdfConversionDep
) -> PdfConverterConfigRead:
    return await service.get_config()


@router.put(
    "/pdf-converter",
    response_model=PdfConverterConfigRead,
    summary="Сохранить настройки конвертера PDF",
)
async def update_pdf_converter(
    payload: PdfConverterConfigUpdate,
    principal: AdminDep,
    service: PdfConversionDep,
) -> PdfConverterConfigRead:
    return await service.update_config(payload)


@router.post(
    "/pdf-converter/test",
    response_model=PdfConverterTestResult,
    summary="Проверить соединение с моделью конвертера",
)
async def test_pdf_converter(
    principal: AdminDep, service: PdfConversionDep
) -> PdfConverterTestResult:
    return await service.test_llm()


@router.post(
    "/smtp/test",
    response_model=SMTPTestResult,
    summary="Отправить тестовое письмо (синхронно, с таймаутом из настроек)",
)
async def test_smtp(
    payload: SMTPTestRequest, principal: AdminDep, service: SettingsServiceDep
) -> SMTPTestResult:
    """Ждём ответа сервера намеренно: кнопка «проверить» бессмысленна без результата.

    Ошибка SMTP приходит как 502 с текстом причины — это диагностика, а не
    потерянная заявка.
    """
    message_id = await service.send_test_email(payload.to_email)
    return SMTPTestResult(to=payload.to_email, message_id=message_id)
