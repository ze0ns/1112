"""Password hashing helpers.

Step 7 needs hashing for ``seed-admin``, so only the CryptContext lives here
for now. Step 8 extends this module with JWT issuing/decoding, ``Principal``
and keeps password helpers untouched.
"""

from __future__ import annotations

from passlib.context import CryptContext

# bcrypt==4.0.1 is pinned in pyproject.toml: passlib 1.7.4 cannot read the
# version metadata of bcrypt 4.1+ and raises at first hash() call.
_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

MIN_PASSWORD_LENGTH = 10


def hash_password(plain_password: str) -> str:
    return _pwd_context.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return _pwd_context.verify(plain_password, hashed_password)
