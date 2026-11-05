"""Помощник для уникальности: гонка превращается в ``Conflict``, а не в 500.

Проверка «такого имени уже нет» до вставки закрывает основной путь, но между
проверкой и ``INSERT`` влетает второй запрос. Тогда PostgreSQL срывает
``UNIQUE``/индекс в ``IntegrityError`` и **портит всю транзакцию**. Спасательная
точка (SAVEPOINT) локализует провал: транзакция вызывающего остаётся живой,
можно корректно отдать 409 и не потерять уже сделанное в этом запросе.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict


@asynccontextmanager
async def savepoint_as_conflict(session: AsyncSession, detail: str) -> AsyncIterator[AsyncSession]:
    """Выполнить тело внутри SAVEPOINT; ``IntegrityError`` -> ``Conflict``."""
    try:
        async with session.begin_nested():
            yield session
    except IntegrityError as exc:
        raise Conflict(detail) from exc
