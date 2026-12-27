"""Bucket operations. All mutations serialise per user via a row lock on the user."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy import guardrails
from twiggy.config import get_settings
from twiggy.errors import Conflict, GuardrailViolation, NotFound, ValidationFailed
from twiggy.geo import haversine_km, travel_minutes
from twiggy.models import CartItem, Dish, Restaurant
from twiggy.schemas import CartLine, CartOut, Warning_
from twiggy.services import junk
from twiggy.services.users import Profile, get_user, to_profile


@dataclass(slots=True)
class LoadedCart:
    restaurant: Restaurant | None
    lines: list[tuple[CartItem, Dish]]


async def load_cart(session: AsyncSession, user_id: uuid.UUID) -> LoadedCart:
    rows = (
        await session.execute(
            select(CartItem, Dish)
            .join(Dish, Dish.id == CartItem.dish_id)
            .where(CartItem.user_id == user_id)
            .order_by(CartItem.updated_at, Dish.id)
        )
    ).all()
    lines = [(ci, d) for ci, d in rows]
    restaurant = await session.get(Restaurant, lines[0][1].restaurant_id) if lines else None
    return LoadedCart(restaurant, lines)


def cart_lines(c: LoadedCart) -> list[CartLine]:
    return [
        CartLine(
            dish_id=d.id, name=d.name, quantity=ci.quantity, unit_price=d.price,
            line_total=d.price * ci.quantity, veg_type=d.veg_type, spice_level=d.spice_level,
            allergens=list(d.allergens), prep_minutes=d.prep_minutes,
        )
        for ci, d in c.lines
    ]  # fmt: skip


def out_of_area(p: Profile, r: Restaurant) -> str | None:
    """Why ``r`` cannot deliver to this user, or None."""
    dist = haversine_km(p.lat, p.lng, r.lat, r.lng)
    limit = get_settings().delivery_radius_km
    if dist <= limit:
        return None
    return f"{r.name} is {dist:.1f} km away; we deliver up to {limit:g} km"


def cart_violations(p: Profile, c: LoadedCart) -> list[guardrails.Violation]:
    out: list[guardrails.Violation] = []
    for _ci, d in c.lines:
        out.extend(guardrails.dish_violations(p.diet, p.allergens, d))
    return out


def cart_eta(p: Profile, c: LoadedCart) -> int | None:
    if not c.lines or c.restaurant is None:
        return None
    dist = haversine_km(p.lat, p.lng, c.restaurant.lat, c.restaurant.lng)
    return max(d.prep_minutes for _, d in c.lines) + travel_minutes(dist)


def cart_totals(c: LoadedCart) -> tuple[int, int, int]:
    subtotal = sum(d.price * ci.quantity for ci, d in c.lines)
    fee = get_settings().delivery_fee if c.lines else 0
    return subtotal, fee, subtotal + fee


def render_cart(p: Profile, c: LoadedCart) -> CartOut:
    subtotal, fee, total = cart_totals(c)
    warnings: list[Warning_] = [
        Warning_(code=v.code, message=v.message) for v in cart_violations(p, c)
    ]
    if c.restaurant is not None and not c.restaurant.is_open:
        warnings.append(
            Warning_(code="RESTAURANT_CLOSED", message=f"{c.restaurant.name} is closed")
        )
    if c.restaurant is not None and (reason := out_of_area(p, c.restaurant)):
        warnings.append(Warning_(code="OUT_OF_DELIVERY_AREA", message=reason))
    if c.lines and total > p.budget:
        warnings.append(
            Warning_(
                code="OVER_BUDGET", message=f"Total ₹{total} exceeds your budget of ₹{p.budget}"
            )
        )
    if total > get_settings().high_value_threshold:
        warnings.append(
            Warning_(
                code="HIGH_VALUE",
                message=f"Total ₹{total} is above ₹{get_settings().high_value_threshold}",
            )
        )
    return CartOut(
        restaurant_id=c.restaurant.id if c.restaurant else None,
        restaurant_name=c.restaurant.name if c.restaurant else None,
        restaurant_is_open=c.restaurant.is_open if c.restaurant else None,
        items=cart_lines(c), item_count=sum(ci.quantity for ci, _ in c.lines),
        subtotal=subtotal, delivery_fee=fee, total=total, eta_minutes=cart_eta(p, c),
        warnings=warnings,
    )  # fmt: skip


async def view_cart(session: AsyncSession, user_id: uuid.UUID) -> CartOut:
    user = await get_user(session, user_id)
    p = to_profile(user)
    out = render_cart(p, await load_cart(session, user_id))
    out.junk = await junk.usage(session, p)
    return out


async def add_to_cart(
    session: AsyncSession,
    user_id: uuid.UUID,
    dish_id: str,
    quantity: int = 1,
    mode: Literal["add", "set"] = "add",
    replace_cart: bool = False,
) -> CartOut:
    s = get_settings()
    user = await get_user(session, user_id, lock=True)  # serialises this user's bucket edits
    p = to_profile(user)

    if mode not in ("add", "set"):
        raise ValidationFailed("mode must be 'add' or 'set'")
    if quantity < 0 or (mode == "add" and quantity < 1):
        raise ValidationFailed("quantity must be >= 1 (use mode='set' with 0 to remove)")
    if quantity > s.max_qty_per_line:
        raise ValidationFailed(
            f"At most {s.max_qty_per_line} of one dish per order", code="QUANTITY_TOO_HIGH",
            details={"max": s.max_qty_per_line},
        )  # fmt: skip

    dish = await session.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise NotFound(f"Dish {dish_id} not found", code="DISH_NOT_FOUND")
    cart = await load_cart(session, user_id)
    existing = next((ci for ci, d in cart.lines if d.id == dish.id), None)

    # Removal is always allowed, even for dishes that would now be unsafe.
    if mode == "set" and quantity == 0:
        if existing is not None:
            await session.delete(existing)
            await session.flush()
        return await view_cart(session, user_id)

    restaurant = await session.get(Restaurant, dish.restaurant_id)
    assert restaurant is not None
    if not restaurant.is_open:
        raise GuardrailViolation(
            f"{restaurant.name} is closed and cannot take orders", code="RESTAURANT_CLOSED",
            details={"restaurant_id": restaurant.id},
        )  # fmt: skip
    if reason := out_of_area(p, restaurant):
        raise GuardrailViolation(reason, code="OUT_OF_DELIVERY_AREA")

    violations = guardrails.dish_violations(p.diet, p.allergens, dish)
    if violations:
        v = violations[0]
        raise GuardrailViolation(
            v.message, code=v.code,
            details={"dish_id": dish.id, "reasons": [x.message for x in violations]},
        )  # fmt: skip

    if cart.restaurant is not None and cart.restaurant.id != restaurant.id:
        if not replace_cart:
            raise Conflict(
                f"Your bucket has items from {cart.restaurant.name}. A bucket can hold one restaurant; "
                "pass replace_cart=true (after asking the user) to start a new bucket.",
                code="CART_RESTAURANT_CONFLICT",
                details={"cart_restaurant_id": cart.restaurant.id, "dish_restaurant_id": restaurant.id},
            )  # fmt: skip
        await session.execute(delete(CartItem).where(CartItem.user_id == user_id))
        existing = None
        cart = LoadedCart(None, [])

    new_qty = quantity if mode == "set" else (existing.quantity if existing else 0) + quantity
    if new_qty > s.max_qty_per_line:
        raise ValidationFailed(
            f"At most {s.max_qty_per_line} of one dish per order", code="QUANTITY_TOO_HIGH",
            details={"max": s.max_qty_per_line, "current": existing.quantity if existing else 0},
        )  # fmt: skip
    others = sum(ci.quantity for ci, d in cart.lines if d.id != dish.id)
    if others + new_qty > s.max_cart_items:
        raise ValidationFailed(
            f"A bucket holds at most {s.max_cart_items} items", code="CART_TOO_LARGE",
            details={"max": s.max_cart_items},
        )  # fmt: skip

    if existing is None:
        session.add(CartItem(user_id=user_id, dish_id=dish.id, quantity=new_qty))
    else:
        existing.quantity = new_qty
        existing.updated_at = func.now()
    await session.flush()
    return await view_cart(session, user_id)


async def clear_cart(session: AsyncSession, user_id: uuid.UUID) -> CartOut:
    await get_user(session, user_id, lock=True)
    await session.execute(delete(CartItem).where(CartItem.user_id == user_id))
    return await view_cart(session, user_id)
