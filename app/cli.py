"""Operational command line interface.

Usage:
    python -m app.cli seed-admin [--login LOGIN] [--password PASSWORD] [--force]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence

from sqlalchemy import select

from app.core.config import settings
from app.core.security import MIN_PASSWORD_LENGTH, hash_password
from app.infrastructure.db.models import User, UserRole
from app.infrastructure.db.session import SessionFactory, engine


async def seed_admin(login: str, password: str, force: bool) -> int:
    """Create the local administrator. Idempotent unless ``force`` is given."""
    login = login.strip().lower()
    if not login:
        print("error: login is empty", file=sys.stderr)
        return 1
    if len(password) < MIN_PASSWORD_LENGTH:
        print(
            f"error: password must be at least {MIN_PASSWORD_LENGTH} characters",
            file=sys.stderr,
        )
        return 1

    async with SessionFactory() as session:
        user = await session.scalar(select(User).where(User.login == login))

        if user is None:
            session.add(
                User(
                    login=login,
                    hashed_password=hash_password(password),
                    full_name="Administrator",
                    role=UserRole.ADMIN,
                )
            )
            await session.commit()
            print(f"created admin '{login}'")
            return 0

        if force:
            user.hashed_password = hash_password(password)
            await session.commit()
            print(f"password updated for existing admin '{login}'")
            return 0

        print(f"admin '{login}' already exists (use --force to reset the password)")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Helpdesk CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    seed = subparsers.add_parser("seed-admin", help="create or update the local admin account")
    seed.add_argument("--login", default=settings.admin_login)
    seed.add_argument(
        "--password",
        default=settings.admin_password,
        help="defaults to ADMIN_PASSWORD from the environment",
    )
    seed.add_argument(
        "--force", action="store_true", help="overwrite the password of an existing admin"
    )
    return parser


async def _run(argv: Sequence[str] | None) -> int:
    try:
        args = build_parser().parse_args(argv)
        if args.command == "seed-admin":
            return await seed_admin(args.login, args.password or "", args.force)
        return 2
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    sys.exit(asyncio.run(_run(argv)))


if __name__ == "__main__":
    main()
