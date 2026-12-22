"""Password hashing and JWT access tokens."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from twiggy.config import get_settings
from twiggy.errors import Unauthorized

_hasher = PasswordHasher()
_ALG = "HS256"
_ISS = "twiggy"


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(password: str, hashed: str | None) -> bool:
    if not hashed:
        return False
    try:
        return await asyncio.to_thread(_hasher.verify, hashed, password)
    except (VerificationError, InvalidHashError):
        return False


def create_token(user_id: uuid.UUID, *, ttl_minutes: int | None = None) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    exp = now + timedelta(minutes=ttl_minutes or s.jwt_ttl_minutes)
    payload = {"sub": str(user_id), "iss": _ISS, "iat": now, "exp": exp, "jti": uuid.uuid4().hex}
    return jwt.encode(payload, s.jwt_secret, algorithm=_ALG)


def decode_token(token: str) -> uuid.UUID:
    try:
        payload = jwt.decode(
            token,
            get_settings().jwt_secret,
            algorithms=[_ALG],
            issuer=_ISS,
            options={"require": ["exp", "sub", "iss"]},
        )
        return uuid.UUID(payload["sub"])
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise Unauthorized("Invalid or expired token") from exc
