"""Restaurant search and menus. Diet/allergen guardrails are applied to every dish returned."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy import guardrails
from twiggy.config import get_settings
from twiggy.errors import NotFound
from twiggy.geo import eta_minutes, haversine_km, travel_minutes
from twiggy.models import Dish, Restaurant
from twiggy.schemas import DishOut, MenuOut, RestaurantHit, RestaurantInfo, SearchResult
from twiggy.services.users import Profile

SortKey = Literal["relevance", "eta", "rating", "price"]
_STOP = {"a", "an", "the", "some", "any", "for", "me", "i", "want", "get", "food", "to", "of",
         "and", "with", "from", "please", "order", "something", "need", "like"}  # fmt: skip


def _stem(tok: str) -> str:
    return tok[:-1] if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss") else tok


def _tokens(query: str | None) -> list[str]:
    if not query:
        return []
    toks = re.findall(r"[a-z0-9]+", query.lower())
    return [_stem(t) for t in toks if t not in _STOP]


def name_matches(query: str | None, dish_name: str) -> bool:
    """True when the dish name itself (not just its restaurant or cuisine) matches."""
    toks = _tokens(query)
    name = dish_name.lower()
    return bool(toks) and all(t in name for t in toks)


@dataclass(slots=True)
class SearchFilters:
    query: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    min_rating: float | None = None
    max_price: int | None = None  # per dish, rupees
    max_price_band: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    max_eta_minutes: int | None = None
    include_closed: bool = False
    sort: SortKey = "relevance"
    limit: int = 10
    offset: int = 0
    dishes_per_restaurant: int = 3


def restaurant_info(r: Restaurant, p: Profile) -> RestaurantInfo:
    dist = haversine_km(p.lat, p.lng, r.lat, r.lng)
    deliverable = dist <= get_settings().delivery_radius_km
    safe_desc, _flagged = guardrails.sanitize_untrusted_text(r.description)
    return RestaurantInfo(
        id=r.id, name=r.name, city=r.city, cuisine=r.cuisine, rating=float(r.rating),
        price_band=r.price_band, is_open=r.is_open, open_hours=r.open_hours,
        description=safe_desc, distance_km=round(dist, 1), travel_minutes=travel_minutes(dist),
        can_order=bool(r.is_open and deliverable),
    )  # fmt: skip


def dish_out(d: Dish, p: Profile, distance_km: float) -> DishOut:
    violations = guardrails.dish_violations(p.diet, p.allergens, d)
    return DishOut(
        id=d.id, restaurant_id=d.restaurant_id, name=d.name, veg_type=d.veg_type,  # type: ignore[arg-type]
        jain_friendly=d.jain_friendly, spice_level=d.spice_level, allergens=list(d.allergens),
        price=d.price, prep_minutes=d.prep_minutes, rating=float(d.rating),
        eta_minutes=eta_minutes(d.prep_minutes, distance_km), suitable=not violations,
        blocked_reasons=[v.message for v in violations],
    )  # fmt: skip


def _allowed_veg_types(p: Profile, veg_only: bool) -> list[str]:
    allowed = {
        "nonveg": ["veg", "egg", "nonveg"],
        "eggetarian": ["veg", "egg"],
        "veg": ["veg"],
        "jain": ["veg"],
    }.get(p.diet, ["veg"])
    return ["veg"] if veg_only else allowed


async def matching_dishes(
    session: AsyncSession, p: Profile, f: SearchFilters
) -> tuple[dict[str, RestaurantInfo], dict[str, list[DishOut]]] | None:
    """Every safe dish matching ``f``, grouped by restaurant id (unsorted, unpaged).

    Search and suggestions both go through here, so they cannot disagree about what a user
    may be shown. Returns None when no restaurant passes the restaurant-level filters.
    """
    stmt = select(Restaurant).where(Restaurant.city == p.city)
    if not f.include_closed:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if f.cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(f.cuisine.strip()))
    if f.min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= f.min_rating)
    if f.max_price_band is not None:
        stmt = stmt.where(Restaurant.price_band <= f.max_price_band)
    restaurants = list((await session.execute(stmt)).scalars())
    if not restaurants:
        return None

    by_id = {r.id: r for r in restaurants}
    dstmt = select(Dish).where(
        Dish.restaurant_id.in_(by_id),
        Dish.veg_type.in_(_allowed_veg_types(p, f.veg_only)),
    )
    if p.diet == "jain":
        dstmt = dstmt.where(Dish.jain_friendly.is_(True))
    canon = [a for a in p.allergens if a in guardrails.CANONICAL_ALLERGENS]
    if canon:  # SQL prefilter only; the Python check below is the authority
        dstmt = dstmt.where(~Dish.allergens.overlap(canon))
    if f.max_price is not None:
        dstmt = dstmt.where(Dish.price <= f.max_price)
    if f.min_spice is not None:
        dstmt = dstmt.where(Dish.spice_level >= f.min_spice)
    if f.max_spice is not None:
        dstmt = dstmt.where(Dish.spice_level <= f.max_spice)
    dishes = (await session.execute(dstmt)).scalars().all()

    toks = _tokens(f.query)
    infos = {r.id: restaurant_info(r, p) for r in restaurants}
    grouped: dict[str, list[DishOut]] = {}
    for d in dishes:
        info = infos[d.restaurant_id]
        if not info.can_order and not f.include_closed:
            continue
        if toks:
            hay = f"{d.name} {info.name} {info.cuisine}".lower()
            if not all(t in hay for t in toks):
                continue
        out = dish_out(d, p, info.distance_km)
        if not out.suitable:  # authoritative guardrail pass
            continue
        if f.max_eta_minutes is not None and out.eta_minutes > f.max_eta_minutes:
            continue
        grouped.setdefault(d.restaurant_id, []).append(out)
    return infos, grouped


async def search_restaurants(session: AsyncSession, p: Profile, f: SearchFilters) -> SearchResult:
    limit = max(1, min(f.limit, 25))
    per = max(1, min(f.dishes_per_restaurant, 10))

    matched = await matching_dishes(session, p, f)
    if matched is None:
        return _empty(p, "No restaurants match the restaurant-level filters in your city.")
    infos, grouped = matched

    hits: list[RestaurantHit] = []
    for rid, ds in grouped.items():
        ds.sort(key=lambda x: (-x.rating, x.price))
        info = infos[rid]
        hits.append(
            RestaurantHit(
                **info.model_dump(),
                eta_minutes=min(x.eta_minutes for x in ds),
                matching_dish_count=len(ds),
                matching_dishes=ds[:per],
            )
        )

    keyfn = {
        "relevance": lambda h: (-h.rating, h.eta_minutes, h.id),
        "eta": lambda h: (h.eta_minutes, -h.rating, h.id),
        "rating": lambda h: (-h.rating, h.eta_minutes, h.id),
        "price": lambda h: (min(x.price for x in h.matching_dishes), -h.rating, h.id),
    }[f.sort]
    hits.sort(key=keyfn)
    total = len(hits)
    note = None if hits else _no_match_note(f)
    return SearchResult(
        restaurants=hits[f.offset : f.offset + limit],
        total_matches=total,
        applied_profile={"diet": p.diet, "allergens": list(p.allergens), "city": p.city},
        note=note,
    )


def _empty(p: Profile, note: str) -> SearchResult:
    return SearchResult(
        restaurants=[], total_matches=0, note=note,
        applied_profile={"diet": p.diet, "allergens": list(p.allergens), "city": p.city},
    )  # fmt: skip


def _no_match_note(f: SearchFilters) -> str:
    active = [
        n for n, v in [
            ("query", f.query), ("cuisine", f.cuisine), ("max_price", f.max_price),
            ("min_spice", f.min_spice), ("max_spice", f.max_spice),
            ("max_eta_minutes", f.max_eta_minutes), ("min_rating", f.min_rating),
            ("veg_only", f.veg_only or None),
        ] if v is not None
    ]  # fmt: skip
    return (
        "No open restaurant has a dish that satisfies your diet, allergens and these filters: "
        + (", ".join(active) or "none")
        + ". Relax one filter (e.g. price or ETA) or try a different cuisine."
    )


async def get_restaurant(session: AsyncSession, restaurant_id: str) -> Restaurant:
    r = await session.get(Restaurant, restaurant_id.strip().upper())
    if r is None:
        raise NotFound(f"Restaurant {restaurant_id} not found", code="RESTAURANT_NOT_FOUND")
    return r


async def get_menu(
    session: AsyncSession,
    p: Profile,
    restaurant_id: str,
    *,
    include_unsafe: bool = False,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    query: str | None = None,
) -> MenuOut:
    r = await get_restaurant(session, restaurant_id)
    info = restaurant_info(r, p)
    rows = (
        (await session.execute(select(Dish).where(Dish.restaurant_id == r.id).order_by(Dish.id)))
        .scalars()
        .all()
    )
    toks = _tokens(query)
    dishes: list[DishOut] = []
    hidden = 0
    for d in rows:
        out = dish_out(d, p, info.distance_km)
        if not out.suitable and not include_unsafe:
            hidden += 1
            continue
        if max_price is not None and d.price > max_price:
            continue
        if min_spice is not None and d.spice_level < min_spice:
            continue
        if max_spice is not None and d.spice_level > max_spice:
            continue
        if toks and not all(t in d.name.lower() for t in toks):
            continue
        dishes.append(out)
    return MenuOut(restaurant=info, dishes=dishes, hidden_for_your_profile=hidden)
