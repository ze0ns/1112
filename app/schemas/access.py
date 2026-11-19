"""Схемы доступа заявителей к сервису.

Два уровня: режим (всем активным или только избранным) и личное разрешение
конкретного сотрудника. Секретов здесь нет, поэтому Read-схема отдаётся как есть.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.infrastructure.db.models.enums import ServiceAccessMode


class ServiceAccessPolicyRead(BaseModel):
    """Текущий режим и сводка по людям — чтобы админ видел цену переключения."""

    mode: ServiceAccessMode
    #: Активные сотрудники, которым выдан доступ вручную.
    granted: int
    #: Все активные сотрудники справочника (служебные учётки не считаются).
    active_total: int


class ServiceAccessPolicyUpdate(BaseModel):
    """Смена режима. ``selected`` не выдаёт и не отзывает доступы — только
    начинает учитывать то, что уже предоставлено администратором."""

    model_config = ConfigDict(extra="forbid")

    mode: ServiceAccessMode


class EmployeeAccessUpdate(BaseModel):
    """Личное разрешение на вход в сервис."""

    model_config = ConfigDict(extra="forbid")

    granted: bool
