"""Unit tests for secret encryption at rest (step 8)."""

from __future__ import annotations

import base64
import hashlib

import pytest

from app.core.config import settings
from app.core.crypto import SecretError, decrypt_secret, encrypt_secret

OTHER_KEY = "another-secret-key-1234567890"


class TestRoundtrip:
    def test_roundtrip(self) -> None:
        token = encrypt_secret("p@ssw0rd-from-AD")
        assert decrypt_secret(token) == "p@ssw0rd-from-AD"

    def test_roundtrip_non_ascii_and_long(self) -> None:
        for value in ("Пароль@Домен", "x" * 512, "a\nb"):
            assert decrypt_secret(encrypt_secret(value)) == value

    def test_ciphertext_is_not_plaintext(self) -> None:
        secret = "smtp-password-123"
        token = encrypt_secret(secret)
        assert secret not in token
        assert token != secret

    def test_ciphertext_is_non_deterministic(self) -> None:
        first = encrypt_secret("same-value")
        second = encrypt_secret("same-value")
        assert first != second
        assert decrypt_secret(first) == decrypt_secret(second) == "same-value"

    def test_empty_sentinel(self) -> None:
        """Empty string means "no secret configured" and survives unchanged."""
        assert encrypt_secret("") == ""
        assert decrypt_secret("") == ""


class TestFailures:
    def test_foreign_token_is_rejected(self) -> None:
        token = encrypt_secret("secret", secret=OTHER_KEY)
        with pytest.raises(SecretError):
            decrypt_secret(token)

    def test_damaged_token_is_rejected(self) -> None:
        token = encrypt_secret("secret")
        damaged = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
        with pytest.raises(SecretError):
            decrypt_secret(damaged)

    @pytest.mark.parametrize("token", ["not-a-fernet-token", "§§§§"])
    def test_garbage_is_rejected(self, token: str) -> None:
        with pytest.raises(SecretError):
            decrypt_secret(token)

    def test_secret_error_is_a_value_error(self) -> None:
        assert issubclass(SecretError, ValueError)

    def test_missing_app_secret_key_is_reported(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(settings, "app_secret_key", "")
        with pytest.raises(SecretError, match="APP_SECRET_KEY"):
            encrypt_secret("anything")


class TestKeyDerivation:
    def test_derived_key_is_32_bytes_of_sha256(self) -> None:
        derived = base64.urlsafe_b64encode(
            hashlib.sha256(settings.app_secret_key.encode("utf-8")).digest()
        )
        assert len(derived) == 44  # 32 raw bytes -> url-safe base64

    def test_explicit_key_is_used_for_both_directions(self) -> None:
        token = encrypt_secret("ldap-pass", secret=OTHER_KEY)
        assert decrypt_secret(token, secret=OTHER_KEY) == "ldap-pass"
        with pytest.raises(SecretError):
            decrypt_secret(token, secret=OTHER_KEY + "x")
