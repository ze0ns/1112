"""Encryption at rest for third-party secrets (AD bind password, SMTP password).

The Fernet key is derived deterministically from ``APP_SECRET_KEY`` so operators
manage exactly one secret. The derived key is never stored in the database or
written to logs.

Empty string is a sentinel meaning "no secret configured" and is stored as-is;
``None`` in the model columns means the same thing.
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings

_INVALID = "stored secret cannot be decrypted (wrong or rotated APP_SECRET_KEY)"


class SecretError(ValueError):
    """Raised when a stored secret cannot be decrypted."""


def _derive_key(secret: str) -> bytes:
    if not secret:
        raise SecretError("APP_SECRET_KEY is not configured")
    return base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())


def _fernet(secret: str | None = None) -> Fernet:
    return Fernet(_derive_key(settings.app_secret_key if secret is None else secret))


def encrypt_secret(plain: str, *, secret: str | None = None) -> str:
    """Encrypt a secret; an empty input is stored unchanged as an empty string."""
    if not plain:
        return ""
    return _fernet(secret).encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str, *, secret: str | None = None) -> str:
    """Decrypt a stored secret.

    Raises ``SecretError`` (a ``ValueError``) for a damaged token or a rotated
    key, so callers surface a configuration problem instead of sending garbage
    credentials to AD or SMTP.
    """
    if not token:
        return ""
    fernet = _fernet(secret)
    try:
        return fernet.decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
        raise SecretError(_INVALID) from exc
