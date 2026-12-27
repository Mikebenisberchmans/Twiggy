"""The shared bucket of a group and its checkout.

Anyone in the group adds; members remove only their own, the admin anyone's. Each dish is checked
against the diet and allergens of whoever added it. Only the admin can check out, with the same
single-use, expiring confirmation as a personal order; it also pins who is in the group and who
splits the bill.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy import guardrails
from twiggy.config import get_settings
from twiggy.errors import (
    Conflict,
    Forbidden,
    GuardrailViolation,
    NotFound,
    ValidationFailed,
)
from twiggy.geo import CITY_CENTROIDS, haversine_km, travel_minutes
from twiggy.models import (
    Confirmation,
    Dish,
    Group,
    GroupCartItem,
    GroupMember,
    JunkItem,
    Order,
    OrderEvent,
    OrderShare,
    Restaurant,
    User,
)
from twiggy.schemas import (
    CartLine,
    GroupCartOut,
    GroupLine,
    GroupPreviewOut,
    MenuOut,
    OrderOut,
    SearchResult,
    ShareOut,
    Warning_,
)
from twiggy.services import catalog, groups, junk, orders
from twiggy.services.cart import out_of_area
from twiggy.services.users import Profile, get_user, to_profile


@dataclass(slots=True)
class Line:
    item: GroupCartItem
    dish: Dish
    owner: User


@dataclass(slots=True)
class GroupCart:
    group: Group
    restaurant: Restaurant | None
    lines: list[Line]
    members: list[tuple[GroupMember, User]]  # admin first: the order leftover rupees go out in

    @property
    def subtotal(self) -> int:
        return sum(x.dish.price * x.item.quantity for x in self.lines)

    @property
    def fee(self) -> int:
        return get_settings().delivery_fee if self.lines else 0

    @property
    def total(self) -> int:
        return self.subtotal + self.fee

    def owner_ids(self) -> set[uuid.UUID]:
        return {x.owner.id for x in self.lines}


def split(total: int, ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """Equal whole rupees; the leftover goes one each to the first in ``ids``."""
    if not ids:
        return {}
    base, extra = divmod(total, len(ids))
    return {uid: base + (i < extra) for i, uid in enumerate(ids)}


def group_profile(p: Profile, group: Group) -> Profile:
    """The user's diet and allergies, at the group's address."""
    if not group.city or not group.address:
        raise ValidationFailed(
            "The group admin has to set the delivery address first", code="GROUP_ADDRESS_MISSING"
        )
    lat, lng = CITY_CENTROIDS[group.city]
    if group.lat is not None and group.lng is not None:
        lat, lng = group.lat, group.lng
    return replace(p, city=group.city, address=group.address, lat=lat, lng=lng)


async def load(session: AsyncSession, group: Group) -> GroupCart:
    rows = (
        await session.execute(
            select(GroupCartItem, Dish, User)
            .join(Dish, Dish.id == GroupCartItem.dish_id)
            .join(User, User.id == GroupCartItem.user_id)
            .where(GroupCartItem.group_id == group.id)
            .order_by(GroupCartItem.updated_at, Dish.id, User.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    lines = [Line(i, d, u) for i, d, u in rows]
    restaurant = await session.get(Restaurant, lines[0].dish.restaurant_id) if lines else None
    return GroupCart(group, restaurant, lines, await groups.members(session, group))


def _cart_line(dish: Dish, quantity: int) -> dict[str, Any]:
    return {
        "dish_id": dish.id, "name": dish.name, "quantity": quantity, "unit_price": dish.price,
        "line_total": dish.price * quantity, "veg_type": dish.veg_type,
        "spice_level": dish.spice_level, "allergens": list(dish.allergens),
        "prep_minutes": dish.prep_minutes,
    }  # fmt: skip


def _by_dish(lines: Iterable[Line]) -> list[CartLine]:
    """One line per dish, however many people added it."""
    dishes: dict[str, Dish] = {}
    qty: dict[str, int] = {}
    for x in lines:
        dishes[x.dish.id] = x.dish
        qty[x.dish.id] = qty.get(x.dish.id, 0) + x.item.quantity
    return [CartLine(**_cart_line(d, qty[i])) for i, d in dishes.items()]


def _eta(p: Profile, c: GroupCart) -> int:
    assert c.restaurant is not None
    dist = haversine_km(p.lat, p.lng, c.restaurant.lat, c.restaurant.lng)
    return max(x.dish.prep_minutes for x in c.lines) + travel_minutes(dist)


def _hash(c: GroupCart, p: Profile, split_ids: Iterable[uuid.UUID]) -> str:
    """Anything that would change what is ordered or who pays."""
    payload = {
        "g": str(c.group.id),
        "r": c.restaurant.id if c.restaurant else None,
        "l": sorted((str(x.owner.id), x.dish.id, x.item.quantity, x.dish.price) for x in c.lines),
        "m": sorted(str(u.id) for _, u in c.members),
        "s": sorted(str(i) for i in split_ids),
        "a": [round(p.lat, 5), round(p.lng, 5), p.address],
        "b": c.group.budget,
        "fee": get_settings().delivery_fee,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _shares(c: GroupCart, split_ids: set[uuid.UUID], viewer: uuid.UUID) -> list[ShareOut]:
    """Everyone who pays or eats. Someone with food but outside the split pays 0."""
    order = [u for _, u in c.members]
    amounts = split(c.total, [u.id for u in order if u.id in split_ids])
    eaters = c.owner_ids()
    return [
        ShareOut(
            member_id=str(u.id), name=groups.display_name(u), amount=amounts.get(u.id, 0),
            in_split=u.id in split_ids, is_you=u.id == viewer,
        )
        for u in order
        if u.id in split_ids or u.id in eaters
    ]  # fmt: skip


# ------------------------------------------------------------------------------ browsing
async def _browsing_profile(session: AsyncSession, user_id: uuid.UUID, group_id: str) -> Profile:
    group, _ = await groups.require_member(session, user_id, group_id)
    return group_profile(to_profile(await get_user(session, user_id)), group)


async def search(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, f: catalog.SearchFilters
) -> SearchResult:
    """Restaurants that deliver to the group, filtered to the caller's diet and allergies."""
    p = await _browsing_profile(session, user_id, group_id)
    return await catalog.search_restaurants(session, p, f)


async def menu(
    session: AsyncSession, user_id: uuid.UUID, group_id: str, restaurant_id: str
) -> MenuOut:
    p = await _browsing_profile(session, user_id, group_id)
    return await catalog.get_menu(session, p, restaurant_id)


# ------------------------------------------------------------------------------ bucket
async def view_cart(session: AsyncSession, user_id: uuid.UUID, group_id: str) -> GroupCartOut:
    group, _ = await groups.require_member(session, user_id, group_id)
    p = to_profile(await get_user(session, user_id))
    c = await load(session, group)
    is_admin = group.admin_id == user_id
    at = group_profile(p, group) if c.lines else None

    lines: list[GroupLine] = []
    warnings: list[Warning_] = []
    for x in c.lines:
        found = guardrails.dish_violations("nonveg", p.allergens, x.dish)  # allergens only
        mine = x.owner.id == user_id
        lines.append(
            GroupLine(
                **_cart_line(x.dish, x.item.quantity), member_id=str(x.owner.id),
                member_name=groups.display_name(x.owner), yours=mine,
                can_remove=mine or is_admin,
                your_allergens=[v.allergen for v in found if v.allergen],
            )
        )  # fmt: skip
        # Only the owner is told: another member's diet and allergies are private.
        if mine and guardrails.dish_violations(p.diet, p.allergens, x.dish):
            warnings.append(
                Warning_(
                    code="ITEM_UNSUITABLE",
                    message=f"{x.dish.name} no longer fits your diet or allergies. "
                    "Remove it, or the group cannot check out.",
                )
            )
    if c.restaurant is not None and at is not None:
        if not c.restaurant.is_open:
            warnings.append(
                Warning_(code="RESTAURANT_CLOSED", message=f"{c.restaurant.name} is closed")
            )
        if reason := out_of_area(at, c.restaurant):
            warnings.append(Warning_(code="OUT_OF_DELIVERY_AREA", message=reason))
    my_junk = sum(x.item.quantity for x in c.lines if x.owner.id == user_id and x.item.is_junk)
    if my_junk:
        warnings.extend(junk.limit_warnings(await junk.usage(session, p, my_junk)))
    over = is_admin and group.budget is not None and c.total > group.budget
    if over:
        warnings.append(
            Warning_(
                code="GROUP_OVER_BUDGET",
                message=f"Total ₹{c.total} is over the group budget of ₹{group.budget}",
            )
        )

    eaters = [u.id for _, u in c.members if u.id in c.owner_ids()]
    pending: list[ShareOut] = []
    conf = await _open_confirmation(session, group.id)
    if conf is not None and at is not None:
        split_ids = {uuid.UUID(i) for i in conf.snapshot["split_ids"]}
        if _hash(c, at, split_ids) == conf.cart_hash:
            pending = _shares(c, split_ids, user_id)
    return GroupCartOut(
        group_id=str(group.id), group_name=group.name, is_admin=is_admin,
        restaurant_id=c.restaurant.id if c.restaurant else None,
        restaurant_name=c.restaurant.name if c.restaurant else None,
        items=lines, item_count=sum(x.item.quantity for x in c.lines),
        subtotal=c.subtotal, delivery_fee=c.fee, total=c.total,
        eta_minutes=_eta(at, c) if at is not None else None,
        budget=group.budget, over_budget=over, delivery_address=group.address or None,
        your_estimated_share=split(c.total, eaters).get(user_id, 0), warnings=warnings,
        pending_shares=pending,
        members=[groups.member_out(u, group, user_id) for _, u in c.members],
    )  # fmt: skip


async def _open_confirmation(session: AsyncSession, group_id: uuid.UUID) -> Confirmation | None:
    return (
        await session.execute(
            select(Confirmation)
            .where(
                Confirmation.group_id == group_id,
                Confirmation.consumed_at.is_(None),
                Confirmation.superseded_at.is_(None),
                Confirmation.expires_at > orders.now(),
            )
            .order_by(Confirmation.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def add_item(
    session: AsyncSession,
    user_id: uuid.UUID,
    group_id: str,
    dish_id: str,
    quantity: int = 1,
    mode: Literal["add", "set"] = "add",
    *,
    member_id: str | None = None,
    junk_food: bool = False,
) -> GroupCartOut:
    """``member_id`` is for the admin removing someone else's dish; nobody adds for another."""
    s = get_settings()
    group, _ = await groups.require_member(session, user_id, group_id, lock=True)
    user = await get_user(session, user_id)
    owner = groups.parse_id(member_id, "Member") if member_id else user_id
    if mode not in ("add", "set"):
        raise ValidationFailed("mode must be 'add' or 'set'")
    if quantity < 0 or (mode == "add" and quantity < 1):
        raise ValidationFailed("quantity must be >= 1 (use mode='set' with 0 to remove)")
    if owner != user_id:
        if group.admin_id != user_id:
            raise Forbidden("You can only change your own items", code="NOT_GROUP_ADMIN")
        if not (mode == "set" and quantity == 0):
            raise Forbidden("You can only remove another member's items, not change them")

    dish = await session.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise NotFound(f"Dish {dish_id} not found", code="DISH_NOT_FOUND")
    c = await load(session, group)
    existing = next((x for x in c.lines if x.owner.id == owner and x.dish.id == dish.id), None)
    who = groups.display_name(user)

    if mode == "set" and quantity == 0:  # always allowed
        if existing is not None:
            whose = "" if owner == user_id else f"{groups.display_name(existing.owner)}'s "
            await session.delete(existing.item)
            await session.flush()
            await groups.post(session, group.id, user_id, f"{who} removed {whose}{dish.name}")
        return await view_cart(session, user_id, group_id)

    if quantity > s.max_qty_per_line:
        raise ValidationFailed(
            f"At most {s.max_qty_per_line} of one dish per person", code="QUANTITY_TOO_HIGH"
        )
    p = group_profile(to_profile(user), group)
    restaurant = await session.get(Restaurant, dish.restaurant_id)
    assert restaurant is not None
    if not restaurant.is_open:
        raise GuardrailViolation(
            f"{restaurant.name} is closed and cannot take orders", code="RESTAURANT_CLOSED"
        )
    if reason := out_of_area(p, restaurant):
        raise GuardrailViolation(reason, code="OUT_OF_DELIVERY_AREA")
    if violations := guardrails.dish_violations(p.diet, p.allergens, dish):
        raise GuardrailViolation(violations[0].message, code=violations[0].code)
    if c.restaurant is not None and c.restaurant.id != restaurant.id:
        raise Conflict(
            f"The group bucket has items from {c.restaurant.name}. A bucket holds one restaurant; "
            "the admin can clear it to switch.",
            code="GROUP_CART_RESTAURANT_CONFLICT",
        )
    before = existing.item.quantity if existing else 0
    new_qty = quantity if mode == "set" else before + quantity
    if new_qty > s.max_qty_per_line:
        raise ValidationFailed(
            f"At most {s.max_qty_per_line} of one dish per person", code="QUANTITY_TOO_HIGH",
            details={"max": s.max_qty_per_line, "current": before},
        )  # fmt: skip
    if sum(x.item.quantity for x in c.lines) - before + new_qty > s.max_cart_items:
        raise ValidationFailed(
            f"A bucket holds at most {s.max_cart_items} items", code="CART_TOO_LARGE"
        )
    if existing is None:
        session.add(
            GroupCartItem(
                group_id=group.id, user_id=user_id, dish_id=dish.id, quantity=new_qty,
                is_junk=junk_food,
            )
        )  # fmt: skip
    else:
        existing.item.quantity = new_qty
        existing.item.is_junk = existing.item.is_junk or junk_food
        existing.item.updated_at = func.now()
    await session.flush()
    if new_qty != before:
        verb = f"added {new_qty - before}×" if new_qty > before else f"reduced to {new_qty}×"
        await groups.post(session, group.id, user_id, f"{who} {verb} {dish.name}")
    return await view_cart(session, user_id, group_id)


async def clear_cart(session: AsyncSession, user_id: uuid.UUID, group_id: str) -> GroupCartOut:
    group = await groups.require_admin(session, user_id, group_id)
    await session.execute(delete(GroupCartItem).where(GroupCartItem.group_id == group.id))
    who = groups.display_name(await get_user(session, user_id))
    await groups.post(session, group.id, user_id, f"{who} cleared the bucket")
    return await view_cart(session, user_id, group_id)


# ------------------------------------------------------------------------------ checkout
def _check_orderable(c: GroupCart, p: Profile) -> None:
    """Live rules that must hold at preview and again at placement."""
    if not c.lines or c.restaurant is None:
        raise ValidationFailed("The group bucket is empty", code="CART_EMPTY")
    if not c.restaurant.is_open:
        raise GuardrailViolation(f"{c.restaurant.name} is closed", code="RESTAURANT_CLOSED")
    if reason := out_of_area(p, c.restaurant):
        raise GuardrailViolation(reason, code="OUT_OF_DELIVERY_AREA")
    for x in c.lines:
        if guardrails.dish_violations(x.owner.diet, x.owner.allergens or (), x.dish):
            # Says whose and which dish, not why: that is their private profile.
            raise GuardrailViolation(
                f"{groups.display_name(x.owner)}'s {x.dish.name} no longer fits their diet or "
                "allergies. Remove it to check out.",
                code="ITEM_UNSUITABLE",
            )


async def preview_order(
    session: AsyncSession,
    user_id: uuid.UUID,
    group_id: str,
    split_member_ids: list[str],
    junk_dish_ids: list[str] | None = None,
) -> GroupPreviewOut:
    s = get_settings()
    group = await groups.require_admin(session, user_id, group_id)
    c = await load(session, group)
    if not c.lines:
        raise ValidationFailed("The group bucket is empty", code="CART_EMPTY")
    p = group_profile(to_profile(await get_user(session, user_id)), group)
    _check_orderable(c, p)
    assert c.restaurant is not None

    split_ids = {groups.parse_id(i, "Member") for i in split_member_ids}
    if not split_ids:
        raise ValidationFailed("Pick at least one person to split the bill", code="SPLIT_EMPTY")
    if split_ids - {u.id for _, u in c.members}:
        raise ValidationFailed("Only group members can split the bill", code="NOT_A_MEMBER")

    junk_ids = {d.strip().upper() for d in junk_dish_ids or []}
    if unknown := sorted(junk_ids - {x.dish.id for x in c.lines}):
        raise ValidationFailed(
            f"junk_dish_ids not in the bucket: {', '.join(unknown)}", code="JUNK_DISH_NOT_IN_CART"
        )
    for x in c.lines:
        if x.dish.id in junk_ids:
            x.item.is_junk = True

    total = c.total
    warnings: list[Warning_] = []
    reasons: list[str] = []
    # The admin's own junk limits, shown like on a personal preview. Other members' stay private,
    # and nobody needs to acknowledge them.
    if my_junk := sum(x.item.quantity for x in c.lines if x.owner.id == user_id and x.item.is_junk):
        own_junk = junk.limit_warnings(await junk.usage(session, p, my_junk))
    else:
        own_junk = []
    if total > s.high_value_threshold:
        reasons.append("HIGH_VALUE")
        warnings.append(
            Warning_(
                code="HIGH_VALUE", message=f"Total ₹{total} is above ₹{s.high_value_threshold}."
            )
        )
    if group.budget is not None and total > group.budget:
        reasons.append("GROUP_OVER_BUDGET")
        warnings.append(
            Warning_(
                code="GROUP_OVER_BUDGET",
                message=f"Total ₹{total} is over the group budget of ₹{group.budget}.",
            )
        )

    shown = warnings + own_junk
    ts = orders.now()
    await session.execute(
        update(Confirmation)
        .where(
            Confirmation.group_id == group.id,
            Confirmation.consumed_at.is_(None),
            Confirmation.superseded_at.is_(None),
        )
        .values(superseded_at=ts)
    )
    shares = _shares(c, split_ids, user_id)
    items = _by_dish(c.lines)
    eta = _eta(p, c)
    cid = orders.new_id("cnf_", 20)
    expires = ts + timedelta(seconds=s.confirmation_ttl_seconds)
    per_member = {
        x.member_id: {
            "amount": x.amount,
            "items": [
                _cart_line(line.dish, line.item.quantity)
                for line in c.lines if str(line.owner.id) == x.member_id
            ],
            "junk": [
                _cart_line(line.dish, line.item.quantity)
                for line in c.lines if str(line.owner.id) == x.member_id and line.item.is_junk
            ],
        }
        for x in shares
    }  # fmt: skip
    snapshot: dict[str, Any] = {
        "items": [x.model_dump() for x in items], "subtotal": c.subtotal, "delivery_fee": c.fee,
        "total": total, "eta_minutes": eta, "restaurant_name": c.restaurant.name,
        "prep_minutes": max(x.dish.prep_minutes for x in c.lines),
        "travel_minutes": travel_minutes(
            haversine_km(p.lat, p.lng, c.restaurant.lat, c.restaurant.lng)
        ),
        "address": p.address, "lat": p.lat, "lng": p.lng,
        "warnings": [w.message for w in shown]
        + [f"{x.name} pays Rs {x.amount}" for x in shares],
        "split_ids": [str(i) for i in split_ids], "members": per_member,
    }  # fmt: skip
    session.add(
        Confirmation(
            id=cid, user_id=user_id, group_id=group.id, restaurant_id=c.restaurant.id,
            cart_hash=_hash(c, p, split_ids), snapshot=snapshot, total=total,
            requires_ack=bool(reasons), ack_reasons=reasons, created_at=ts, expires_at=expires,
        )
    )  # fmt: skip
    await session.flush()
    await groups.bump(session, group.id)  # members see their contribution before the order
    return GroupPreviewOut(
        confirmation_id=cid, expires_at=expires, expires_in_seconds=s.confirmation_ttl_seconds,
        group_id=str(group.id), group_name=group.name, restaurant_name=c.restaurant.name,
        items=items, subtotal=c.subtotal, delivery_fee=c.fee, total=total, eta_minutes=eta,
        delivery_address=p.address, shares=shares, requires_acknowledgement=bool(reasons),
        acknowledgement_reasons=reasons, warnings=shown,
    )  # fmt: skip


async def check_confirmation(
    session: AsyncSession, user_id: uuid.UUID, confirmation_id: str
) -> Confirmation:
    """Everything that must hold before a group order can be placed, apart from approval."""
    gid = await session.scalar(
        select(Confirmation.group_id).where(
            Confirmation.id == (confirmation_id or "").strip(), Confirmation.user_id == user_id
        )
    )
    if gid is None:
        raise GuardrailViolation(
            "Unknown confirmation id. Preview the group order first.", code="CONFIRMATION_INVALID"
        )
    group = await groups.require_admin(session, user_id, gid)  # still the admin?
    conf = await orders.load_confirmation(session, user_id, confirmation_id, group_id=gid)
    c = await load(session, group)
    if not c.lines:
        raise GuardrailViolation("The group bucket is empty", code="CONFIRMATION_STALE")
    p = group_profile(to_profile(await get_user(session, user_id)), group)
    split_ids = [uuid.UUID(i) for i in conf.snapshot["split_ids"]]
    if _hash(c, p, split_ids) != conf.cart_hash:
        raise GuardrailViolation(
            "The group bucket or its members changed after the preview. Preview again.",
            code="CONFIRMATION_STALE",
        )
    _check_orderable(c, p)
    return conf


async def place_order(
    session: AsyncSession,
    user_id: uuid.UUID,
    confirmation_id: str,
    acknowledge_warnings: bool = False,
) -> OrderOut:
    s = get_settings()
    conf = await check_confirmation(session, user_id, confirmation_id)
    if conf.requires_ack and not acknowledge_warnings:
        raise GuardrailViolation(
            "This order has warnings (" + ", ".join(conf.ack_reasons) + "). If the user's "
            "approval already covered them, retry with acknowledge_warnings=true.",
            code="ACKNOWLEDGEMENT_REQUIRED", details={"reasons": list(conf.ack_reasons)},
        )  # fmt: skip
    assert conf.group_id is not None
    group = await session.get(Group, conf.group_id)
    assert group is not None
    snap = conf.snapshot
    ts = orders.now()
    order_id = orders.new_id("ORD-", 8)
    per_member: dict[str, Any] = snap["members"]
    order = Order(
        id=order_id, user_id=user_id, group_id=group.id, group_name=group.name,
        restaurant_id=conf.restaurant_id, confirmation_id=conf.id, status="PLACED",
        items=snap["items"], subtotal=snap["subtotal"], delivery_fee=snap["delivery_fee"],
        total=snap["total"], eta_minutes=snap["eta_minutes"], prep_minutes=snap["prep_minutes"],
        travel_minutes=snap["travel_minutes"], delivery_address=snap["address"],
        delivery_lat=snap["lat"], delivery_lng=snap["lng"], placed_at=ts, updated_at=ts,
        junk_count=sum(x["quantity"] for m in per_member.values() for x in m["junk"]),
        next_transition_at=ts + timedelta(seconds=s.sim_accept_seconds / s.sim_speedup),
    )  # fmt: skip
    session.add(order)
    conf.consumed_at = ts
    conf.order_id = order_id
    await session.flush()
    session.add(OrderEvent(order_id=order_id, status="PLACED", at=ts))
    for member_id, m in per_member.items():
        uid = uuid.UUID(member_id)
        session.add(
            OrderShare(
                order_id=order_id, user_id=uid, amount=m["amount"], items=m["items"],
                junk_count=sum(x["quantity"] for x in m["junk"]),
            )
        )  # fmt: skip
        for x in m["junk"]:
            session.add(
                JunkItem(
                    order_id=order_id, dish_id=x["dish_id"], user_id=uid,
                    restaurant_id=conf.restaurant_id, dish_name=x["name"],
                    quantity=x["quantity"], unit_price=x["unit_price"], ordered_at=ts,
                )
            )  # fmt: skip
    await session.execute(delete(GroupCartItem).where(GroupCartItem.group_id == group.id))
    await session.flush()
    await groups.post(
        session, group.id, user_id,
        f"Order {order_id} placed from {snap['restaurant_name']}: ₹{order.total}",
    )  # fmt: skip
    return await orders.render_order(session, order, user_id)
