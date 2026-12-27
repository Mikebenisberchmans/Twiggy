"""REST endpoints. Thin adapters: parse -> call a service inside run_tx -> serialise."""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from twiggy.api.deps import SlidingWindowLimiter, UserId, client_ip
from twiggy.config import get_settings
from twiggy.db import run_tx
from twiggy.errors import NotFound
from twiggy.schemas import (
    Analytics,
    AnalyticsPeriod,
    AuthOut,
    CartOut,
    DayType,
    DismissedOut,
    EvalTokenIn,
    Favourites,
    LoginIn,
    MenuOut,
    OrderOut,
    OverallSuggestions,
    PreviewOut,
    ProfileOut,
    ProfileUpdate,
    QuerySuggestions,
    SearchResult,
    SignupIn,
    SuggestionPanel,
)
from twiggy.security import create_token
from twiggy.services import analytics, catalog, orders, suggestions, weather
from twiggy.services import cart as cart_svc
from twiggy.services import users as users_svc

router = APIRouter(prefix="/api")


# ----------------------------------------------------------------------------- auth/profile
@router.post("/auth/signup", response_model=AuthOut, status_code=201, tags=["auth"])
async def signup(body: SignupIn) -> AuthOut:
    user = await run_tx(lambda s: users_svc.signup(s, body))
    return AuthOut(token=create_token(user.id), user=users_svc.profile_out(user))


@router.post("/auth/login", response_model=AuthOut, tags=["auth"])
async def login(body: LoginIn) -> AuthOut:
    user = await run_tx(lambda s: users_svc.login(s, body))
    return AuthOut(token=create_token(user.id), user=users_svc.profile_out(user))


@router.get("/me", response_model=ProfileOut, tags=["auth"])
async def me(uid: UserId) -> ProfileOut:
    async def op(s):
        return users_svc.profile_out(await users_svc.get_user(s, uid))

    return await run_tx(op)


@router.patch("/me", response_model=ProfileOut, tags=["auth"])
async def update_me(uid: UserId, body: ProfileUpdate) -> ProfileOut:
    async def op(s):
        return users_svc.profile_out(await users_svc.update_profile(s, uid, body))

    return await run_tx(op)


@router.get("/me/favourites", response_model=Favourites, tags=["auth"])
async def my_favourites(uid: UserId) -> Favourites:
    """Learned from order history; see services/suggestions.py."""
    return await run_tx(lambda s: suggestions.favourites(s, uid))


@router.get("/analytics", response_model=Analytics, tags=["analytics"])
async def my_analytics(uid: UserId, period: AnalyticsPeriod = "month") -> Analytics:
    """The caller's own spending and habits; see services/analytics.py."""
    return await run_tx(lambda s: analytics.build(s, uid, period))


_eval_limiter: SlidingWindowLimiter | None = None


class EvalTokenOut(BaseModel):
    token: str


@router.post("/eval/token", response_model=EvalTokenOut, tags=["eval"])
async def eval_token(body: EvalTokenIn, request: Request) -> EvalTokenOut:
    """Create a fresh user with this profile; the token works for REST, /mcp and Genie."""
    global _eval_limiter
    s = get_settings()
    if not s.eval_token_enabled:
        raise NotFound("Not found")
    if _eval_limiter is None:
        _eval_limiter = SlidingWindowLimiter(s.eval_token_rate_per_minute)
    _eval_limiter.check(client_ip(request))
    user = await run_tx(lambda sess: users_svc.create_eval_user(sess, body))
    return EvalTokenOut(token=create_token(user.id, ttl_minutes=s.eval_token_ttl_minutes))


# ---------------------------------------------------------------------------------- catalog
@router.get("/restaurants", response_model=SearchResult, tags=["catalog"])
async def search_restaurants(
    uid: UserId,
    q: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    min_rating: Annotated[float | None, Query(ge=0, le=5)] = None,
    max_price: Annotated[int | None, Query(ge=1)] = None,
    max_price_band: Annotated[int | None, Query(ge=1, le=4)] = None,
    min_spice: Annotated[int | None, Query(ge=0, le=5)] = None,
    max_spice: Annotated[int | None, Query(ge=0, le=5)] = None,
    max_eta_minutes: Annotated[int | None, Query(ge=1)] = None,
    include_closed: bool = False,
    sort: Literal["relevance", "eta", "rating", "price"] = "relevance",
    limit: Annotated[int, Query(ge=1, le=25)] = 10,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SearchResult:
    f = catalog.SearchFilters(
        query=q, cuisine=cuisine, veg_only=veg_only, min_rating=min_rating, max_price=max_price,
        max_price_band=max_price_band, min_spice=min_spice, max_spice=max_spice,
        max_eta_minutes=max_eta_minutes, include_closed=include_closed, sort=sort,
        limit=limit, offset=offset,
    )  # fmt: skip

    async def op(s):
        user = await users_svc.get_user(s, uid)
        return await catalog.search_restaurants(s, users_svc.to_profile(user), f)

    return await run_tx(op)


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuOut, tags=["catalog"])
async def menu(
    uid: UserId, restaurant_id: str, include_unsafe: bool = False, q: str | None = None,
    max_price: int | None = None, min_spice: int | None = None, max_spice: int | None = None,
) -> MenuOut:  # fmt: skip
    async def op(s):
        user = await users_svc.get_user(s, uid)
        return await catalog.get_menu(
            s, users_svc.to_profile(user), restaurant_id, include_unsafe=include_unsafe,
            query=q, max_price=max_price, min_spice=min_spice, max_spice=max_spice,
        )  # fmt: skip

    return await run_tx(op)


# ------------------------------------------------------------------------------ suggestions
@router.get("/suggestions", response_model=SuggestionPanel, tags=["suggestions"])
async def suggestion_panel(uid: UserId, session_id: uuid.UUID | None = None) -> SuggestionPanel:
    """This search, For the weather and For you, deduplicated against each other."""
    city = (await run_tx(lambda s: users_svc.get_user(s, uid))).city
    # Fetched between transactions: a slow weather API must not hold a DB connection.
    current = await weather.current(city)
    return await run_tx(lambda s: suggestions.panel(s, uid, session_id, current))


class DismissIn(BaseModel):
    dish_id: str = Field(min_length=1, max_length=40)


@router.post("/suggestions/dismissals", response_model=DismissedOut, tags=["suggestions"])
async def dismiss_suggestion(uid: UserId, body: DismissIn) -> DismissedOut:
    """ "Not interested". Repeating it is harmless."""
    return await run_tx(lambda s: suggestions.dismiss(s, uid, body.dish_id))


@router.get("/suggestions/overall", response_model=OverallSuggestions, tags=["suggestions"])
async def overall_suggestions(uid: UserId, day: DayType | None = None) -> OverallSuggestions:
    return await run_tx(lambda s: suggestions.overall(s, uid, day))


@router.get("/suggestions/query", response_model=QuerySuggestions, tags=["suggestions"])
async def query_suggestions(uid: UserId, session_id: uuid.UUID) -> QuerySuggestions:
    """Other options for the latest search in one of the caller's chats."""
    return await run_tx(lambda s: suggestions.for_chat(s, uid, session_id))


# ------------------------------------------------------------------------------------ bucket
class CartAddIn(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=0, le=100)
    mode: Literal["add", "set"] = "add"
    replace_cart: bool = False


@router.get("/cart", response_model=CartOut, tags=["bucket"])
async def get_cart(uid: UserId) -> CartOut:
    return await run_tx(lambda s: cart_svc.view_cart(s, uid))


@router.post("/cart/items", response_model=CartOut, tags=["bucket"])
async def add_item(uid: UserId, body: CartAddIn) -> CartOut:
    return await run_tx(
        lambda s: cart_svc.add_to_cart(
            s, uid, body.dish_id, body.quantity, body.mode, body.replace_cart
        )
    )


@router.delete("/cart", response_model=CartOut, tags=["bucket"])
async def clear_cart(uid: UserId) -> CartOut:
    return await run_tx(lambda s: cart_svc.clear_cart(s, uid))


# ---------------------------------------------------------------------------------- orders
class PreviewIn(BaseModel):
    max_total: int | None = Field(default=None, ge=1)
    junk_dish_ids: list[str] = Field(default_factory=list, max_length=40)


class PlaceIn(BaseModel):
    confirmation_id: str
    acknowledge_warnings: bool = False


@router.post("/orders/preview", response_model=PreviewOut, tags=["orders"])
async def preview(uid: UserId, body: PreviewIn | None = None) -> PreviewOut:
    mt = body.max_total if body else None
    junk_ids = body.junk_dish_ids if body else []
    return await run_tx(lambda s: orders.preview_order(s, uid, mt, junk_ids))


@router.post("/orders", response_model=OrderOut, status_code=201, tags=["orders"])
async def place(uid: UserId, body: PlaceIn) -> OrderOut:
    return await run_tx(
        lambda s: orders.place_order(s, uid, body.confirmation_id, body.acknowledge_warnings)
    )


@router.get("/orders", response_model=list[OrderOut], tags=["orders"])
async def list_orders(
    uid: UserId, limit: Annotated[int, Query(ge=1, le=50)] = 20
) -> list[OrderOut]:
    return await run_tx(lambda s: orders.list_orders(s, uid, limit))


@router.get("/orders/{order_id}", response_model=OrderOut, tags=["orders"])
async def get_order(uid: UserId, order_id: str) -> OrderOut:
    return await run_tx(lambda s: orders.track_order(s, uid, order_id))


@router.post("/orders/{order_id}/cancel", response_model=OrderOut, tags=["orders"])
async def cancel(uid: UserId, order_id: str) -> OrderOut:
    return await run_tx(lambda s: orders.cancel_order(s, uid, order_id))


@router.get("/orders/{order_id}/stream", tags=["orders"])
async def stream_order(uid: UserId, order_id: str, request: Request) -> StreamingResponse:
    """Server-Sent Events: pushes the order whenever its status changes, until it is final."""
    await run_tx(lambda s: orders.track_order(s, uid, order_id))  # 404/ownership check up front

    async def gen():
        last: str | None = None
        idle = 0
        while not await request.is_disconnected():
            order = await run_tx(lambda s: orders.track_order(s, uid, order_id))
            if order.status != last:
                last, idle = order.status, 0
                yield f"event: order\ndata: {order.model_dump_json()}\n\n"
            else:
                idle += 1
                if idle % 15 == 0:
                    yield ": keep-alive\n\n"
            if order.status in {"DELIVERED", "CANCELLED"}:
                return
            await asyncio.sleep(1.0)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )  # fmt: skip
