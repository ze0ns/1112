"""Passwords, JWT issuing/validation and the ``Principal`` identity object.

Layering note: this module is pure core. It never imports ORM models and never
knows about HTTP. The FastAPI dependencies of step 9 translate
``TokenError``/``TokenExpiredError`` into 401 responses.

Secrets rule: tokens, hashes and plaintext passwords must never be logged or
returned by the API.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal

import jwt
from passlib.context import CryptContext

from app.core.config import settings

JWT_ALGORITHM: Final = "HS256"
JWT_ISSUER: Final = "helpdesk"
MIN_PASSWORD_LENGTH: Final = 10

PrincipalKind = Literal["employee", "user"]

#: Roles allowed per kind. An AD employee can never hold a staff role, so a
#: forged token cannot escalate an employee into the workspace.
ALLOWED_ROLES: Final[dict[str, frozenset[str]]] = {
    "employee": frozenset({"employee"}),
    "user": frozenset({"admin", "engineer"}),
}

# bcrypt==4.0.1 is pinned in pyproject.toml: passlib 1.7.4 cannot read the
# version metadata of bcrypt 4.1+ and raises at the first hash() call.
_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


class TokenError(ValueError):
    """Token is missing, malformed, signed by someone else or has bad claims."""


class TokenExpiredError(TokenError):
    """Token is well formed and correctly signed but past its ``exp``."""


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated caller, reconstructed from verified JWT claims only."""

    id: uuid.UUID
    kind: PrincipalKind
    role: str
    name: str

    @property
    def is_staff(self) -> bool:
        return self.kind == "user"

    @property
    def is_admin(self) -> bool:
        return self.kind == "user" and self.role == "admin"


@dataclass(frozen=True, slots=True)
class DecodedToken:
    """Verified token plus its ``iat``: нужен, чтобы сверять выдачу с моментом
    смены пароля (``users.password_changed_at``) и гасить старые сессии."""

    principal: Principal
    issued_at: datetime


def password_change_timestamp() -> datetime:
    """Момент смены пароля, усечённый до секунды.

    JWT хранит ``iat`` с точностью до секунды. Без усечения токен, выданный
    в ту же секунду после смены пароля, получил бы ``iat`` строго меньше
    точного ``password_changed_at`` и тут же был бы признан устаревшим —
    легитимный вход отбрасывался бы. Усечение даёт честную толерантность в
    одну секунду; токены, выпущенные раньше, отсекаются как положено.
    """
    return datetime.now(UTC).replace(microsecond=0)


def hash_password(plain_password: str) -> str:
    return _pwd_context.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return _pwd_context.verify(plain_password, hashed_password)


def create_access_token(principal: Principal, *, expires_minutes: int | None = None) -> str:
    """Sign an access token carrying ``sub/kind/role/name/iat/exp/iss``.

    ``expires_minutes`` exists for tests and short-lived links; production uses
    ``settings.jwt_expire_minutes``.
    """
    if principal.kind not in ALLOWED_ROLES or principal.role not in ALLOWED_ROLES[principal.kind]:
        raise ValueError(f"role {principal.role!r} is not allowed for kind {principal.kind!r}")

    now = datetime.now(UTC)
    ttl = settings.jwt_expire_minutes if expires_minutes is None else expires_minutes
    claims = {
        "sub": str(principal.id),
        "kind": principal.kind,
        "role": principal.role,
        "name": principal.name,
        "iat": now,
        "exp": now + timedelta(minutes=ttl),
        "iss": JWT_ISSUER,
    }
    token = jwt.encode(claims, settings.jwt_secret, algorithm=JWT_ALGORITHM)
    return token if isinstance(token, str) else token.decode("ascii")


def decode_token(token: str) -> DecodedToken:
    """Verify signature, expiry, issuer and claims; return principal and ``iat``."""
    if not token:
        raise TokenError("token is empty")

    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpiredError("token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("token is invalid") from exc

    kind = claims.get("kind")
    role = claims.get("role")
    name = claims.get("name")
    if not isinstance(kind, str) or kind not in ALLOWED_ROLES:
        raise TokenError("token kind claim is invalid")
    if not isinstance(role, str) or role not in ALLOWED_ROLES[kind]:
        raise TokenError("token role claim is invalid")
    if not isinstance(name, str):
        raise TokenError("token name claim is invalid")

    try:
        subject = uuid.UUID(str(claims["sub"]))
    except (ValueError, TypeError) as exc:
        raise TokenError("token subject is not a UUID") from exc

    issued_at = datetime.fromtimestamp(int(claims["iat"]), tz=UTC)
    principal = Principal(id=subject, kind=kind, role=role, name=name)  # type: ignore[arg-type]
    return DecodedToken(principal=principal, issued_at=issued_at)


def decode_access_token(token: str) -> Principal:
    """Verify a token and return only its ``Principal`` (backward-compatible API)."""
    return decode_token(token).principal
