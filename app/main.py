"""Точка входа: маршруты, обработка ошибок, health checks и раздача интерфейса.

Здесь единственный раз собираются сквозные правила HTTP:

* все API — под ``/api`` (агрегатор ``app.api.router``);
* ``DomainError`` -> ``{"detail": "..."}``, 401 обязательно с ``WWW-Authenticate``;
* ошибка, до которой не дошёл ни один обработчик, не утаскивает внутренние
  сообщения к пользователю: 500 с нейтральным текстом, трейс — только в лог;
* OpenAPI и docs выключены в production;
* таблицы не создаются: схема приходит из миграций Alembic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.deps import get_storage
from app.api.middleware import IdempotencyMiddleware
from app.api.router import api_router
from app.core.config import settings
from app.core.exceptions import NotFound, register_error_handlers
from app.core.logging import get_logger, setup_logging
from app.infrastructure.db.session import check_database, engine
from app.workers import scheduler

logger = get_logger(__name__)

APP_TITLE = "Helpdesk API"
APP_VERSION = "0.1.0"

#: Страницы интерфейса: путь URL -> файл внутри ``frontend/``.
PAGES: dict[str, str] = {
    "/": "index.html",
    "/workspace/login": "workspace/login.html",
    "/workspace": "workspace/index.html",
    "/workspace/config": "workspace/admin.html",
    "/workspace/phonebook": "workspace/phonebook.html",
    "/workspace/tools/pdf": "workspace/tools-pdf.html",
    "/my-equipment": "equipment.html",
    "/phonebook": "phonebook.html",
    "/phonebook/print": "phonebook-print.html",
}

#: Разрешённые заголовки CORS — только те, что реально использует фронтенд.
CORS_ALLOW_HEADERS = ("Authorization", "Content-Type")
CORS_ALLOW_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def is_production() -> bool:
    return settings.environment.strip().lower() == "production"


def _page_file(relative: str) -> Path:
    """Путь к странице. Каталог читается при запросе, а не при импорте."""
    root = settings.frontend_dir.resolve()
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        raise NotFound("Страница не найдена")
    return candidate


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Подготовить каталог загрузок и освобождать пул при остановке."""
    storage = get_storage()
    storage.ensure_root()
    logger.info(
        "helpdesk started: env=%s uploads=%s frontend=%s",
        settings.environment,
        storage.root,
        settings.frontend_dir,
    )
    if not is_production() and settings.sso_shared_secret is None:
        logger.warning(
            "applicant dev login is enabled via GET /api/auth/sso?username=<login>; "
            "do not expose this instance outside a trusted network"
        )
    scheduler.start()
    try:
        yield
    finally:
        await scheduler.stop()
        await engine.dispose()
        logger.info("database pool disposed")


def create_app() -> FastAPI:
    """Собрать приложение. Вызывается один раз при импорте модуля."""
    production = is_production()
    application = FastAPI(
        title=APP_TITLE,
        version=APP_VERSION,
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        openapi_url=None if production else "/openapi.json",
        lifespan=lifespan,
    )
    register_error_handlers(application)

    @application.exception_handler(Exception)
    async def _unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": "Внутренняя ошибка сервера, обратитесь в ИТ-отдел"},
        )

    # Idempotency-Key кладётся в request.state для сервисов. Регистрируется
    # всегда, а не только вместе с CORS: иначе в production (пустой
    # CORS_ORIGINS) ключ молча теряется.
    application.add_middleware(IdempotencyMiddleware)

    origins = settings.cors_origins_list
    if origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=list(CORS_ALLOW_METHODS),
            allow_headers=list(CORS_ALLOW_HEADERS),
        )

    application.include_router(api_router)

    @application.get("/healthz", tags=["health"], summary="Жив ли процесс")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/healthz/db", tags=["health"], summary="Доступна ли база")
    async def healthz_db() -> JSONResponse:
        try:
            reachable = await check_database()
        except Exception:  # noqa: BLE001 - проба не должна ронять probe
            logger.warning("database probe failed", exc_info=True)
            reachable = False
        if not reachable:
            return JSONResponse(status_code=503, content={"detail": "База данных недоступна"})
        return JSONResponse(status_code=200, content={"status": "ok", "database": "reachable"})

    def _register_page(path: str, filename: str) -> None:
        @application.get(path, tags=["ui"], include_in_schema=False, summary=f"Страница {path}")
        async def _page() -> FileResponse:
            return FileResponse(_page_file(filename))

    for path, filename in PAGES.items():
        _register_page(path, filename)

    # Два каталога статики: /static (стили, картинки) и /assets (скрипты
    # страниц). Монтируем только существующие, иначе StaticFiles отвечает 500.
    for mount_name in ("static", "assets"):
        directory = settings.frontend_dir / mount_name
        if directory.is_dir():
            application.mount(f"/{mount_name}", StaticFiles(directory=directory), name=mount_name)
    return application


setup_logging()
app = create_app()
