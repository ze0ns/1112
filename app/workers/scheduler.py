"""Расписание автоматической синхронизации справочника с AD.

Один периодический фон-задание: каждые ``AD_SYNC_INTERVAL_MINUTES`` минут
проход каталога тем же фоновым вызовом, что и кнопка админа
(``jobs.run_employee_sync``) — результат и причина сбоя читаются из
``ad_configuration``, как и для ручного запуска.

Отдельный планировщик не нужен: для одного задания достаточно asyncio-цикла,
а защита от наложения проходов живёт в самом вызове (флаг в ``jobs``).
Запускается в lifespan приложения; интервал 0 — расписание отключено.
"""

from __future__ import annotations

import asyncio

from app.core.config import settings
from app.core.logging import get_logger
from app.workers import jobs

logger = get_logger(__name__)

_scheduler_task: asyncio.Task | None = None


async def ad_sync_loop() -> None:
    """Проход каталога, затем пауза; первый проход — сразу после старта.

    Ошибка одного прохода не роняет расписание: причина уже записана в
    ``ad_configuration`` сервисом, следующий тик повторит попытку.
    """
    while True:
        try:
            await jobs.run_employee_sync()
        except Exception as exc:  # noqa: BLE001 - расписание не умирает от одного прохода
            logger.warning("AD auto-sync tick failed: %s", type(exc).__name__)
        await asyncio.sleep(settings.ad_sync_interval_minutes * 60)


def start() -> None:
    """Запустить цикл; повторно или с нулевым интервалом — ничего не делает."""
    global _scheduler_task
    if settings.ad_sync_interval_minutes <= 0 or _scheduler_task is not None:
        return
    _scheduler_task = asyncio.create_task(ad_sync_loop(), name="ad-sync-scheduler")
    logger.info(
        "AD auto-sync started: interval=%d min", settings.ad_sync_interval_minutes
    )


async def stop() -> None:
    """Остановить цикл при закрытии приложения."""
    global _scheduler_task
    task, _scheduler_task = _scheduler_task, None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
