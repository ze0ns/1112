"""Схемы страницы «Моё оборудование»: минимальный набор полей интеграционного
контракта CMDB (``IntegrationCIOut``). Состав полей управляется scope-полем
сервисного токена; ``ip`` — PII и приходит ``null``, если поле не включено в
``fields`` токена.
"""

from __future__ import annotations

from pydantic import BaseModel


class EquipmentItem(BaseModel):
    """Одна единица оборудования (КЕ), закреплённая за сотрудником."""

    id: int
    name: str
    #: Тип КЕ из справочника CMDB — приходит уже человеческим названием
    #: («Монитор», «Ноутбук»): интерфейс показывает как есть.
    type: str
    #: purchased / deployment / in_service / repair / archive.
    status: str
    #: Текстовый ответственный (ФИО), если он заполнен в CMDB.
    managed_by: str | None = None
    #: Инвентарный номер (атрибут ``inv``).
    inv: str | None = None
    #: Расположение (атрибут ``locations``).
    location: str | None = None
    #: IP-адрес; ``null``, если поле не входит в разрешённые поля сервисного токена.
    ip: str | None = None