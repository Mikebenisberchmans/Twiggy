"""Changing saved preferences from a conversation.

A change that makes the user *safer* (a new allergy, a stricter diet, a lower budget) applies at
once. A change that *loosens* a protection, or moves where food is delivered, is held back as
"pending" until it is sent again with ``confirm=True``. The profile dialog (``PATCH /api/me``) is
the user's own hand on the form, so it does not go through here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy import guardrails
from twiggy.errors import ValidationFailed
from twiggy.geo import CITIES, canonical_city
from twiggy.models import Confirmation, User
from twiggy.schemas import PreferencesOut, PreferencesUpdateOut, ProfileUpdate
from twiggy.services import cart as cart_svc
from twiggy.services import junk, suggestions
from twiggy.services import users as users_svc

MAX_ALLERGENS = 20
# Higher allows more food.
_DIET_RANK = {"jain": 0, "veg": 1, "eggetarian": 2, "nonveg": 3}


@dataclass(slots=True)
class Change:
    diet: str | None = None
    add_allergens: list[str] = field(default_factory=list)
    remove_allergens: list[str] = field(default_factory=list)
    budget: int | None = None
    city: str | None = None
    name: str | None = None
    junk_weekly_limit: int | None = None
    junk_monthly_limit: int | None = None
    remove_junk_limits: list[str] = field(default_factory=list)  # "week", "month"


async def _view(session: AsyncSession, user: User) -> PreferencesOut:
    return PreferencesOut(
        name=user.name, diet=user.diet, allergens=list(user.allergens or []), city=user.city,  # type: ignore[arg-type]
        budget=user.budget, address=user.address,
        junk_weekly_limit=user.junk_weekly_limit, junk_monthly_limit=user.junk_monthly_limit,
        junk=await junk.usage(session, users_svc.to_profile(user)),
        favourites=await suggestions.favourites(session, user.id),
    )  # fmt: skip


async def get(session: AsyncSession, user_id: uuid.UUID) -> PreferencesOut:
    return await _view(session, await users_svc.get_user(session, user_id))


async def update(
    session: AsyncSession, user_id: uuid.UUID, change: Change, confirm: bool = False
) -> PreferencesUpdateOut:
    user = await users_svc.get_user(session, user_id, lock=True)
    add = guardrails.normalize_allergens(change.add_allergens)
    remove = guardrails.normalize_allergens(change.remove_allergens)
    name = change.name.strip() if change.name else None
    new_limits = {"week": change.junk_weekly_limit, "month": change.junk_monthly_limit}
    drop = sorted(set(change.remove_junk_limits))
    if any(new_limits[x] is not None for x in drop):
        raise ValidationFailed("Cannot both set and remove the same junk limit")
    limits_given = bool(drop) or any(v is not None for v in new_limits.values())
    if not (add or remove or name or change.diet or change.budget or change.city or limits_given):
        raise ValidationFailed("No preference to change was given", code="NOTHING_TO_CHANGE")
    if both := sorted(set(add) & set(remove)):
        raise ValidationFailed(f"Cannot both add and remove {', '.join(both)}")

    city = None
    if change.city:
        city = canonical_city(change.city)
        if city is None:
            raise ValidationFailed(
                f"We deliver in {', '.join(CITIES)} only", code="CITY_NOT_SERVED"
            )

    applied: list[str] = []
    pending: list[str] = []
    safe: dict[str, Any] = {}  # written now
    loose: dict[str, Any] = {}  # written only when confirmed
    held: dict[str, Any] = {}  # tool arguments that would confirm ``loose``
    notes: list[str] = []
    current = list(user.allergens or [])

    added = [a for a in add if a not in current]
    removed = [a for a in remove if a in current]
    if len(current) + len(added) > MAX_ALLERGENS:
        raise ValidationFailed(f"At most {MAX_ALLERGENS} allergies can be saved")
    for a in remove:
        if a not in current:
            notes.append(f"{a} was not one of your allergies")
    for a in added:
        applied.append(f"add {a} to your allergies")
        if a not in guardrails.CANONICAL_ALLERGENS:
            notes.append(f"{a} is not a tracked allergen: it is only matched against dish names")
    if removed:
        held["remove_allergens"] = removed
        pending += [f"remove {a} from your allergies" for a in removed]

    if change.diet and change.diet != user.diet:
        text = f"change your diet from {user.diet} to {change.diet}"
        if _DIET_RANK[change.diet] > _DIET_RANK.get(user.diet, 0):
            loose["diet"] = held["diet"] = change.diet
            pending.append(text)
        else:
            safe["diet"] = change.diet
            applied.append(text)
    if change.budget and change.budget != user.budget:
        text = f"change your budget from ₹{user.budget} to ₹{change.budget}"
        if change.budget > user.budget:
            loose["budget"] = held["budget"] = change.budget
            pending.append(text)
        else:
            safe["budget"] = change.budget
            applied.append(text)
    for period, key in (("week", "junk_weekly_limit"), ("month", "junk_monthly_limit")):
        old, new = getattr(user, key), new_limits[period]
        label = f"{'weekly' if period == 'week' else 'monthly'} junk limit"
        if period in drop and old is not None:
            loose[key] = None
            held.setdefault("remove_junk_limits", []).append(period)
            pending.append(f"remove your {label} of {old}")
        elif new is not None and new != old:
            if old is not None and new > old:
                loose[key] = held[key] = new
                pending.append(f"raise your {label} from {old} to {new}")
            else:
                safe[key] = new
                applied.append(f"set your {label} to {new}")
    if city and city != user.city:
        loose["city"] = held["city"] = city
        clears = " and clear your saved street address" if user.address else ""
        pending.append(f"move your city from {user.city} to {city}{clears}")
    if name and name != user.name:
        safe["name"] = name
        applied.append(f"set your name to {name}")

    allergens = current + added
    if confirm:
        safe |= loose
        allergens = [a for a in allergens if a not in removed]
        applied, pending, held = applied + pending, [], {}
        if "city" in loose:
            safe["address"] = ""  # a street in the old city would be wrong on the new order
            notes.append("Add your new street address in your profile")
    if allergens != current:
        safe["allergens"] = allergens

    if safe:
        # model_construct: values are already validated, and a custom allergen must survive.
        patch = ProfileUpdate.model_construct(_fields_set=set(safe), **safe)
        user = await users_svc.update_profile(session, user_id, patch)
        if set(safe) - {"name"}:
            # A preview made under the old rules must be made again.
            await session.execute(
                sql_update(Confirmation)
                .where(Confirmation.user_id == user_id, Confirmation.consumed_at.is_(None))
                .values(superseded_at=datetime.now(UTC))
            )
    cart = await cart_svc.view_cart(session, user_id)
    notes += [w.message for w in cart.warnings if w.code != "HIGH_VALUE"]
    return PreferencesUpdateOut(
        applied=applied, pending=pending, pending_arguments=held or None, notes=notes,
        preferences=await _view(session, user),
    )  # fmt: skip
