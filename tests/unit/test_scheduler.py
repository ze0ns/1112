"""Расписание авто-синхронизации с AD: старт/стоп, тики и защита от наложения.

Реальный обход каталога и реальная БД не нужны: ``jobs.run_employee_sync``
заменяется фиксой, а для проверки наложения ``SessionFactory`` — «зависающей»
сессией, чтобы первый проход можно было удержать внутри ``async with``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import settings
from app.main import create_app
from app.workers import jobs, scheduler


class _StopLoop(Exception):
    """Тестовый выход из цикла: поднят фиксой sleep после второго тика."""


@pytest.fixture(autouse=True)
async def _clean_state() -> AsyncIterator[None]:
    """Состояние планировщика и флаг наложения сбрасываются до и после теста."""
    scheduler._scheduler_task = None
    jobs._ad_sync_in_progress = False
    yield
    await scheduler.stop()
    scheduler._scheduler_task = None
    jobs._ad_sync_in_progress = False


class TestSchedulerStartStop:
    async def test_disabled_when_interval_is_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Интервал 0 — расписание не стартует, тиков нет."""
        monkeypatch.setattr(settings, "ad_sync_interval_minutes", 0)
        calls: list[int] = []

        async def fake_sync() -> None:
            calls.append(1)

        monkeypatch.setattr(jobs, "run_employee_sync", fake_sync)

        scheduler.start()

        assert scheduler._scheduler_task is None
        assert calls == []

    async def test_starts_once_and_ignores_second_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Повторный ``start()`` не создаёт второй цикл."""
        monkeypatch.setattr(settings, "ad_sync_interval_minutes", 15)
        calls: list[int] = []

        async def fake_sync() -> None:
            calls.append(1)

        monkeypatch.setattr(jobs, "run_employee_sync", fake_sync)

        scheduler.start()
        first = scheduler._scheduler_task
        assert first is not None and first.get_name() == "ad-sync-scheduler"

        scheduler.start()

        assert scheduler._scheduler_task is first


class TestAdSyncLoop:
    async def test_ticks_and_sleeps_by_interval(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Тик, пауза ``интервал * 60``, тик; пауза читается из настроек."""
        monkeypatch.setattr(settings, "ad_sync_interval_minutes", 15)
        calls: list[int] = []
        sleeps: list[int] = []

        async def fake_sync() -> None:
            calls.append(1)

        async def fake_sleep(seconds: int) -> None:
            sleeps.append(seconds)
            if len(sleeps) == 2:
                raise _StopLoop

        monkeypatch.setattr(jobs, "run_employee_sync", fake_sync)
        monkeypatch.setattr(asyncio, "sleep", fake_sleep)

        with pytest.raises(_StopLoop):
            await scheduler.ad_sync_loop()

        assert calls == [1, 1]
        assert sleeps == [900, 900]

    async def test_failed_tick_does_not_kill_the_loop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Сбой одного прохода не роняет расписание: следующий тик повторит."""
        monkeypatch.setattr(settings, "ad_sync_interval_minutes", 1)
        calls: list[int] = []
        sleeps: list[int] = []

        async def fake_sync() -> None:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("AD unavailable")

        async def fake_sleep(seconds: int) -> None:
            sleeps.append(seconds)
            if len(sleeps) == 2:
                raise _StopLoop

        monkeypatch.setattr(jobs, "run_employee_sync", fake_sync)
        monkeypatch.setattr(asyncio, "sleep", fake_sleep)

        with pytest.raises(_StopLoop):
            await scheduler.ad_sync_loop()

        assert calls == [1, 1]


class _HangingSessionFactory:
    """``SessionFactory``, чей контекст «зависает» в ``__aenter__`` до освобождения.

    Позволяет удержать первый проход синхронизации внутри ``async with`` и
    проверить, что повторный вызов не открывает вторую сессию и не дёргает AD.
    """

    def __init__(self) -> None:
        self.opened = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    def make_factory(self):
        gate = self

        def factory(*_args: Any, **_kwargs: Any) -> _HangingSession:
            return _HangingSession(gate)

        return factory


class _HangingSession:
    def __init__(self, gate: _HangingSessionFactory) -> None:
        self._gate = gate

    async def __aenter__(self) -> SimpleNamespace:
        self._gate.opened += 1
        self._gate.entered.set()
        await self._gate.release.wait()
        return SimpleNamespace()

    async def __aexit__(self, *exc_info: Any) -> None:
        pass


class _FakeSyncService:
    """Место для реального сервиса: сессия фикс-объект, AD не дёргается."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def sync_and_record(self) -> SimpleNamespace:
        return SimpleNamespace(as_dict=lambda: {"status": "ok"})


class TestRunEmployeeSyncGuard:
    """Повторный вызов во время прохода (кнопка админа поверх тика) — пропускается."""

    async def test_second_call_is_skipped_while_first_runs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gate = _HangingSessionFactory()
        monkeypatch.setattr(jobs, "SessionFactory", gate.make_factory())
        monkeypatch.setattr(jobs, "EmployeeSyncService", _FakeSyncService)

        first = asyncio.create_task(jobs.run_employee_sync(), name="first-pass")
        await gate.entered.wait()  # первый проход уже внутри async with

        await jobs.run_employee_sync()  # повторный вызов — сразу пропускается

        assert gate.opened == 1  # вторая сессия не открыта, AD дёргается один раз

        gate.release.set()
        await first


class TestLifespanWiring:
    async def test_lifespan_starts_and_stops_the_scheduler(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        started: list[int] = []
        stopped: list[int] = []

        def fake_start() -> None:
            started.append(1)

        async def fake_stop() -> None:
            stopped.append(1)

        monkeypatch.setattr(scheduler, "start", fake_start)
        monkeypatch.setattr(scheduler, "stop", fake_stop)

        application = create_app()
        async with application.router.lifespan_context(application):
            pass

        assert started == [1]
        assert stopped == [1]
