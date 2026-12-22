"""Read-only suggestions, built from order history and the searches Genie actually ran.

Two views:

* ``overall``  - what this user usually orders on weekdays / weekends, their favourites with
  cross-recommendations from them, and the best rated dishes, with cuisine habits breaking ties.
* ``for_chat`` - Genie puts one dish in the cart; this replays the search behind that choice
  and returns every other match. No LLM is involved, so it costs nothing extra, cannot invent
  a dish, and applies the same diet/allergen rules as search.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy.config import get_settings
from twiggy.errors import NotFound
from twiggy.models import ChatSession, Dish, Order, Restaurant
from twiggy.schemas import (
    DayPreference,
    DayType,
    DishOut,
    FavouriteDish,
    FavouriteRestaurant,
    Favourites,
    OverallSuggestions,
    QuerySuggestions,
    RestaurantInfo,
    SuggestedDish,
    SuggestionGroup,
)
from twiggy.services import catalog
from twiggy.services.users import Profile, get_user, to_profile

HISTORY_LIMIT = 200
USUALS_LIMIT = 5
TOP_RATED_LIMIT = 10
GROUP_LIMIT = 20
MAX_GROUPS = 3
CROSS_LIMIT = 3  # per direction
# Portion variants of one dish. Other brackets, such as "(Coastal)", name a different recipe.
_PORTION = re.compile(r"\s*\((?:regular|large|combo|special)\)", re.IGNORECASE)
SEARCH_TOOLS = ("search_restaurants", "get_menu")


def day_type(at: datetime) -> DayType:
    local = at.astimezone(timezone(timedelta(minutes=get_settings().local_utc_offset_minutes)))
    return "weekend" if local.weekday() >= 5 else "weekday"


def _card(info: RestaurantInfo, d: DishOut, times: int = 0) -> SuggestedDish:
    return SuggestedDish(
        dish_id=d.id, name=d.name, restaurant_id=info.id, restaurant_name=info.name,
        cuisine=info.cuisine, veg_type=d.veg_type, spice_level=d.spice_level, price=d.price,
        rating=d.rating, eta_minutes=d.eta_minutes, times_ordered=times,
    )  # fmt: skip


def _diverse(
    cards: Iterable[SuggestedDish], limit: int, per_restaurant: int, per_name: int | None = None
) -> list[SuggestedDish]:
    """Keep the given order, but stop one kitchen or one dish name filling the list."""
    by_restaurant: Counter[str] = Counter()
    by_name: Counter[str] = Counter()
    out: list[SuggestedDish] = []
    for c in cards:
        name = c.name.lower()
        if by_restaurant[c.restaurant_id] >= per_restaurant:
            continue
        if per_name is not None and by_name[name] >= per_name:
            continue
        by_restaurant[c.restaurant_id] += 1
        by_name[name] += 1
        out.append(c)
        if len(out) == limit:
            break
    return out


# ---------------------------------------------------------------------------- favourites
def base_name(dish_name: str) -> str:
    return _PORTION.sub("", dish_name).strip()


async def _history(session: AsyncSession, user_id: uuid.UUID) -> list[Order]:
    rows = await session.execute(
        select(Order)
        .where(Order.user_id == user_id, Order.status != "CANCELLED")
        .order_by(Order.placed_at.desc())
        .limit(HISTORY_LIMIT)
    )
    return list(rows.scalars())


async def _favourites(session: AsyncSession, orders: list[Order]) -> Favourites:
    """Counted in orders, not quantity: three biryanis in one order is one visit."""
    threshold = get_settings().favourite_after_orders
    visits = Counter(o.restaurant_id for o in orders)
    dish_orders: Counter[str] = Counter()
    display: dict[str, str] = {}
    for o in orders:
        names = {base_name(item["name"]) for item in o.items}
        display.update({n.lower(): n for n in names})
        dish_orders.update({n.lower() for n in names})

    liked = sorted(
        (rid for rid, n in visits.items() if n > threshold), key=lambda r: (-visits[r], r)
    )
    names_by_id: dict[str, str] = {}
    if liked:
        rows = await session.execute(
            select(Restaurant.id, Restaurant.name).where(Restaurant.id.in_(liked))
        )
        names_by_id = {rid: name for rid, name in rows.all()}
    return Favourites(
        restaurants=[
            FavouriteRestaurant(restaurant_id=r, name=names_by_id[r], order_count=visits[r])
            for r in liked
            if r in names_by_id
        ],
        dishes=[
            FavouriteDish(name=display[key], order_count=n)
            for key, n in sorted(dish_orders.items(), key=lambda x: (-x[1], x[0]))
            if n > threshold
        ],
    )


async def favourites(session: AsyncSession, user_id: uuid.UUID) -> Favourites:
    await get_user(session, user_id)
    return await _favourites(session, await _history(session, user_id))


def _cross_recommend(
    fav: Favourites, orders: list[Order], pool: list[tuple[RestaurantInfo, DishOut]]
) -> list[SuggestedDish]:
    """``pool`` must already be limited to what is safe, orderable and within budget."""
    out: list[SuggestedDish] = []
    fav_dishes = {d.name.lower() for d in fav.dishes}
    fav_places = {r.restaurant_id for r in fav.restaurants}

    # 1. Favourite restaurant -> its best rated dish, other than the favourites themselves.
    for place in fav.restaurants[:CROSS_LIMIT]:
        options = [
            (i, d) for i, d in pool
            if i.id == place.restaurant_id and base_name(d.name).lower() not in fav_dishes
        ]  # fmt: skip
        if options:
            info, dish = min(options, key=lambda x: (-x[1].rating, x[1].price, x[1].id))
            card = _card(info, dish)
            card.reason = f"Best rated at {place.name}, your favourite"
            out.append(card)

    # 2. Favourite dish -> the best rated restaurant that the user does not already get it from.
    for fav_dish in fav.dishes[:CROSS_LIMIT]:
        key = fav_dish.name.lower()
        had_from = {
            o.restaurant_id for o in orders
            if any(base_name(item["name"]).lower() == key for item in o.items)
        }  # fmt: skip
        options = [
            (i, d) for i, d in pool
            if base_name(d.name).lower() == key and i.id not in had_from | fav_places
        ]  # fmt: skip
        if options:
            info, dish = min(
                options, key=lambda x: (-x[0].rating, -x[1].rating, x[1].eta_minutes, x[1].id)
            )
            card = _card(info, dish)
            card.reason = f"You like {fav_dish.name}. This kitchen is rated {info.rating:.1f}"
            out.append(card)
    return out


# ------------------------------------------------------------------------------- overall
async def overall(
    session: AsyncSession, user_id: uuid.UUID, day: DayType | None = None
) -> OverallSuggestions:
    p = to_profile(await get_user(session, user_id))
    today = day_type(datetime.now(UTC))
    day = day or today

    orders = await _history(session, user_id)

    cuisines: dict[str, str] = {}
    if orders:
        rows = await session.execute(
            select(Restaurant.id, Restaurant.cuisine).where(
                Restaurant.id.in_({o.restaurant_id for o in orders})
            )
        )
        cuisines = {rid: cuisine for rid, cuisine in rows.all()}

    preferences: dict[DayType, DayPreference] = {}
    affinity: Counter[str] = Counter()
    ordered: Counter[str] = Counter()  # dish id -> number of orders containing it, this day type
    kinds: tuple[DayType, DayType] = ("weekday", "weekend")
    for kind in kinds:
        mine = [o for o in orders if day_type(o.placed_at) == kind]
        counts = Counter(cuisines[o.restaurant_id] for o in mine if o.restaurant_id in cuisines)
        preferences[kind] = DayPreference(
            order_count=len(mine),
            top_cuisines=[c for c, _ in counts.most_common(3)],
            average_total=round(sum(o.total for o in mine) / len(mine)) if mine else None,
        )
        if kind == day:
            affinity = counts
            for o in mine:
                ordered.update({item["dish_id"] for item in o.items})

    matched = await catalog.matching_dishes(session, p, catalog.SearchFilters())
    infos, grouped = matched if matched else ({}, {})
    pool = [(infos[rid], d) for rid, ds in grouped.items() for d in ds]

    # The pool only holds what can be ordered right now, so a favourite that is closed,
    # out of range or now unsafe for this profile simply does not appear.
    usuals = sorted(
        (_card(i, d, ordered[d.id]) for i, d in pool if d.id in ordered),
        key=lambda c: (-c.times_ordered, -c.rating, c.price, c.dish_id),
    )[:USUALS_LIMIT]

    fav = await _favourites(session, orders)
    from_favourites = _cross_recommend(
        fav, orders, [(i, d) for i, d in pool if d.price <= p.budget]
    )

    shown = {c.dish_id for c in usuals + from_favourites}
    ranked = sorted(
        ((i, d) for i, d in pool if d.id not in shown and d.price <= p.budget),
        key=lambda x: (
            -x[1].rating, -affinity[x[0].cuisine], -x[0].rating, x[1].eta_minutes,
            x[1].price, x[1].id,
        ),
    )  # fmt: skip
    top_rated = _diverse(
        (_card(i, d, ordered[d.id]) for i, d in ranked),
        TOP_RATED_LIMIT, per_restaurant=2, per_name=2,
    )  # fmt: skip

    return OverallSuggestions(
        day_type=day, today=today, preferences=preferences, usuals=usuals, favourites=fav,
        from_favourites=from_favourites, top_rated=top_rated,
    )  # fmt: skip


# ----------------------------------------------------------------------------- per query
class _SearchArgs(BaseModel):
    """The subset of tool arguments that narrow results. Model output, so validated again."""

    restaurant_id: str | None = None  # get_menu only
    query: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    min_rating: float | None = Field(default=None, ge=0, le=5)
    max_price: int | None = Field(default=None, ge=1)
    max_price_band: int | None = Field(default=None, ge=1, le=4)
    min_spice: int | None = Field(default=None, ge=0, le=5)
    max_spice: int | None = Field(default=None, ge=0, le=5)
    max_eta_minutes: int | None = Field(default=None, ge=1)


@dataclass(slots=True)
class ChatSearch:
    turn: int
    text: str
    calls: list[tuple[str, dict[str, Any]]]
    picked: list[str] = field(default_factory=list)  # dish ids Genie added, then kept
    max_total: int | None = None


def latest_search(messages: list[dict[str, Any]]) -> ChatSearch | None:
    """Find the most recent turn that searched, and what Genie picked from it onwards.

    Pure. Follow-ups such as "make it two" or "yes" do not search, so they keep the list.
    """
    # A failed call is stored as {"error": ...}. Long results are truncated and are no longer
    # valid JSON, so test the prefix instead of parsing.
    failed = {
        m.get("tool_call_id")
        for m in messages
        if m.get("role") == "tool" and str(m.get("content", "")).startswith('{"error"')
    }
    turns: list[tuple[str, list[tuple[str, dict[str, Any]]]]] = []
    for m in messages:
        if m.get("role") == "user":
            turns.append((str(m.get("content", "")), []))
            continue
        for tc in m.get("tool_calls") or []:
            if not turns or tc.get("id") in failed:
                continue
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                continue
            if isinstance(args, dict):
                turns[-1][1].append((fn.get("name", ""), args))

    for n in range(len(turns) - 1, -1, -1):
        text, calls = turns[n]
        searches = [c for c in calls if c[0] in SEARCH_TOOLS]
        if not searches:
            continue
        # A menu lookup after a search is only Genie reading one kitchen: the search is
        # the wider view of what the user asked for.
        wide = [c for c in searches if c[0] == "search_restaurants"]
        found = ChatSearch(turn=n, text=text, calls=wide or searches)
        picked: dict[str, None] = {}
        for _, later in turns[n:]:
            for name, args in later:
                if name == "add_to_cart":
                    dish_id = str(args.get("dish_id", "")).strip().upper()
                    if args.get("mode") == "set" and args.get("quantity") == 0:
                        picked.pop(dish_id, None)
                    else:
                        picked[dish_id] = None
        for name, args in calls:
            limit = args.get("max_total")
            if name == "preview_order" and isinstance(limit, int) and limit > 0:
                found.max_total = limit
        found.picked = list(picked)
        return found
    return None


def _label(a: _SearchArgs, restaurant_name: str | None) -> str:
    parts = [a.query or a.cuisine or "Any dish"]
    if a.query and a.cuisine:
        parts.append(a.cuisine)
    if restaurant_name:
        parts.append(f"at {restaurant_name}")
    if a.veg_only:
        parts.append("veg only")
    if a.max_price is not None:
        parts.append(f"up to ₹{a.max_price}")
    if a.min_spice is not None:
        parts.append(f"spice {a.min_spice}+")
    if a.max_spice is not None:
        parts.append(f"spice up to {a.max_spice}")
    if a.max_eta_minutes is not None:
        parts.append(f"within {a.max_eta_minutes} min")
    if a.min_rating is not None:
        parts.append(f"rated {a.min_rating:g}+")
    return ", ".join(parts)


def _cap_price(a: _SearchArgs, max_total: int | None) -> _SearchArgs:
    if max_total is None or (a.max_price is not None and a.max_price <= max_total):
        return a
    return a.model_copy(update={"max_price": max_total})


async def _replay(
    session: AsyncSession, p: Profile, tool: str, a: _SearchArgs
) -> tuple[list[SuggestedDish], str | None]:
    """Run one recorded call again, without the result limits the model worked under."""
    filters = catalog.SearchFilters(
        query=a.query, cuisine=a.cuisine, veg_only=a.veg_only, min_rating=a.min_rating,
        max_price=a.max_price, max_price_band=a.max_price_band, min_spice=a.min_spice,
        max_spice=a.max_spice, max_eta_minutes=a.max_eta_minutes,
    )  # fmt: skip
    if tool == "search_restaurants":
        matched = await catalog.matching_dishes(session, p, filters)
        infos, grouped = matched if matched else ({}, {})
        cards = [_card(infos[rid], d) for rid, ds in grouped.items() for d in ds]
        # Search also matches restaurant names, so "biryani" returns the fish fry at
        # "Biryani Cafe". Prefer dishes actually called that, when there are any.
        named = [c for c in cards if catalog.name_matches(a.query, c.name)]
        return named or cards, None

    try:
        menu = await catalog.get_menu(
            session, p, a.restaurant_id or "", query=a.query, max_price=a.max_price,
            min_spice=a.min_spice, max_spice=a.max_spice,
        )  # fmt: skip
    except NotFound:
        return [], None
    if not menu.restaurant.can_order:
        return [], menu.restaurant.name
    return [_card(menu.restaurant, d) for d in menu.dishes], menu.restaurant.name


async def for_chat(
    session: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID
) -> QuerySuggestions:
    chat = (
        await session.execute(
            select(ChatSession).where(ChatSession.id == session_id, ChatSession.user_id == user_id)
        )
    ).scalar_one_or_none()
    if chat is None:
        raise NotFound("Chat session not found", code="SESSION_NOT_FOUND")
    found = latest_search(chat.messages)
    if found is None:
        return QuerySuggestions()

    # The current profile, not the one at search time: a newly added allergy applies at once.
    p = to_profile(await get_user(session, user_id))
    picked_names: list[str] = []
    if found.picked:
        rows = await session.execute(select(Dish.id, Dish.name).where(Dish.id.in_(found.picked)))
        names = {dish_id: name for dish_id, name in rows.all()}
        picked_names = [names[i] for i in found.picked if i in names]

    groups: list[SuggestionGroup] = []
    seen: set[str] = set(found.picked)
    done: list[tuple[str, _SearchArgs]] = []
    for tool, raw in reversed(found.calls):  # newest first: usually the refined search
        if len(groups) == MAX_GROUPS:
            break
        try:
            args = _SearchArgs.model_validate(raw)
        except ValidationError:
            continue
        if (tool, args) in done:
            continue
        done.append((tool, args))
        # A spending limit on the order also caps any single alternative.
        capped = _cap_price(args, found.max_total)
        cards, restaurant_name = await _replay(session, p, tool, capped)
        fresh = sorted(
            (c for c in cards if c.dish_id not in seen),
            key=lambda c: (-c.rating, c.eta_minutes, c.price, c.dish_id),
        )
        if not fresh:
            continue
        per_restaurant = GROUP_LIMIT if tool == "get_menu" else 3
        shown = _diverse(fresh, GROUP_LIMIT, per_restaurant=per_restaurant)
        seen.update(c.dish_id for c in shown)
        groups.append(
            SuggestionGroup(
                label=_label(capped, restaurant_name), total_matches=len(fresh), dishes=shown
            )
        )

    return QuerySuggestions(
        key=f"{chat.id}:{found.turn}", query_text=found.text, picked=picked_names, groups=groups
    )
