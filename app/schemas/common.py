"""Общие строительные блоки API-схем."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from app.core.pagination import PageParams


class Page[T](BaseModel):
    """Пагинированный ответ: ``{items, total, page, size}`` (PLAN.md раздел 7)."""

    model_config = ConfigDict(from_attributes=True)

    items: list[T]
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    size: int = Field(ge=1, le=100)

    @classmethod
    def build(cls, items: list[T], total: int, params: PageParams) -> Page[T]:
        """Собрать ответ из ``repository.list(...)`` и уже сжатых параметров."""
        return cls(items=items, total=total, page=params.page, size=params.size)


class ErrorResponse(BaseModel):
    """Единая форма ошибки."""

    detail: str


#: Почта ходит по внутреннему домену (``@corp.local``), а ``email_validator``
#: отвергает special-use зоны вроде ``.local`` и одновременно принимает ``a@b``.
#: Для закрытой системы нужнее правило: «локальная часть + домен-хост с точкой».
_EMAIL_PATTERN = re.compile(
    r"^[^\s@,;:<>\"\[\]\\]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


def normalize_email(value: str) -> str:
    """Проверить адрес и нормализовать его в нижний регистр.

    Локальная часть может содержать ``'`` и ``+`` (``o'brien+ticket@corp.local``),
    но не перевод строки и не ``,`` — иначе адрес попадёт в заголовок письма.


    Регистр домена не значим, а в AD mailbox'ы хранятся в lower-case: приведение
    на входе исключает ``IT@Corp.Local`` и ``it@corp.local`` как два разных
    получателя.
    """
    cleaned = value.strip()
    if len(cleaned) > 255:
        raise ValueError("Адрес слишком длинный")
    if cleaned and not _EMAIL_PATTERN.match(cleaned):
        raise ValueError("Некорректный e-mail")
    return cleaned.lower()


def public_attributes(source: object) -> dict[str, object]:
    """ORM-объект или dict -> плоский dict публичных атрибутов.

    Используется схемами конфигурации, чтобы заменить зашифрованное поле на флаг
    «секрет задан». Подходит только для моделей без связей: ``vars()`` отдаёт и
    уже загруженные relationship-атрибуты.
    """
    if isinstance(source, dict):
        return dict(source)
    return {key: value for key, value in vars(source).items() if not key.startswith("_")}


def with_secret_flag(
    source: object, secret_attribute: str, flag_attribute: str
) -> dict[str, object]:
    """Заменяет ``*_encrypted`` на булев флаг; само значение секрета отбрасывается."""
    payload = public_attributes(source)
    encrypted = payload.pop(secret_attribute, None)
    if flag_attribute not in payload:
        payload[flag_attribute] = bool(encrypted)
    return payload
