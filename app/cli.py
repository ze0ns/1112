"""Операционная CLI: ``python -m app.cli <команда>``.

Команды печатают машиноточаемый JSON, чтобы cron и админские кнопки могли
читать вывод без разбора текста. Код возврата: 0 — успех, 1 — ошибка.

Секреты в вывод не попадают: при сбое наружу идут только тип исключения и
сообщение, усечённое до 300 символов.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from collections.abc import Sequence
from typing import Any

from app.core.security import (
    MIN_PASSWORD_LENGTH,
    hash_password,
    password_change_timestamp,
)
from app.infrastructure.db.models import User, UserRole
from app.infrastructure.db.session import SessionFactory, engine
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.users import UserRepository
from app.services.employee_sync import EmployeeSyncService

MAX_ERROR_LENGTH = 300


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, default=str))


async def seed_admin(login: str, password: str, force: bool) -> int:
    """Создать локального администратора. Идемпотентно без ``--force``."""
    login = login.strip().lower()
    if not login:
        _emit({"status": "error", "error": "login is empty"})
        return 1
    if len(password) < MIN_PASSWORD_LENGTH:
        _emit(
            {
                "status": "error",
                "error": f"password must be at least {MIN_PASSWORD_LENGTH} characters",
            }
        )
        return 1

    async with SessionFactory() as session:
        users = UserRepository(session)
        user = await users.get_by_login(login)

        if user is None:
            await users.add(
                User(
                    login=login,
                    hashed_password=hash_password(password),
                    full_name="Administrator",
                    role=UserRole.ADMIN,
                    password_changed_at=password_change_timestamp(),
                )
            )
            await session.commit()
            _emit({"status": "created", "login": login, "role": UserRole.ADMIN.value})
            return 0

        if force:
            user.hashed_password = hash_password(password)
            user.password_changed_at = password_change_timestamp()
            await users.save(user)
            await session.commit()
            _emit({"status": "updated", "login": login, "role": user.role.value})
            return 0

        _emit({"status": "exists", "login": login, "role": user.role.value})
        return 0


async def sync_employees() -> int:
    """Принудительная синхронизация справочника сотрудников с AD."""
    async with SessionFactory() as session:
        service = EmployeeSyncService(
            session,
            EmployeeRepository(session),
            ConfigRepository(session),
        )
        try:
            result = await service.sync_and_record()
        except Exception as exc:  # noqa: BLE001 - CLI обязан отчитаться, а не упасть
            _emit(
                {
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:MAX_ERROR_LENGTH],
                }
            )
            return 1

    _emit({"status": "ok", **result.as_dict()})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Helpdesk CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    seed = subparsers.add_parser("seed-admin", help="создать или обновить администратора")
    seed.add_argument("--login", help="логин администратора; по умолчанию запрашивается")
    seed.add_argument("--force", action="store_true", help="переписать пароль существующего")

    subparsers.add_parser("sync-employees", help="импортировать сотрудников из Active Directory")
    return parser


async def _run(argv: Sequence[str] | None) -> int:
    try:
        args = build_parser().parse_args(argv)
        if args.command == "seed-admin":
            login = (args.login or "").strip() or input("Логин администратора: ").strip()
            # Пароль только через скрытый ввод: аргумент командной строки виден
            # в `ps` и попадает в shell-историю.
            password = getpass.getpass("Пароль (ввод скрыт): ")
            confirm = getpass.getpass("Повторите пароль: ")
            if password != confirm:
                _emit({"status": "error", "error": "passwords do not match"})
                return 1
            return await seed_admin(login, password, args.force)
        if args.command == "sync-employees":
            return await sync_employees()
        return 2
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    sys.exit(asyncio.run(_run(argv)))


if __name__ == "__main__":
    main()
