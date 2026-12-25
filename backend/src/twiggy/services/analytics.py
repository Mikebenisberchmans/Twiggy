"""The dashboard: one user's spending and habits, computed from their orders on each request.

Read only, no LLM. Periods are calendar periods in ``LOCAL_UTC_OFFSET_MINUTES`` time (weeks start
on Monday). Cancelled orders count only as cancellations.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy import guardrails
from twiggy.models import Confirmation, Dish, Restaurant
from twiggy.schemas import (
    Analytics,
    AnalyticsHabits,
    AnalyticsJunk,
    AnalyticsPeriod,
    AnalyticsSummary,
    MealTimeCount,
    RankedCuisine,
    RankedDish,
    RankedPlace,
    SpendSummary,
    TrendPoint,
)
from twiggy.services import junk, mealtime
from twiggy.services.cart import out_of_area
from twiggy.services.history import user_orders
from twiggy.services.suggestions import DishKey, base_name, dish_key, local_time
from twiggy.services.users import Profile, get_user, to_profile

TOP_LIMIT = 5
MIN_ORDERS_FOR_HABIT = 3  # fewer orders than this is not a habit
MAX_MONTH_BARS = 24  # a longer history is charted by year


@dataclass(frozen=True, slots=True)
class Row:
    at: datetime  # local time
    status: str
    total: int
    items: list[dict[str, Any]]
    junk_count: int
    restaurant_id: str
    restaurant_name: str
    cuisine: str
    over_budget: bool


def period_bounds(
    period: AnalyticsPeriod, local_now: datetime
) -> tuple[datetime, datetime, datetime] | None:
    """(start, previous start, previous end), or None for "overall".

    The previous window is as long as the elapsed part of this one, so a period that has just
    begun is not compared with a whole one.
    """
    day = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        start = day - timedelta(days=day.weekday())
        previous = start - timedelta(days=7)
    elif period == "month":
        start = day.replace(day=1)
        previous = (start - timedelta(days=1)).replace(day=1)
    elif period == "year":
        start = day.replace(month=1, day=1)
        previous = start.replace(year=start.year - 1)
    else:
        return None
    # A shorter previous period (February) ends where this one starts.
    return start, previous, min(previous + (local_now - start), start)


def _next_month(d: date) -> date:
    return date(d.year + d.month // 12, d.month % 12 + 1, 1)


def _trend(
    period: AnalyticsPeriod, rows: Sequence[Row], start: date, today: date
) -> list[TrendPoint]:
    """One bar per day (week, month) or per month or year, empty ones included."""
    if period in ("week", "month"):
        unit = "day"
    elif (
        period == "overall"
        and (today.year - start.year) * 12 + today.month - start.month >= MAX_MONTH_BARS
    ):
        unit = "year"
    else:
        unit = "month"

    def bucket(d: date) -> date:
        if unit == "day":
            return d
        return d.replace(day=1) if unit == "month" else d.replace(month=1, day=1)

    points: list[TrendPoint] = []
    cursor = bucket(start)
    while cursor <= today:
        if unit == "day":
            label = cursor.strftime("%a") if period == "week" else str(cursor.day)
            following = cursor + timedelta(days=1)
        elif unit == "month":
            label = cursor.strftime("%b" if period == "year" else "%b %y")
            following = _next_month(cursor)
        else:
            label, following = str(cursor.year), cursor.replace(year=cursor.year + 1)
        points.append(TrendPoint(label=label, start=cursor, spend=0, orders=0))
        cursor = following

    by_start = {p.start: p for p in points}
    for r in rows:
        point = by_start[bucket(r.at.date())]
        point.spend += r.total
        point.orders += 1
    return points


def _places(rows: Sequence[Row]) -> list[RankedPlace]:
    found: dict[str, RankedPlace] = {}
    for r in rows:
        p = found.setdefault(
            r.restaurant_id,
            RankedPlace(restaurant_id=r.restaurant_id, name=r.restaurant_name, orders=0, spend=0),
        )
        p.orders += 1
        p.spend += r.total
    return sorted(found.values(), key=lambda p: (-p.orders, -p.spend, p.name))[:TOP_LIMIT]


def _cuisines(rows: Sequence[Row]) -> list[RankedCuisine]:
    found: dict[str, RankedCuisine] = {}
    for r in rows:
        c = found.setdefault(r.cuisine, RankedCuisine(name=r.cuisine, orders=0, spend=0))
        c.orders += 1
        c.spend += r.total
    return sorted(found.values(), key=lambda c: (-c.orders, -c.spend, c.name))[:TOP_LIMIT]


def _blocked(p: Profile, dish: Dish | None, restaurant: Restaurant | None) -> str | None:
    """Why this dish cannot be reordered now. ``add_to_cart`` enforces the same rules."""
    if dish is None or restaurant is None:
        return "No longer on the menu"
    if not restaurant.is_open:
        return "Restaurant is closed"
    if out_of_area(p, restaurant):
        return "Outside your delivery area"
    violations = guardrails.dish_violations(p.diet, p.allergens, dish)
    return violations[0].message if violations else None


async def _dishes(session: AsyncSession, p: Profile, rows: Sequence[Row]) -> list[RankedDish]:
    """Most ordered dishes by portions. Portion sizes of one dish are merged."""
    quantity: Counter[DishKey] = Counter()
    visits: Counter[DishKey] = Counter()
    latest: dict[DishKey, tuple[dict[str, Any], str]] = {}
    for r in rows:  # oldest first, so the last write is the newest
        seen: set[DishKey] = set()
        for item in r.items:
            key = dish_key(r.restaurant_id, item["name"])
            quantity[key] += item["quantity"]
            latest[key] = (item, r.restaurant_name)
            seen.add(key)
        visits.update(seen)

    top = sorted(quantity, key=lambda k: (-quantity[k], -visits[k], k[1], k[0]))[:TOP_LIMIT]
    out: list[RankedDish] = []
    for key in top:
        item, restaurant_name = latest[key]
        dish = await session.get(Dish, item["dish_id"])
        restaurant = await session.get(Restaurant, key[0])
        out.append(
            RankedDish(
                dish_id=item["dish_id"], name=base_name(item["name"]),
                restaurant_name=restaurant_name, quantity=quantity[key], orders=visits[key],
                price=dish.price if dish else None,
                unavailable_reason=_blocked(p, dish, restaurant),
            )
        )  # fmt: skip
    return out


def _habits(rows: Sequence[Row]) -> AnalyticsHabits:
    windows = Counter(mealtime.meal_window(r.at) for r in rows)
    veg: Counter[str] = Counter()
    spice = portions = 0
    for r in rows:
        for item in r.items:
            veg[item["veg_type"]] += item["quantity"]
            spice += item["spice_level"] * item["quantity"]
            portions += item["quantity"]
    weekend = sum(r.at.weekday() >= 5 for r in rows)
    return AnalyticsHabits(
        meal_times=[
            MealTimeCount(window=w, label=label, orders=windows[w])
            for w, label in mealtime.WINDOW_LABELS.items()
        ],
        weekday_orders=len(rows) - weekend,
        weekend_orders=weekend,
        veg_portions=veg["veg"],
        egg_portions=veg["egg"],
        nonveg_portions=veg["nonveg"],
        average_spice=round(spice / portions, 1) if portions else None,
    )


def _insights(
    summary: AnalyticsSummary,
    previous: SpendSummary | None,
    habits: AnalyticsHabits,
    places: list[RankedPlace],
    period: AnalyticsPeriod,
) -> list[str]:
    out: list[str] = []
    if previous and previous.spend and summary.orders:
        change = round((summary.spend - previous.spend) * 100 / previous.spend)
        if change:
            direction = "more" if change > 0 else "less"
            out.append(f"You spent {abs(change)}% {direction} than at this point last {period}.")
        else:
            out.append(f"You spent about the same as at this point last {period}.")
    if summary.orders >= MIN_ORDERS_FOR_HABIT:
        busiest = max(habits.meal_times, key=lambda m: m.orders)
        if busiest.orders * 2 > summary.orders:
            out.append(f"Most of your orders are {busiest.label} orders.")
        if places[0].orders >= MIN_ORDERS_FOR_HABIT:
            out.append(
                f"{places[0].name} is your most frequent kitchen ({places[0].orders} orders)."
            )
    return out


async def build(
    session: AsyncSession, user_id: uuid.UUID, period: AnalyticsPeriod, at: datetime | None = None
) -> Analytics:
    p = to_profile(await get_user(session, user_id))
    now = at or datetime.now(UTC)
    local_now = local_time(now)
    mine = (await user_orders(session, user_id, until=now))[::-1]  # oldest first
    places_by_id = {
        r.id: r
        for r in (
            await session.execute(
                select(Restaurant).where(Restaurant.id.in_({o.restaurant_id for o in mine}))
            )
        ).scalars()
    }
    reasons = {
        cid: ack
        for cid, ack in (
            await session.execute(
                select(Confirmation.id, Confirmation.ack_reasons).where(
                    Confirmation.id.in_([o.confirmation_id for o in mine])
                )
            )
        ).all()
    }
    history = [
        Row(
            at=local_time(o.placed_at), status=o.status, total=o.total, items=o.items,
            junk_count=o.junk_count, restaurant_id=o.restaurant_id,
            restaurant_name=places_by_id[o.restaurant_id].name,
            cuisine=places_by_id[o.restaurant_id].cuisine,
            over_budget="OVER_BUDGET" in reasons[o.confirmation_id],
        )
        for o in mine
    ]  # fmt: skip
    kept = [r for r in history if r.status != "CANCELLED"]

    bounds = period_bounds(period, local_now)
    previous = None
    if bounds is None:
        start = None
        in_period = history
    else:
        first, previous_start, previous_end = bounds
        start = first.date()
        in_period = [r for r in history if r.at >= first]
        before = [r for r in kept if previous_start <= r.at < previous_end]
        previous = SpendSummary(spend=sum(r.total for r in before), orders=len(before))
    rows = [r for r in in_period if r.status != "CANCELLED"]

    spend = sum(r.total for r in rows)
    summary = AnalyticsSummary(
        spend=spend,
        orders=len(rows),
        average_order=round(spend / len(rows)) if rows else 0,
        portions=sum(i["quantity"] for r in rows for i in r.items),
        cancelled=len(in_period) - len(rows),
    )
    habits = _habits(rows)
    places = _places(rows)
    chart_start = start or (rows[0].at.date() if rows else local_now.date())
    return Analytics(
        period=period,
        start=start,
        has_orders=bool(history),
        summary=summary,
        previous=previous,
        trend=_trend(period, rows, chart_start, local_now.date()) if rows else [],
        restaurants=places,
        cuisines=_cuisines(rows),
        dishes=await _dishes(session, p, rows),
        habits=habits,
        junk=AnalyticsJunk(
            period_portions=sum(r.junk_count for r in rows), usage=await junk.usage(session, p)
        ),
        over_budget_orders=sum(r.over_budget for r in rows),
        insights=_insights(summary, previous, habits, places, period),
    )
