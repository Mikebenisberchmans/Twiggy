"""Order flow: preview -> single-use confirmation -> place -> simulated lifecycle.

Why the confirmation lives in code (and the database)
-----------------------------------------------------
An LLM can be talked into anything, including "the user pre-approved this". So "did the user
agree to *this exact bucket*?" is not a prompt question. ``preview_order`` stores a server-side
snapshot bound to (user, bucket hash, address) with a TTL; ``place_order`` consumes it under a row
lock. A forged, expired, reused, foreign or stale (bucket changed) id can never create an order.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy.config import get_settings
from twiggy.errors import Conflict, Forbidden, GuardrailViolation, NotFound, ValidationFailed
from twiggy.geo import haversine_km, travel_minutes
from twiggy.models import (
    CartItem,
    Confirmation,
    Group,
    GroupMember,
    JunkItem,
    Order,
    OrderEvent,
    OrderShare,
    Restaurant,
)
from twiggy.schemas import CartLine, OrderEventOut, OrderOut, PreviewOut, Warning_
from twiggy.services import cart as cart_svc
from twiggy.services import groups, junk
from twiggy.services.users import Profile, get_user, to_profile

ACTIVE_FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE = {"PLACED", "ACCEPTED"}
_ID_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def now() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str, n: int) -> str:
    return prefix + "".join(secrets.choice(_ID_ALPHABET) for _ in range(n))


def _cart_hash(restaurant_id: str, lines: list[CartLine], p: Profile) -> str:
    payload = {
        "r": restaurant_id,
        "l": sorted((x.dish_id, x.quantity, x.unit_price) for x in lines),
        "a": [round(p.lat, 5), round(p.lng, 5), p.address],
        "fee": get_settings().delivery_fee,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


# ------------------------------------------------------------------------------- preview
async def preview_order(
    session: AsyncSession,
    user_id: uuid.UUID,
    max_total: int | None = None,
    junk_dish_ids: list[str] | None = None,
) -> PreviewOut:
    s = get_settings()
    user = await get_user(session, user_id, lock=True)
    p = to_profile(user)
    cart = await cart_svc.load_cart(session, user_id)
    if not cart.lines or cart.restaurant is None:
        raise ValidationFailed("Your bucket is empty", code="CART_EMPTY")

    r = cart.restaurant
    if not r.is_open:
        raise GuardrailViolation(f"{r.name} is closed", code="RESTAURANT_CLOSED")
    if reason := cart_svc.out_of_area(p, r):
        raise GuardrailViolation(reason, code="OUT_OF_DELIVERY_AREA")
    violations = cart_svc.cart_violations(p, cart)
    if violations:
        raise GuardrailViolation(
            violations[0].message, code=violations[0].code,
            details={"reasons": [v.message for v in violations]},
        )  # fmt: skip

    lines = cart_svc.cart_lines(cart)
    subtotal, fee, total = cart_svc.cart_totals(cart)
    if max_total is not None and total > max_total:
        raise GuardrailViolation(
            f"Bucket total ₹{total} exceeds the stated limit of ₹{max_total}",
            code="BUDGET_EXCEEDED", details={"total": total, "max_total": max_total},
        )  # fmt: skip
    eta = cart_svc.cart_eta(p, cart)
    assert eta is not None

    junk_ids = {d.strip().upper() for d in junk_dish_ids or []}
    if unknown := sorted(junk_ids - {x.dish_id for x in lines}):
        raise ValidationFailed(
            f"junk_dish_ids not in the bucket: {', '.join(unknown)}", code="JUNK_DISH_NOT_IN_CART"
        )
    junk_lines = [x for x in lines if x.dish_id in junk_ids]
    junk_usage = await junk.usage(session, p, sum(x.quantity for x in junk_lines))

    warnings: list[Warning_] = []
    reasons: list[str] = []
    if total > s.high_value_threshold:
        reasons.append("HIGH_VALUE")
        warnings.append(
            Warning_(
                code="HIGH_VALUE", message=f"Total ₹{total} is above ₹{s.high_value_threshold}."
            )
        )
    if total > p.budget:
        reasons.append("OVER_BUDGET")
        warnings.append(
            Warning_(
                code="OVER_BUDGET", message=f"Total ₹{total} is over your budget of ₹{p.budget}."
            )
        )

    for w in junk.limit_warnings(junk_usage):
        reasons.append(w.code)
        warnings.append(w)

    ts = now()
    # Only one live confirmation per user: a new preview supersedes older ones.
    await session.execute(
        update(Confirmation)
        .where(
            Confirmation.user_id == user_id,
            Confirmation.group_id.is_(None),  # an open group preview is a separate thing
            Confirmation.consumed_at.is_(None),
            Confirmation.superseded_at.is_(None),
        )
        .values(superseded_at=ts)
    )
    cid = new_id("cnf_", 20)
    expires = ts + timedelta(seconds=s.confirmation_ttl_seconds)
    snapshot: dict[str, Any] = {
        "items": [x.model_dump() for x in lines], "subtotal": subtotal, "delivery_fee": fee,
        "total": total, "eta_minutes": eta, "restaurant_name": r.name,
        "prep_minutes": max(x.prep_minutes for x in lines),
        "travel_minutes": travel_minutes(haversine_km(p.lat, p.lng, r.lat, r.lng)),
        "address": p.address, "lat": p.lat, "lng": p.lng,
        "junk": [x.model_dump() for x in junk_lines],
        "warnings": [w.message for w in warnings],
    }  # fmt: skip
    session.add(
        Confirmation(
            id=cid, user_id=user_id, restaurant_id=r.id, cart_hash=_cart_hash(r.id, lines, p),
            snapshot=snapshot, total=total, requires_ack=bool(reasons), ack_reasons=reasons,
            created_at=ts, expires_at=expires,
        )
    )  # fmt: skip
    await session.flush()
    return PreviewOut(
        confirmation_id=cid, expires_at=expires, expires_in_seconds=s.confirmation_ttl_seconds,
        restaurant_id=r.id, restaurant_name=r.name, items=lines, subtotal=subtotal,
        delivery_fee=fee, total=total, eta_minutes=eta, delivery_address=p.address,
        requires_acknowledgement=bool(reasons), acknowledgement_reasons=reasons, warnings=warnings,
        junk=junk_usage,
    )  # fmt: skip


# --------------------------------------------------------------------------------- place
async def load_confirmation(
    session: AsyncSession, user_id: uuid.UUID, confirmation_id: str, *, group_id: uuid.UUID | None
) -> Confirmation:
    """The caller's unused, current, unexpired confirmation, locked. A personal one can never
    place a group order, or the other way round."""
    # Scoped to the caller: someone else's id is indistinguishable from a made-up one.
    conf = (
        await session.execute(
            select(Confirmation)
            .where(
                Confirmation.id == (confirmation_id or "").strip(),
                Confirmation.user_id == user_id,
                Confirmation.group_id.is_(None)
                if group_id is None
                else Confirmation.group_id == group_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if conf is None:
        raise GuardrailViolation(
            "Unknown confirmation id. Call preview_order and show the user the preview first.",
            code="CONFIRMATION_INVALID",
        )
    if conf.consumed_at is not None:
        raise GuardrailViolation(
            "This confirmation was already used.", code="CONFIRMATION_ALREADY_USED",
            details={"order_id": conf.order_id},
        )  # fmt: skip
    if conf.superseded_at is not None:
        raise GuardrailViolation(
            "A newer preview replaced this confirmation. Use the latest one.",
            code="CONFIRMATION_SUPERSEDED",
        )
    if conf.expires_at <= now():
        raise GuardrailViolation(
            "The confirmation expired. Call preview_order again and re-confirm with the user.",
            code="CONFIRMATION_EXPIRED",
        )
    return conf


async def check_confirmation(
    session: AsyncSession, user_id: uuid.UUID, confirmation_id: str
) -> Confirmation:
    """Everything that must hold before an order can be placed, apart from the user's approval."""
    user = await get_user(session, user_id, lock=True)
    p = to_profile(user)
    conf = await load_confirmation(session, user_id, confirmation_id, group_id=None)
    cart = await cart_svc.load_cart(session, user_id)
    if not cart.lines or cart.restaurant is None:
        raise GuardrailViolation("Bucket is empty", code="CONFIRMATION_STALE")
    if _cart_hash(cart.restaurant.id, cart_svc.cart_lines(cart), p) != conf.cart_hash:
        raise GuardrailViolation(
            "The bucket changed after the preview. Call preview_order again and re-confirm.",
            code="CONFIRMATION_STALE",
        )
    # Re-run live checks: the world may have changed since the preview.
    if not cart.restaurant.is_open:
        raise GuardrailViolation(f"{cart.restaurant.name} is closed", code="RESTAURANT_CLOSED")
    if reason := cart_svc.out_of_area(p, cart.restaurant):
        raise GuardrailViolation(reason, code="OUT_OF_DELIVERY_AREA")
    violations = cart_svc.cart_violations(p, cart)
    if violations:
        raise GuardrailViolation(violations[0].message, code=violations[0].code)
    return conf


async def place_order(
    session: AsyncSession,
    user_id: uuid.UUID,
    confirmation_id: str,
    acknowledge_warnings: bool = False,
) -> OrderOut:
    s = get_settings()
    conf = await check_confirmation(session, user_id, confirmation_id)
    ts = now()
    if conf.requires_ack and not acknowledge_warnings:
        raise GuardrailViolation(
            "This order has warnings (" + ", ".join(conf.ack_reasons) + "). If the user's "
            "approval already covered them, retry with acknowledge_warnings=true.",
            code="ACKNOWLEDGEMENT_REQUIRED", details={"reasons": list(conf.ack_reasons)},
        )  # fmt: skip

    snap = conf.snapshot
    junk_lines = snap.get("junk", [])  # absent on previews made before this feature
    order_id = new_id("ORD-", 8)
    order = Order(
        id=order_id, user_id=user_id, restaurant_id=conf.restaurant_id, confirmation_id=conf.id,
        status="PLACED", items=snap["items"], subtotal=snap["subtotal"],
        delivery_fee=snap["delivery_fee"], total=snap["total"], eta_minutes=snap["eta_minutes"],
        prep_minutes=snap["prep_minutes"], travel_minutes=snap["travel_minutes"],
        delivery_address=snap["address"], delivery_lat=snap["lat"], delivery_lng=snap["lng"],
        placed_at=ts, updated_at=ts, junk_count=sum(x["quantity"] for x in junk_lines),
        next_transition_at=ts + timedelta(seconds=s.sim_accept_seconds / s.sim_speedup),
    )  # fmt: skip
    session.add(order)
    conf.consumed_at = ts
    conf.order_id = order_id
    await session.flush()
    session.add(OrderEvent(order_id=order_id, status="PLACED", at=ts))
    for x in junk_lines:
        session.add(
            JunkItem(
                order_id=order_id, dish_id=x["dish_id"], user_id=user_id,
                restaurant_id=conf.restaurant_id, dish_name=x["name"], quantity=x["quantity"],
                unit_price=x["unit_price"], ordered_at=ts,
            )
        )  # fmt: skip
    await session.execute(
        CartItem.__table__.delete().where(CartItem.user_id == user_id)  # type: ignore[attr-defined]
    )
    await session.flush()
    restaurant = await session.get(Restaurant, order.restaurant_id)
    assert restaurant is not None
    user = await get_user(session, user_id)
    await groups.announce_order(session, user, order_id, restaurant.name, order.items)
    return await render_order(session, order, user_id)


# ------------------------------------------------------------------------------ simulator
def _step_delay_seconds(order: Order, status: str) -> float:
    """Real seconds to wait *after entering* ``status`` before moving to the next one."""
    s = get_settings()
    sim = {
        "PLACED": s.sim_accept_seconds,
        "ACCEPTED": s.sim_prepare_seconds,
        "PREPARING": order.prep_minutes * 60.0,
        "OUT_FOR_DELIVERY": order.travel_minutes * 60.0,
    }[status]
    return sim / s.sim_speedup


async def advance_order(session: AsyncSession, order: Order, at: datetime | None = None) -> bool:
    """Apply every transition that is due as of ``at``. Caller must hold the row lock.

    Lazy catch-up records each event at its *scheduled* time, so a late worker (or a read after
    downtime) still yields a faithful timeline.
    """
    at = at or now()
    changed = False
    while (
        order.status in ACTIVE_FLOW[:-1]
        and order.next_transition_at is not None
        and order.next_transition_at <= at
    ):
        when = order.next_transition_at
        nxt = ACTIVE_FLOW[ACTIVE_FLOW.index(order.status) + 1]
        order.status = nxt
        order.updated_at = when
        session.add(OrderEvent(order_id=order.id, status=nxt, at=when))
        order.next_transition_at = (
            None
            if nxt == "DELIVERED"
            else when + timedelta(seconds=_step_delay_seconds(order, nxt))
        )
        changed = True
    if changed:
        await session.flush()
    return changed


async def advance_due_orders(session: AsyncSession, limit: int = 100) -> int:
    """Worker entry point: advance due orders. SKIP LOCKED makes multiple workers safe."""
    due = (
        await session.execute(
            select(Order)
            .where(Order.next_transition_at.is_not(None), Order.next_transition_at <= now())
            .order_by(Order.next_transition_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    ).scalars().all()  # fmt: skip
    n = 0
    for o in due:
        n += int(await advance_order(session, o))
    return n


# ----------------------------------------------------------------------------- read/cancel
def _visible_to(user_id: uuid.UUID) -> ColumnElement[bool]:
    """Your personal orders, group orders you are part of, orders of groups you were already in
    when they were placed, and any order you may cancel."""
    return or_(
        and_(Order.user_id == user_id, Order.group_id.is_(None)),
        exists().where(OrderShare.order_id == Order.id, OrderShare.user_id == user_id),
        exists().where(
            GroupMember.group_id == Order.group_id,
            GroupMember.user_id == user_id,
            GroupMember.joined_at <= Order.placed_at,
        ),
        exists().where(Group.id == Order.group_id, Group.admin_id == user_id),
        and_(
            Order.user_id == user_id,
            Order.group_id.is_not(None),
            ~exists().where(Group.id == Order.group_id),
        ),
    )


async def _visible_order(session: AsyncSession, user_id: uuid.UUID, order_id: str) -> Order:
    order = (
        await session.execute(
            select(Order)
            .where(Order.id == order_id.strip().upper(), _visible_to(user_id))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if order is None:
        raise NotFound(f"Order {order_id} not found", code="ORDER_NOT_FOUND")
    return order


async def _may_cancel(session: AsyncSession, order: Order, user_id: uuid.UUID) -> bool:
    """Group orders: the group's current admin. Once the group is gone, whoever placed it."""
    if order.group_id is None:
        return order.user_id == user_id
    group = await session.get(Group, order.group_id)
    return (group.admin_id if group else order.user_id) == user_id


async def render_order(session: AsyncSession, order: Order, viewer: uuid.UUID) -> OrderOut:
    restaurant = await session.get(Restaurant, order.restaurant_id)
    events = (
        await session.execute(
            select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.id)
        )
    ).scalars().all()  # fmt: skip
    est = None
    if order.status not in {"DELIVERED", "CANCELLED"}:
        remaining_sim = 0.0
        idx = ACTIVE_FLOW.index(order.status)
        if order.next_transition_at:
            ahead = (order.next_transition_at - now()).total_seconds()
            remaining_sim = max(ahead, 0)
            for st in ACTIVE_FLOW[idx + 1 : -1]:
                remaining_sim += _step_delay_seconds(order, st)
            est = now() + timedelta(seconds=remaining_sim)
    share = None
    if order.group_id is not None:
        share = await session.get(OrderShare, (order.id, viewer))
    return OrderOut(
        order_id=order.id, status=order.status,  # type: ignore[arg-type]
        restaurant_id=order.restaurant_id, restaurant_name=restaurant.name if restaurant else "",
        items=[CartLine(**i) for i in order.items], subtotal=order.subtotal,
        delivery_fee=order.delivery_fee, total=order.total, eta_minutes=order.eta_minutes,
        delivery_address=order.delivery_address, placed_at=order.placed_at,
        estimated_delivery_at=est,
        timeline=[OrderEventOut(status=e.status, at=e.at) for e in events],  # type: ignore[arg-type]
        cancellable=order.status in CANCELLABLE and await _may_cancel(session, order, viewer),
        junk_count=share.junk_count if share else (0 if order.group_id else order.junk_count),
        group_id=str(order.group_id) if order.group_id else None,
        group_name=order.group_name,
        your_share=(share.amount if share else 0) if order.group_id else None,
    )  # fmt: skip


async def track_order(session: AsyncSession, user_id: uuid.UUID, order_id: str) -> OrderOut:
    order = await _visible_order(session, user_id, order_id)
    await advance_order(session, order)
    return await render_order(session, order, user_id)


async def list_orders(session: AsyncSession, user_id: uuid.UUID, limit: int = 20) -> list[OrderOut]:
    rows = (
        await session.execute(
            select(Order)
            .where(_visible_to(user_id))
            .order_by(Order.placed_at.desc())
            .limit(max(1, min(limit, 50)))
            .with_for_update()
        )
    ).scalars().all()  # fmt: skip
    out = []
    for o in rows:
        await advance_order(session, o)
        out.append(await render_order(session, o, user_id))
    return out


async def cancel_order(session: AsyncSession, user_id: uuid.UUID, order_id: str) -> OrderOut:
    order = await _visible_order(session, user_id, order_id)
    if not await _may_cancel(session, order, user_id):
        raise Forbidden("Only the group admin can cancel a group order", code="NOT_GROUP_ADMIN")
    await advance_order(session, order)  # it may already have moved on
    if order.status == "CANCELLED":
        return await render_order(session, order, user_id)  # idempotent
    if order.status not in CANCELLABLE:
        raise Conflict(
            f"Order is {order.status} and can no longer be cancelled (only PLACED or ACCEPTED).",
            code="NOT_CANCELLABLE", details={"status": order.status},
        )  # fmt: skip
    ts = now()
    order.status = "CANCELLED"
    order.cancelled_at = ts
    order.updated_at = ts
    order.next_transition_at = None
    session.add(OrderEvent(order_id=order.id, status="CANCELLED", at=ts))
    await session.flush()
    if order.group_id is None:
        await groups.announce_cancel(session, await get_user(session, user_id), order.id)
    elif await session.get(Group, order.group_id):
        await groups.post(session, order.group_id, user_id, f"Order {order.id} was cancelled")
    return await render_order(session, order, user_id)
