"""Users, profiles and the delivery location derived from them."""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from typing import cast

from argon2 import PasswordHasher
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy.config import get_settings
from twiggy.errors import Conflict, Unauthorized, ValidationFailed
from twiggy.geo import CITY_CENTROIDS
from twiggy.models import User
from twiggy.schemas import (
    Diet,
    EnglishStt,
    EvalTokenIn,
    Language,
    LoginIn,
    ProfileOut,
    ProfileUpdate,
    ShareMode,
    SignupIn,
)
from twiggy.security import hash_password, verify_password
from twiggy.speech.catalog import canonical_voice


@dataclass(frozen=True, slots=True)
class Profile:
    """Immutable snapshot of what guardrails and ETA need to know about a user."""

    user_id: uuid.UUID
    diet: str
    allergens: tuple[str, ...]
    city: str
    address: str
    lat: float
    lng: float
    budget: int
    junk_weekly_limit: int | None = None
    junk_monthly_limit: int | None = None


def to_profile(u: User) -> Profile:
    c_lat, c_lng = CITY_CENTROIDS[u.city]
    return Profile(
        user_id=u.id,
        diet=u.diet,
        allergens=tuple(u.allergens or ()),
        city=u.city,
        address=u.address or f"{u.city} (city centre)",
        lat=u.lat if u.lat is not None and u.lng is not None else c_lat,
        lng=u.lng if u.lat is not None and u.lng is not None else c_lng,
        budget=u.budget,
        junk_weekly_limit=u.junk_weekly_limit,
        junk_monthly_limit=u.junk_monthly_limit,
    )


def profile_out(u: User) -> ProfileOut:
    return ProfileOut(
        id=str(u.id),
        email=u.email,
        name=u.name,
        diet=cast(Diet, u.diet),
        allergens=list(u.allergens or []),
        city=u.city,
        address=u.address,
        lat=u.lat,
        lng=u.lng,
        budget=u.budget,
        junk_weekly_limit=u.junk_weekly_limit,
        junk_monthly_limit=u.junk_monthly_limit,
        share_mode=cast(ShareMode, u.share_mode),
        language=cast(Language, u.language),
        tts_voice=u.tts_voice,
        tts_normalize=u.tts_normalize,
        english_stt=cast(EnglishStt, u.english_stt),
        voice_onboarded=u.voice_onboarded,
    )


async def get_user(session: AsyncSession, user_id: uuid.UUID, *, lock: bool = False) -> User:
    stmt = select(User).where(User.id == user_id)
    if lock:
        stmt = stmt.with_for_update(key_share=True)
    user = (await session.execute(stmt)).scalar_one_or_none()
    if user is None:
        raise Unauthorized("User no longer exists")
    return user


async def signup(session: AsyncSession, data: SignupIn) -> User:
    email = data.email.strip().lower()
    exists = await session.scalar(
        select(func.count()).select_from(User).where(func.lower(User.email) == email)
    )
    if exists:
        raise Conflict("An account with this email already exists", code="EMAIL_TAKEN")
    user = User(
        email=email,
        password_hash=await hash_password(data.password),
        name=data.name, diet=data.diet, allergens=data.allergens, city=data.city,
        address=data.address, lat=data.lat, lng=data.lng, budget=data.budget,
        language=get_settings().default_language,
        tts_voice=canonical_voice(get_settings().default_voice) or "Ahana",
    )  # fmt: skip
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:  # lost a race with a concurrent signup
        raise Conflict("An account with this email already exists", code="EMAIL_TAKEN") from exc
    return user


async def login(session: AsyncSession, data: LoginIn) -> User:
    email = data.email.strip().lower()
    user = (
        await session.execute(select(User).where(func.lower(User.email) == email))
    ).scalar_one_or_none()
    # Always run a verify so timing does not reveal whether the email exists.
    ok = await verify_password(data.password, user.password_hash if user else _DUMMY_HASH)
    if not user or not ok:
        raise Unauthorized("Invalid email or password", code="INVALID_CREDENTIALS")
    return user


# A real argon2 hash, so verifying against it costs the same as for a real user.
_DUMMY_HASH = PasswordHasher().hash(secrets.token_hex(16))


async def update_profile(session: AsyncSession, user_id: uuid.UUID, patch: ProfileUpdate) -> User:
    user = await get_user(session, user_id, lock=True)
    changes = patch.model_dump(exclude_unset=True)
    if "city" in changes and changes["city"] != user.city and not {"lat", "lng"} & changes.keys():
        # Moving city invalidates the old geocode.
        user.lat = user.lng = None
    for key, value in changes.items():
        if value is None and key in {
            "name",
            "diet",
            "allergens",
            "city",
            "address",
            "budget",
            "share_mode",
            "language",
            "tts_voice",
            "tts_normalize",
            "english_stt",
            "voice_onboarded",
        }:
            continue
        setattr(user, key, value)
    if (user.lat is None) != (user.lng is None):
        raise ValidationFailed("lat and lng must be set together")
    await session.flush()
    return user


async def create_eval_user(session: AsyncSession, data: EvalTokenIn) -> User:
    user = User(
        email=f"eval-{secrets.token_hex(8)}@eval.twiggy.local",
        password_hash=None, name="Eval User", diet=data.diet, allergens=data.allergens,
        city=data.city, address=f"Eval address, {data.city}", budget=data.budget, is_eval=True, language="english",
    )  # fmt: skip
    session.add(user)
    await session.flush()
    return user
