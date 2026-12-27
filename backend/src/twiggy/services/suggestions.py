"""Suggestions, built from order history and the searches Genie actually ran.

``panel`` is what the web app shows: three sections built together so no dish repeats.
The two older views remain for API clients:

* ``overall``  - what this user usually orders on weekdays / weekends, their favourites with
  cross-recommendations from them, and the best rated dishes, with cuisine habits breaking ties.
* ``for_chat`` - Genie puts one dish in the bucket; this replays the search behind that choice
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
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy.config import get_settings
from twiggy.errors import NotFound
from twiggy.models import ChatSession, Dish, DismissedSuggestion, Restaurant
from twiggy.schemas import (
    DayPreference,
    DayType,
    DishOut,
    DismissedOut,
    FavouriteDish,
    FavouriteRestaurant,
    Favourites,
    OverallSuggestions,
    QuerySuggestions,
    RestaurantInfo,
    SearchSection,
    SuggestedDish,
    SuggestionGroup,
    SuggestionPanel,
    SuggestionSection,
    WeatherCondition,
    WeatherInfo,
    WeatherSection,
)
from twiggy.services import catalog, mealtime, weather
from twiggy.services.history import MyOrder, user_orders
from twiggy.services.users import Profile, get_user, to_profile

HISTORY_LIMIT = 200
USUALS_LIMIT = 5
TOP_RATED_LIMIT = 10
GROUP_LIMIT = 20
MAX_GROUPS = 3
CROSS_LIMIT = 3  # per direction
SECTION_LIMIT = 3  # cards per panel section
BETTER_BY_TENTHS = 2  # "better elsewhere" needs +0.2 stars
# Portion variants of one dish. Other brackets, such as "(Coastal)", name a different recipe.
_PORTION = re.compile(r"\s*\((?:regular|large|combo|special)\)", re.IGNORECASE)
SEARCH_TOOLS = ("search_restaurants", "get_menu")


def local_time(at: datetime) -> datetime:
    return at.astimezone(timezone(timedelta(minutes=get_settings().local_utc_offset_minutes)))


def day_type(at: datetime) -> DayType:
    local = local_time(at)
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


DishKey = tuple[str, str]


def dish_key(restaurant_id: str, name: str) -> DishKey:
    """One kitchen's dish, whatever the portion size. Used to dedupe and to dismiss."""
    return restaurant_id, base_name(name).lower()


def _key(c: SuggestedDish) -> DishKey:
    return dish_key(c.restaurant_id, c.name)


# ---------------------------------------------------------------------------- dismissals
async def dismiss(session: AsyncSession, user_id: uuid.UUID, dish_id: str) -> DismissedOut:
    await get_user(session, user_id)
    dish = await session.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise NotFound(f"Dish {dish_id} not found", code="DISH_NOT_FOUND")
    await session.execute(
        insert(DismissedSuggestion)
        .values(user_id=user_id, dish_id=dish.id)
        .on_conflict_do_nothing()
    )
    return DismissedOut(dish_id=dish.id)


async def _dismissed(session: AsyncSession, user_id: uuid.UUID) -> set[DishKey]:
    rows = await session.execute(
        select(Dish.restaurant_id, Dish.name)
        .join(DismissedSuggestion, DismissedSuggestion.dish_id == Dish.id)
        .where(DismissedSuggestion.user_id == user_id)
    )
    return {dish_key(rid, name) for rid, name in rows.all()}


async def _history(session: AsyncSession, user_id: uuid.UUID) -> list[MyOrder]:
    orders = await user_orders(session, user_id, include_cancelled=False, limit=HISTORY_LIMIT)
    # Paying a share of a group order without eating from it is not a taste.
    return [o for o in orders if o.items]


async def _favourites(session: AsyncSession, orders: list[MyOrder]) -> Favourites:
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
    fav: Favourites, orders: list[MyOrder], pool: list[tuple[RestaurantInfo, DishOut]]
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
    hidden = await _dismissed(session, user_id)
    pool = [
        (infos[rid], d)
        for rid, ds in grouped.items()
        for d in ds
        if dish_key(rid, d.name) not in hidden
    ]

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
    hidden = await _dismissed(session, user_id)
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
            (c for c in cards if c.dish_id not in seen and _key(c) not in hidden),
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


# --------------------------------------------------------------------------------- panel
def _pick(ranked: Iterable[tuple[int, SuggestedDish]], taken: set[DishKey]) -> list[SuggestedDish]:
    """Fill one section from ``(tier, card)`` pairs given in rank order, and claim the dishes.

    A lower tier is used up before the next one starts. Within a tier, a new restaurant and a
    new dish name go first; repeats of either only fill what is left.
    """
    tiers: dict[int, list[SuggestedDish]] = {}
    for tier, card in ranked:
        tiers.setdefault(tier, []).append(card)
    out: list[SuggestedDish] = []
    for tier in sorted(tiers):
        for varied in (True, False):
            for c in tiers[tier]:
                if len(out) == SECTION_LIMIT:
                    return out
                if _key(c) in taken:
                    continue
                if varied and any(
                    c.restaurant_id == o.restaurant_id or _key(c)[1] == _key(o)[1] for o in out
                ):
                    continue
                out.append(c)
                taken.add(_key(c))
    return out


@dataclass(slots=True)
class _Taste:
    places: set[str]
    dishes: set[str]  # lower-case base names

    def likes(self, c: SuggestedDish) -> bool:
        return c.restaurant_id in self.places or _key(c)[1] in self.dishes


async def _search_section(
    session: AsyncSession,
    p: Profile,
    user_id: uuid.UUID,
    session_id: uuid.UUID | None,
    taste: _Taste,
    taken: set[DishKey],
) -> SearchSection:
    if session_id is None:
        return SearchSection()
    # A stale or foreign id gives an empty section, not an error: the other two still matter.
    chat = (
        await session.execute(
            select(ChatSession).where(ChatSession.id == session_id, ChatSession.user_id == user_id)
        )
    ).scalar_one_or_none()
    found = latest_search(chat.messages) if chat else None
    if chat is None or found is None:
        return SearchSection()

    picked: dict[str, str] = {}
    picked_keys: set[DishKey] = set()
    if found.picked:
        rows = await session.execute(
            select(Dish.id, Dish.restaurant_id, Dish.name).where(Dish.id.in_(found.picked))
        )
        for dish_id, rid, name in rows.all():
            picked[dish_id] = name
            picked_keys.add(dish_key(rid, name))

    ranked: list[tuple[int, SuggestedDish]] = []
    done: list[tuple[str, _SearchArgs]] = []
    for tool, raw in reversed(found.calls):  # newest first: usually the refined search
        if len(done) == MAX_GROUPS:
            break
        try:
            args = _SearchArgs.model_validate(raw)
        except ValidationError:
            continue
        if (tool, args) in done:
            continue
        done.append((tool, args))
        # No profile budget here, as in search itself; only a limit the user stated.
        cards, _ = await _replay(session, p, tool, _cap_price(args, found.max_total))
        cards.sort(key=lambda c: (not taste.likes(c), -c.rating, c.eta_minutes, c.price, c.dish_id))
        for c in cards:
            if _key(c) not in picked_keys:
                c.reason = "Matches your search"
                ranked.append((len(done), c))

    return SearchSection(
        key=f"{chat.id}:{found.turn}",
        query_text=found.text,
        picked=[picked[i] for i in found.picked if i in picked],
        dishes=_pick(ranked, taken),
    )


def _weather_section(
    info: WeatherInfo,
    cards: list[SuggestedDish],
    taste: _Taste,
    window: mealtime.MealWindow,
    taken: set[DishKey],
) -> WeatherSection:
    fits = [
        (c, fit)
        for c in cards
        if (fit := weather.dish_fit(info.condition, c.name, c.spice_level)) is not None
    ]
    fits.sort(
        key=lambda x: (
            x[1].tier, -mealtime.meal_fit(x[0].name, window), not taste.likes(x[0]),
            -x[0].rating, x[0].eta_minutes, x[0].price, x[0].dish_id,
        )
    )  # fmt: skip
    ranked = []
    for card, fit in fits:
        # Cooling dishes come before the no-spice fallback; within each, the meal window.
        tier = fit.tier * 3 - mealtime.meal_fit(card.name, window)
        ranked.append((tier, card.model_copy(update={"reason": fit.reason})))
    return WeatherSection(info=info, dishes=_pick(ranked, taken))


def _tenths(rating: float) -> int:
    return round(rating * 10)  # float sums lie: 4.4 + 0.2 > 4.6


async def _usual_ratings(
    session: AsyncSession, orders: list[MyOrder], fav_dishes: set[str]
) -> dict[str, tuple[set[str], float]]:
    """favourite dish -> (restaurants it was ordered from, rating of the usual one)."""
    had: dict[str, Counter[str]] = {name: Counter() for name in fav_dishes}
    for o in orders:  # newest first, so a tie goes to the most recent restaurant
        for name in {base_name(item["name"]).lower() for item in o.items} & fav_dishes:
            had[name][o.restaurant_id] += 1
    ids = {rid for counts in had.values() for rid in counts}
    if not ids:
        return {}
    rows = await session.execute(
        select(Restaurant.id, Restaurant.rating).where(Restaurant.id.in_(ids))
    )
    ratings = {rid: float(rating) for rid, rating in rows.all()}
    return {
        name: (set(counts), ratings[counts.most_common(1)[0][0]])
        for name, counts in had.items()
        if counts
    }


def _worse_copy(
    c: SuggestedDish,
    infos: dict[str, RestaurantInfo],
    usual_places: dict[str, tuple[set[str], float]],
) -> bool:
    """A favourite dish from a new kitchen that is not clearly better than the usual one."""
    had_from, usual_rating = usual_places.get(_key(c)[1], (set(), None))
    if usual_rating is None or c.restaurant_id in had_from:
        return False
    return _tenths(infos[c.restaurant_id].rating) - _tenths(usual_rating) < BETTER_BY_TENTHS


def _for_you_section(
    cards: list[SuggestedDish],
    infos: dict[str, RestaurantInfo],
    orders: list[MyOrder],
    usual_places: dict[str, tuple[set[str], float]],
    taste: _Taste,
    now: datetime,
    condition: WeatherCondition | None,
    taken: set[DishKey],
) -> SuggestionSection:
    window = mealtime.meal_window(local_time(now))
    today = day_type(now)
    usual: set[DishKey] = set()
    usual_now: set[DishKey] = set()  # also ordered in this meal window
    for o in orders:
        if day_type(o.placed_at) != today:
            continue
        keys = {dish_key(o.restaurant_id, item["name"]) for item in o.items}
        usual |= keys
        if mealtime.meal_window(local_time(o.placed_at)) == window:
            usual_now |= keys

    def rank(c: SuggestedDish) -> tuple[Any, ...]:
        suits = condition is not None and weather.dish_fit(condition, c.name, c.spice_level)
        return (
            -mealtime.meal_fit(c.name, window), not taste.likes(c), _key(c) not in usual,
            -c.rating, not suits,  # weather only breaks ties
            c.eta_minutes, c.price, c.dish_id,
        )  # fmt: skip

    better: list[SuggestedDish] = []
    others: list[SuggestedDish] = []
    for c in cards:
        # It must not slip back in below as an ordinary "top rated" card either.
        if _worse_copy(c, infos, usual_places):
            continue
        had_from, usual_rating = usual_places.get(_key(c)[1], (set(), None))
        if usual_rating is not None and c.restaurant_id not in had_from:
            place_rating = infos[c.restaurant_id].rating
            reason = f"Kitchen rated {place_rating:.1f}, your usual is {usual_rating:.1f}"
            better.append(c.model_copy(update={"reason": reason}))
            continue
        if _key(c) in usual:
            when = f"{today} {mealtime.WINDOW_LABELS[window]}" if _key(c) in usual_now else today
            reason = f"Your {when} usual"
        elif c.restaurant_id in taste.places:
            reason = "From a restaurant you love"
        elif mealtime.meal_fit(c.name, window) > 0:
            reason = f"Top rated for {mealtime.WINDOW_LABELS[window]}"
        else:
            reason = "Top rated for you"
        others.append(c.model_copy(update={"reason": reason}))

    better.sort(
        key=lambda c: (-mealtime.meal_fit(c.name, window), -infos[c.restaurant_id].rating, rank(c))
    )
    others.sort(key=rank)
    # One slot is held for "better elsewhere", or usuals would always crowd it out.
    held = next((c for c in better if _key(c) not in taken), None)
    if held:
        taken.add(_key(held))
    dishes = _pick(((-mealtime.meal_fit(c.name, window), c) for c in others), taken)
    if held:
        dishes = dishes[: SECTION_LIMIT - 1]
        # Lead with it only if nothing else suits the time of day better.
        held_fit = mealtime.meal_fit(held.name, window)
        at = sum(mealtime.meal_fit(c.name, window) > held_fit for c in dishes)
        at = max(at, 1 if dishes and _key(dishes[0]) in usual_now else 0)
        dishes.insert(at, held)
    return SuggestionSection(dishes=dishes)


async def panel(
    session: AsyncSession,
    user_id: uuid.UUID,
    session_id: uuid.UUID | None,
    current: WeatherInfo | None,
    now: datetime | None = None,
) -> SuggestionPanel:
    """Dishes are claimed in order: this search, then weather, then for you."""
    now = now or datetime.now(UTC)
    p = to_profile(await get_user(session, user_id))
    orders = await _history(session, user_id)
    fav = await _favourites(session, orders)
    taste = _Taste(
        places={r.restaurant_id for r in fav.restaurants},
        dishes={d.name.lower() for d in fav.dishes},
    )
    taken = await _dismissed(session, user_id)  # dismissed dishes count as already used

    this_search = await _search_section(session, p, user_id, session_id, taste, taken)

    matched = await catalog.matching_dishes(session, p, catalog.SearchFilters(max_price=p.budget))
    infos, grouped = matched if matched else ({}, {})
    times = Counter(dish for o in orders for dish in {item["dish_id"] for item in o.items})
    cards = [_card(infos[rid], d, times[d.id]) for rid, ds in grouped.items() for d in ds]

    usual_places = await _usual_ratings(session, orders, taste.dishes)
    section = None
    if current is not None:
        window = mealtime.meal_window(local_time(now))
        # The strict rating rule holds here too: this is also an unprompted recommendation.
        eligible = [c for c in cards if not _worse_copy(c, infos, usual_places)]
        section = _weather_section(current, eligible, taste, window, taken)

    for_you = _for_you_section(
        cards, infos, orders, usual_places, taste, now,
        current.condition if current else None, taken,
    )  # fmt: skip
    return SuggestionPanel(this_search=this_search, for_you=for_you, weather=section)
