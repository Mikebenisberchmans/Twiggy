"""One user's orders as *they* experienced them.

A personal order counts in full. A group order counts for each person in it as their share of the
money and only the dishes they added. Analytics, favourites and suggestions all read through here,
so the admin who checked out is never charged for the whole group.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy.models import Order, OrderShare


@dataclass(frozen=True, slots=True)
class MyOrder:
    id: str
    restaurant_id: str
    confirmation_id: str
    status: str
    total: int  # what this user paid
    items: list[dict[str, Any]]  # what this user added
    junk_count: int
    placed_at: datetime


async def user_orders(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    until: datetime | None = None,
    include_cancelled: bool = True,
    limit: int | None = None,
) -> list[MyOrder]:
    """Newest first."""
    stmt = (
        select(Order, OrderShare)
        .outerjoin(OrderShare, and_(OrderShare.order_id == Order.id, OrderShare.user_id == user_id))
        .where(
            or_(
                and_(Order.user_id == user_id, Order.group_id.is_(None)),
                OrderShare.user_id == user_id,
            )
        )
        .order_by(Order.placed_at.desc(), Order.id.desc())
    )
    if until is not None:
        stmt = stmt.where(Order.placed_at <= until)
    if not include_cancelled:
        stmt = stmt.where(Order.status != "CANCELLED")
    if limit is not None:
        stmt = stmt.limit(limit)
    return [
        MyOrder(
            id=o.id, restaurant_id=o.restaurant_id, confirmation_id=o.confirmation_id,
            status=o.status, placed_at=o.placed_at,
            total=share.amount if share else o.total,
            items=share.items if share else o.items,
            junk_count=share.junk_count if share else o.junk_count,
        )
        for o, share in (await session.execute(stmt)).all()
    ]  # fmt: skip
