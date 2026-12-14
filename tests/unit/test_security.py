"""Unit tests for password hashing and JWT handling (step 8)."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest

from app.core.config import settings
from app.core.security import (
    JWT_ALGORITHM,
    JWT_ISSUER,
    MIN_PASSWORD_LENGTH,
    Principal,
    TokenError,
    TokenExpiredError,
    create_access_token,
    decode_access_token,
    decode_token,
    hash_password,
    password_change_timestamp,
    verify_password,
)


def make_principal(kind: str = "user", role: str = "engineer") -> Principal:
    return Principal(id=uuid.uuid4(), kind=kind, role=role, name="Test Subject")  # type: ignore[arg-type]


class TestPasswords:
    def test_hash_then_verify_roundtrip(self) -> None:
        digest = hash_password("Sup3rSecret!")
        assert verify_password("Sup3rSecret!", digest)

    def test_wrong_password_is_rejected(self) -> None:
        digest = hash_password("Sup3rSecret!")
        assert not verify_password("Sup3rSecret", digest)

    def test_hash_is_salted_and_bcrypt(self) -> None:
        first = hash_password("same-password")
        second = hash_password("same-password")
        assert first != second
        assert first.startswith("$2b$")
        assert "same-password" not in first

    def test_min_password_length_contract(self) -> None:
        assert MIN_PASSWORD_LENGTH == 10


class TestTokens:
    def test_roundtrip_restores_principal(self) -> None:
        principal = make_principal()
        assert decode_access_token(create_access_token(principal)) == principal

    def test_decode_token_carries_issued_at(self) -> None:
        principal = make_principal()
        decoded = decode_token(create_access_token(principal))
        assert decoded.principal == principal
        # iat хранится в JWT с точностью до секунды; отклонение меньше секунды.
        assert abs(decoded.issued_at - datetime.now(UTC)) < timedelta(seconds=1)
        assert decoded.issued_at.tzinfo is not None

    def test_password_change_timestamp_is_truncated_to_second(self) -> None:
        # Усечение нужно, чтобы токен, выданный в ту же секунду после смены
        # пароля, не отбрасывался как устаревший (iat в JWT — целые секунды).
        stamp = password_change_timestamp()
        assert stamp.microsecond == 0
        assert abs(stamp - datetime.now(UTC)) < timedelta(seconds=1)

    def test_employee_principal_roundtrip(self) -> None:
        principal = make_principal(kind="employee", role="employee")
        decoded = decode_access_token(create_access_token(principal))
        assert decoded.kind == "employee"
        assert decoded.role == "employee"
        assert not decoded.is_staff
        assert not decoded.is_admin

    def test_admin_flags(self) -> None:
        admin = make_principal(role="admin")
        decoded = decode_access_token(create_access_token(admin))
        assert decoded.is_staff and decoded.is_admin

    def test_claims_match_contract(self) -> None:
        principal = make_principal()
        claims: dict[str, Any] = jwt.decode(
            create_access_token(principal),
            settings.jwt_secret,
            algorithms=[JWT_ALGORITHM],
        )
        assert set(claims) == {"sub", "kind", "role", "name", "iat", "exp", "iss"}
        assert claims["sub"] == str(principal.id)
        assert claims["iss"] == JWT_ISSUER

    def test_default_ttl_comes_from_settings(self) -> None:
        claims: dict[str, Any] = jwt.decode(
            create_access_token(make_principal()),
            settings.jwt_secret,
            algorithms=[JWT_ALGORITHM],
        )
        ttl_minutes = (claims["exp"] - claims["iat"]) / 60
        assert ttl_minutes == pytest.approx(settings.jwt_expire_minutes, abs=1)

    def test_expired_token_rejected(self) -> None:
        token = create_access_token(make_principal(), expires_minutes=-1)
        with pytest.raises(TokenExpiredError):
            decode_access_token(token)

    def test_token_signed_with_other_secret_rejected(self) -> None:
        now = int(time.time())
        forged: dict[str, Any] = {
            "sub": str(uuid.uuid4()),
            "kind": "user",
            "role": "admin",
            "name": "attacker",
            "iat": now,
            "exp": now + 3600,
            "iss": JWT_ISSUER,
        }
        token = jwt.encode(forged, "attacker-key-that-is-long-enough-32b", algorithm=JWT_ALGORITHM)
        with pytest.raises(TokenError):
            decode_access_token(token)

    @pytest.mark.parametrize(
        "mutate",
        [
            pytest.param(lambda c: c.pop("exp"), id="missing-exp"),
            pytest.param(lambda c: c.pop("sub"), id="missing-sub"),
            pytest.param(lambda c: c.pop("iat"), id="missing-iat"),
            pytest.param(lambda c: c.update(iss="someone-else"), id="wrong-issuer"),
            pytest.param(lambda c: c.update(kind="wizard"), id="unknown-kind"),
            pytest.param(lambda c: c.update(role="admin", kind="employee"), id="role-escalation"),
            pytest.param(lambda c: c.update(sub="not-a-uuid"), id="non-uuid-subject"),
        ],
    )
    def test_bad_claims_rejected(self, mutate) -> None:
        issued_at = int(time.time())
        claims: dict[str, Any] = {
            "sub": str(uuid.uuid4()),
            "kind": "user",
            "role": "engineer",
            "name": "Ok",
            "iat": issued_at,
            "exp": issued_at + 3600,
            "iss": JWT_ISSUER,
        }
        mutate(claims)
        token = jwt.encode(claims, settings.jwt_secret, algorithm=JWT_ALGORITHM)
        with pytest.raises(TokenError):
            decode_access_token(token)

    def test_tampered_signature_rejected(self) -> None:
        token = create_access_token(make_principal())
        head, payload, signature = token.split(".")
        flipped = ("B" if signature[0] != "B" else "A") + signature[1:]
        with pytest.raises(TokenError):
            decode_access_token(f"{head}.{payload}.{flipped}")

    @pytest.mark.parametrize("token", ["", "not.a.jwt", "abc123", "§÷±"])
    def test_garbage_rejected(self, token: str) -> None:
        with pytest.raises(TokenError):
            decode_access_token(token)

    def test_issuing_forbidden_role_is_refused(self) -> None:
        principal = Principal(id=uuid.uuid4(), kind="employee", role="admin", name="x")
        with pytest.raises(ValueError):
            create_access_token(principal)
