"""Панель администратора: ``/api/admin/*``.

Гард ``require_admin`` вешается на агрегирующий маршрутизатор, поэтому ни один
подмаршрут не может остаться без него; в обработчиках он продублирован как
тип зависимости — чтобы опечатка в префиксе не открыла доступ инженеру.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import require_admin
from app.api.routes.admin import categories, config, employees, phonebook, users

router = APIRouter(
    prefix="/api/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)
router.include_router(config.router)
router.include_router(categories.router)
router.include_router(users.router)
router.include_router(employees.router)
router.include_router(phonebook.router)

__all__ = ["router"]
