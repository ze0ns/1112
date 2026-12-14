"""Агрегация всех API-маршрутов: единая точка подключения в ``main``.

Каждый подмаршрут сам несёт префикс ``/api/...`` — правило «всё API под /api»
проверяется тестом по ``/openapi.json``, а не соглашением на словах.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import auth, categories, equipment, phonebook, tickets, tools, workspace
from app.api.routes.admin import router as admin_router

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(categories.router)
api_router.include_router(tickets.router)
api_router.include_router(workspace.router)
api_router.include_router(phonebook.router)
api_router.include_router(equipment.router)
api_router.include_router(tools.router)
api_router.include_router(admin_router)

__all__ = ["api_router"]
