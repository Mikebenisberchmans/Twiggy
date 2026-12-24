"""Dashboard analytics: periods, totals, privacy and reorder availability."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import delete, update

from tests.conftest import find_dish
from tests.test_suggestions import order_at
from twiggy.db import run_tx
from twiggy.models import Dish, User
from twiggy.services import analytics
from twiggy.services.suggestions import base_name, local_time

# Thursday 2026-12-24, 15:00 IST. The week began on Monday the 21st.
NOW = datetime(2026, 12, 24, 9, 30, tzinfo=UTC)


def ist(month: int, day: int, hour: int = 13, minute: int = 0, year: int = 2026) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC) - timedelta(minutes=330)


def uid(u) -> uuid.UUID:
    return uuid.UUID(jwt.decode(u.token, options={"verify_signature": False})["sub"])


async def report(u, period="month", at=NOW):
    return await run_tx(lambda s: analytics.build(s, uid(u), period, at))


async def rich(make_user, **kw):
    return await make_user(kw.pop("diet", "nonveg"), [], "Bengaluru", kw.pop("budget", 100000))


@pytest.mark.parametrize(
    ("period", "start", "previous_start", "previous_end"),
    [
        ("week", ist(12, 21, 0), ist(12, 14, 0), ist(12, 17, 15)),
        ("month", ist(12, 1, 0), ist(11, 1, 0), ist(11, 24, 15)),
        ("year", ist(1, 1, 0), ist(1, 1, 0, year=2025), ist(12, 24, 15, year=2025)),
    ],
)
def test_periods_are_calendar_periods_in_ist(period, start, previous_start, previous_end):
    got = analytics.period_bounds(period, local_time(NOW))
    assert got == (start, previous_start, previous_end)


def test_a_shorter_previous_month_ends_where_this_one_starts():
    start, _, previous_end = analytics.period_bounds("month", local_time(ist(3, 31)))
    assert previous_end == start
    assert analytics.period_bounds("overall", local_time(NOW)) is None


async def test_no_orders(make_user):
    u = await rich(make_user)
    for period in ("week", "month", "year", "overall"):
        a = await report(u, period)
        assert not a.has_orders
        assert a.summary.spend == a.summary.orders == a.summary.average_order == 0
        assert a.trend == a.dishes == a.restaurants == a.cuisines == a.insights == []
        assert a.habits.average_spice is None


async def test_each_filter_counts_its_own_orders(make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru")
    for at in (ist(12, 22), ist(12, 2), ist(3, 5), ist(6, 1, year=2025)):
        await order_at(u, d["id"], at)

    got = {p: await report(u, p) for p in ("week", "month", "year", "overall")}
    assert {p: a.summary.orders for p, a in got.items()} == {
        "week": 1, "month": 2, "year": 3, "overall": 4,
    }  # fmt: skip
    for a in got.values():
        assert a.summary.spend == a.summary.orders * d["price"]
        assert sum(t.spend for t in a.trend) == a.summary.spend
    assert [t.label for t in got["week"].trend] == ["Mon", "Tue", "Wed", "Thu"]
    assert len(got["month"].trend) == 24
    assert len(got["year"].trend) == 12
    assert len(got["overall"].trend) == 19  # Jun 2025 to Dec 2026
    assert got["overall"].previous is None


async def test_week_boundary_is_midnight_ist(make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru")
    await order_at(u, d["id"], ist(12, 21, 0, 0))  # Monday 00:00, still Sunday in UTC
    await order_at(u, d["id"], ist(12, 20, 23, 59))
    assert (await report(u, "week")).summary.orders == 1


async def test_compares_with_the_same_stretch_of_the_previous_period(make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru")
    await order_at(u, d["id"], ist(12, 22))
    await order_at(u, d["id"], ist(11, 10))
    await order_at(u, d["id"], ist(11, 28))  # later in November than "today" is in December
    a = await report(u, "month")
    assert a.previous and a.previous.orders == 1
    assert "about the same" in a.insights[0]


async def test_future_and_cancelled_orders_are_not_spend(make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru")
    order_id = await order_at(u, d["id"], ist(12, 22))
    assert (await u.post(f"/api/orders/{order_id}/cancel")).status_code == 200
    await order_at(u, d["id"], NOW + timedelta(days=1))
    a = await report(u)
    assert a.has_orders
    assert (a.summary.orders, a.summary.spend, a.summary.cancelled) == (0, 0, 1)
    assert a.dishes == [] and a.trend == []


async def test_one_user_never_sees_another(make_user):
    a, b = await rich(make_user), await rich(make_user)
    await order_at(a, find_dish("Bengaluru")["id"], ist(12, 22))
    other = await report(b, "overall")
    assert not other.has_orders and other.summary.spend == 0 and other.dishes == []


async def test_habits_rankings_and_insights(make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru", veg_type="nonveg")
    for at in (ist(12, 19, 20), ist(12, 22, 20), ist(12, 23, 20)):  # Saturday, Tuesday, Wednesday
        await order_at(u, d["id"], at)
    a = await report(u)
    assert {m.window: m.orders for m in a.habits.meal_times}["dinner"] == 3
    assert (a.habits.weekday_orders, a.habits.weekend_orders) == (2, 1)
    assert (a.habits.nonveg_portions, a.habits.veg_portions) == (3, 0)
    assert a.habits.average_spice == d["spice_level"]
    assert a.restaurants[0].orders == 3 and a.restaurants[0].restaurant_id == d["restaurant_id"]
    assert a.cuisines[0].orders == 3
    assert (a.dishes[0].dish_id, a.dishes[0].quantity, a.dishes[0].orders) == (d["id"], 3, 3)
    assert a.dishes[0].unavailable_reason is None
    assert any("dinner" in line for line in a.insights)
    assert any("3 orders" in line for line in a.insights)


async def test_portion_sizes_are_one_dish(make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru", name=lambda n: base_name(n) != n)
    await order_at(u, d["id"], ist(12, 22))
    a = await report(u)
    assert a.dishes[0].name == base_name(d["name"])

    # A second size of the same dish at the same kitchen, ordered later, wins the reorder id.
    twin = f"T{uuid.uuid4().hex[:8].upper()}"
    values = {k: d[k] for k in d if k not in ("id", "name")}
    name = f"{base_name(d['name'])} (Large)" if "(Large)" not in d["name"] else base_name(d["name"])

    async def add(s):
        s.add(Dish(id=twin, name=name, **values))

    await run_tx(add)
    try:
        await order_at(u, twin, ist(12, 23))
        a = await report(u)
        assert [(x.dish_id, x.quantity, x.orders) for x in a.dishes] == [(twin, 2, 2)]
    finally:  # other tests compare every dish with the dataset
        await run_tx(lambda s: s.execute(delete(Dish).where(Dish.id == twin)))


async def test_reorder_is_blocked_by_a_new_allergy(make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru", allergens=lambda a: "dairy" in a)
    await order_at(u, d["id"], ist(12, 22))

    await run_tx(
        lambda s: s.execute(update(User).where(User.id == uid(u)).values(allergens=["dairy"]))
    )
    a = await report(u)
    assert "dairy" in a.dishes[0].unavailable_reason.lower()
    r = await u.post("/api/cart/items", {"dish_id": d["id"]})
    assert r.status_code == 422  # the cart agrees


async def test_over_budget_comes_from_the_order_not_todays_budget(make_user):
    d = find_dish("Bengaluru")
    u = await rich(make_user, budget=1)
    await u.post("/api/cart/items", {"dish_id": d["id"]})
    pv = (await u.post("/api/orders/preview")).json()
    r = await u.post(
        "/api/orders",
        {"confirmation_id": pv["confirmation_id"], "acknowledge_warnings": True},
    )
    assert r.status_code == 201, r.text
    await run_tx(lambda s: s.execute(update(User).where(User.id == uid(u)).values(budget=100000)))
    assert (await report(u, at=None)).over_budget_orders == 1


async def test_junk_matches_the_cart(make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru")
    await u.post("/api/cart/items", {"dish_id": d["id"], "quantity": 2})
    pv = (await u.post("/api/orders/preview", {"junk_dish_ids": [d["id"]]})).json()
    r = await u.post("/api/orders", {"confirmation_id": pv["confirmation_id"]})
    assert r.status_code == 201, r.text
    a = await report(u, at=None)
    cart = (await u.get("/api/cart")).json()
    assert a.junk.period_portions == 2
    assert a.junk.usage.model_dump() == cart["junk"]


async def test_more_orders_than_the_history_caps_are_all_counted(make_user):
    """The order list stops at 50; "overall" must not."""
    u = await rich(make_user)
    d = find_dish("Bengaluru")
    for _ in range(52):
        await order_at(u, d["id"], ist(12, 2))
    assert (await report(u, "overall")).summary.orders == 52


async def test_endpoint(http, make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru")
    await order_at(u, d["id"], datetime.now(UTC) - timedelta(seconds=1))
    r = await u.get("/api/analytics")
    assert r.status_code == 200, r.text
    assert r.json()["period"] == "month" and r.json()["summary"]["orders"] == 1
    for period in ("week", "year", "overall"):
        assert (await u.get(f"/api/analytics?period={period}")).json()["period"] == period
    assert (await u.get("/api/analytics?period=decade")).status_code == 422
    assert (await http.get("/api/analytics")).status_code == 401


async def test_long_history_is_charted_by_year(make_user):
    u = await rich(make_user)
    d = find_dish("Bengaluru")
    await order_at(u, d["id"], ist(1, 5, year=2023))
    await order_at(u, d["id"], ist(12, 2))
    a = await report(u, "overall")
    assert [t.label for t in a.trend] == ["2023", "2024", "2025", "2026"]
    assert [t.orders for t in a.trend] == [1, 0, 0, 1]
