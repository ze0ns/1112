"""FastAPI application entry point."""

from __future__ import annotations

from fastapi import FastAPI

from app.core.config import settings
from app.core.logging import setup_logging

setup_logging()

_is_production = settings.environment == "production"

app = FastAPI(
    title="Helpdesk API",
    version="0.1.0",
    docs_url=None if _is_production else "/docs",
    redoc_url=None if _is_production else "/redoc",
    openapi_url=None if _is_production else "/openapi.json",
)


@app.get("/healthz", tags=["health"], summary="Liveness probe")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
