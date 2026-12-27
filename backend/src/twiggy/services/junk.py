"""Junk-food limits and history.

The ordering model says which dishes in the bucket are junk; the server counts portions from the
bucket, so the model never supplies a number. Weeks start on Monday and months on the 1st, in
``LOCAL_UTC_OFFSET_MINUTES`` time. Cancelled orders do not count. No limit means unlimited.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy.config import get_settings
from twiggy.models import JunkItem, Order
from twiggy.schemas import JunkUsage, Warning_
from twiggy.services.users import Profile


def period_starts(at: datetime | None = None) -> tuple[datetime, datetime]:
    """(start of this week, start of this month), local calendar, returned in UTC."""
    tz = timezone(timedelta(minutes=get_settings().local_utc_offset_minutes))
    local = (at or datetime.now(UTC)).astimezone(tz)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    week = day - timedelta(days=day.weekday())
    return week.astimezone(UTC), day.replace(day=1).astimezone(UTC)


async def _count_since(session: AsyncSession, user_id: uuid.UUID, since: datetime) -> int:
    total = await session.scalar(
        select(func.coalesce(func.sum(JunkItem.quantity), 0))
        .join(Order, Order.id == JunkItem.order_id)
        .where(
            JunkItem.user_id == user_id,
            JunkItem.ordered_at >= since,
            Order.status != "CANCELLED",
        )
    )
    return int(total or 0)


async def usage(session: AsyncSession, p: Profile, this_order: int = 0) -> JunkUsage:
    week, month = period_starts()
    return JunkUsage(
        this_order=this_order,
        week_used=await _count_since(session, p.user_id, week),
        week_limit=p.junk_weekly_limit,
        month_used=await _count_since(session, p.user_id, month),
        month_limit=p.junk_monthly_limit,
    )


def limit_warnings(u: JunkUsage) -> list[Warning_]:
    """Only an order that itself contains junk can break a limit."""
    out: list[Warning_] = []
    if u.this_order == 0:
        return out
    for code, period, used, limit in (
        ("JUNK_WEEKLY_LIMIT", "week", u.week_used, u.week_limit),
        ("JUNK_MONTHLY_LIMIT", "month", u.month_used, u.month_limit),
    ):
        if limit is not None and used + u.this_order > limit:
            out.append(
                Warning_(
                    code=code,
                    message=f"This takes you to {used + u.this_order} junk items this {period} "
                    f"(your limit is {limit}).",
                )
            )
    return out
