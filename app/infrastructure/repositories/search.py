"""Shared helpers for ILIKE free-text search in repositories."""

from __future__ import annotations

ILIKE_ESCAPE = "\\"


def escape_ilike(value: str) -> str:
    """Neutralise ``%``, ``_`` and the escape character in user input.

    Without this, a search box would let a user type ``%`` and match every row
    (or ``_`` and silently widen the query). PostgreSQL needs ``ESCAPE`` to be
    declared on the ``ILIKE`` expression for this to take effect.
    """
    return (
        value.replace(ILIKE_ESCAPE, ILIKE_ESCAPE * 2)
        .replace("%", ILIKE_ESCAPE + "%")
        .replace("_", ILIKE_ESCAPE + "_")
    )


def like_pattern(value: str) -> str:
    """Wrap an escaped fragment in a substring pattern."""
    return f"%{escape_ilike(value.strip())}%"
