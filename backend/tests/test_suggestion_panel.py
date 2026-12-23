"""The three-section panel: weather and meal rules, cross-recommendations, dedupe, dismissals."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import httpx
import pytest

from tests.conftest import DISHES, RESTAURANTS, find_dish
from tests.test_agent import Scripted, call
from tests.test_chat_api import chat
from tests.test_suggestions import MONDAY, order_at
from twiggy.db import run_tx
from twiggy.geo import CITIES, CITY_CENTROIDS
from twiggy.schemas import RestaurantInfo, SuggestedDish
from twiggy.security import decode_token
from twiggy.services import mealtime, suggestions, weather
from twiggy.services.suggestions import base_name, dish_key

LATE_NIGHT = datetime(2026, 12, 21, 16, 30, tzinfo=UTC)  # Monday 22:00 IST


def set_weather(monkeypatch, temp: float, code: int = 0, rain: float = 0.0) -> list[dict]:
    calls: list[dict] = []

    async def fake(url, params, seconds):
        calls.append(params)
        return {"current": {"temperature_2m": temp, "weather_code": code, "precipitation": rain}}

    weather.clear_cache()
    monkeypatch.setattr(weather, "_get_json", fake)
    return calls


def cards(body: dict) -> list[dict]:
    sections = (body["this_search"], body["weather"], body["for_you"])
    return [d for s in sections if s for d in s["dishes"]]


def assert_compact_and_unique(body: dict) -> None:
    for section in (body["this_search"], body["weather"], body["for_you"]):
        assert section is None or len(section["dishes"]) <= 3
    keys = [dish_key(d["restaurant_id"], d["name"]) for d in cards(body)]
    assert len(keys) == len(set(keys))
    assert all(d["reason"] for d in cards(body))


# ------------------------------------------------------------------------------ weather
@pytest.mark.parametrize(
    ("temp", "code", "rain", "expected"),
    [
        (32.0, 0, 0, "hot"),
        (31.9, 0, 0, "pleasant"),
        (24.1, 0, 0, "pleasant"),
        (24.0, 0, 0, "chilly"),
        (28.0, 61, 0, "rainy"),  # by weather code
        (28.0, 0, 0.2, "rainy"),  # by precipitation
        (20.0, 95, 0, "rainy"),
        (33.0, 61, 1.0, "hot"),  # heat is checked first
    ],
)
def test_classification(temp, code, rain, expected):
    assert weather.classify(temp, code, rain) == expected


async def test_weather_is_cached_for_30_minutes_per_city(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(weather.time, "monotonic", lambda: clock[0])
    calls = set_weather(monkeypatch, 35)

    first = await weather.current("Delhi")
    assert first is not None
    assert (first.condition, first.theme, first.temp_c) == ("hot", "amber", 35.0)
    clock[0] += 29 * 60
    assert await weather.current("Delhi") == first and len(calls) == 1
    await weather.current("Pune")  # another city has its own entry and coordinates
    assert len(calls) == 2 and calls[1]["latitude"] == CITY_CENTROIDS["Pune"][0]
    clock[0] += 2 * 60
    await weather.current("Delhi")
    assert len(calls) == 3


async def test_every_city_has_weather(monkeypatch):
    calls = set_weather(monkeypatch, 28)
    for city in CITIES:
        info = await weather.current(city)
        assert info is not None and info.city == city
    assert len(calls) == len(CITIES)


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("slow"),
        httpx.HTTPStatusError(
            "500", request=httpx.Request("GET", "http://x"), response=httpx.Response(500)
        ),
        ValueError("not JSON"),
        {},
        {"current": None},
        {"current": {"temperature_2m": None, "weather_code": 0, "precipitation": 0}},
    ],
)
async def test_weather_failure_hides_only_that_section(monkeypatch, make_user, failure):
    async def broken(*args):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(weather, "_get_json", broken)
    u = await make_user("nonveg", [], "Delhi", 100000)
    r = await u.get("/api/suggestions")
    assert r.status_code == 200, r.text
    assert r.json()["weather"] is None and r.json()["for_you"]["dishes"]


# -------------------------------------------------------------------------- dish rules
def test_rainy_chilly_and_pleasant_spice_bands():
    for condition in ("rainy", "chilly"):
        assert weather.dish_fit(condition, "Kadai Paneer", 2) is None
        assert weather.dish_fit(condition, "Kadai Paneer", 3) is not None
    fits = [weather.dish_fit("pleasant", "Kadai Paneer", n) is not None for n in range(6)]
    assert fits == [False, True, True, False, False, False]


def test_hot_weather_prefers_whole_word_cooling_dishes():
    for name in ("Rasmalai", "Fruit Custard (Large)", "Mango Lassi", "Ice Cream", "Fresh Juice"):
        assert weather.dish_fit("hot", name, 1).tier == 0, name
    # "rice" contains "ice" but is only a no-spice fallback, and only at spice 0.
    assert weather.dish_fit("hot", "Jeera Rice", 0).tier == 1
    assert weather.dish_fit("hot", "Lemon Rice", 1) is None
    for warm in ("Gulab Jamun", "Chocolate Brownie", "Brownie with Ice Cream"):
        assert weather.dish_fit("hot", warm, 0) is None, warm


async def test_hot_section_lists_cooling_dishes_before_plain_ones(monkeypatch, make_user):
    set_weather(monkeypatch, 36)
    u = await make_user("veg", [], "Delhi", 100000)
    body = (await u.get("/api/suggestions")).json()
    picks = body["weather"]["dishes"]
    assert body["weather"]["info"]["theme"] == "amber" and picks
    assert picks[0]["reason"] == "Hot outside · cool pick"
    tiers = [weather.dish_fit("hot", d["name"], d["spice_level"]).tier for d in picks]
    assert tiers == sorted(tiers)


def test_breakfast_is_a_mismatch_late_at_night():
    window = mealtime.meal_window(suggestions.local_time(LATE_NIGHT))
    assert window == "late_night"
    assert mealtime.meal_fit("Masala Dosa", window) == -1
    assert mealtime.meal_fit("Idli Sambar", window) == -1
    assert mealtime.meal_fit("Veg Dum Biryani", window) == 1
    assert mealtime.meal_fit("Vada Pav", "snack") == 1  # not caught by the "vada" rule
    assert mealtime.meal_fit("Something New", window) == 0


def test_every_catalog_dish_has_a_meal_rule():
    unmatched = {base_name(d["name"]) for d in DISHES if not mealtime.meal_fit(d["name"], "lunch")}
    assert not unmatched


async def test_late_night_for_you_does_not_lead_with_breakfast(make_user):
    for city in CITIES:
        u = await make_user("veg", [], city, 100000)
        uid = decode_token(u.token)
        body = await run_tx(
            lambda s, uid=uid: suggestions.panel(s, uid, None, None, now=LATE_NIGHT)
        )
        fits = [mealtime.meal_fit(d.name, "late_night") for d in body.for_you.dishes]
        assert fits and all(f >= 0 for f in fits), city


# -------------------------------------------------------------------- better elsewhere
def _place(rid: str, rating: float) -> RestaurantInfo:
    return RestaurantInfo(
        id=rid, name=rid, city="Delhi", cuisine="x", rating=rating, price_band=1, is_open=True,
        open_hours="", description="", distance_km=1, travel_minutes=3, can_order=True,
    )  # fmt: skip


def _dish(rid: str, name: str = "Paneer Biryani") -> SuggestedDish:
    return SuggestedDish(
        dish_id=f"{rid}-{name}", name=name, restaurant_id=rid, restaurant_name=rid, cuisine="x",
        veg_type="veg", spice_level=3, price=100, rating=4.9, eta_minutes=20,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("usual", "candidate", "shown"),
    [
        (4.3, 4.5, True),
        (4.4, 4.6, True),  # 4.4 + 0.2 > 4.6 in floating point
        (4.1, 4.3, True),
        (4.3, 4.8, True),
        (4.3, 4.4, False),
        (4.3, 4.3, False),
        (4.3, 3.9, False),
    ],
)
def test_better_elsewhere_needs_two_tenths_of_a_star(usual, candidate, shown):
    section = suggestions._for_you_section(
        [_dish("OLD"), _dish("NEW")],
        {"OLD": _place("OLD", usual), "NEW": _place("NEW", candidate)},
        [],
        {"paneer biryani": ({"OLD"}, usual)},
        suggestions._Taste(places={"OLD"}, dishes={"paneer biryani"}),
        LATE_NIGHT,
        None,
        set(),
    )
    ids = [d.restaurant_id for d in section.dishes]
    assert "OLD" in ids and ("NEW" in ids) is shown  # no fallback for a lower-rated kitchen
    if shown:
        reason = next(d.reason for d in section.dishes if d.restaurant_id == "NEW")
        assert reason == f"Kitchen rated {candidate:.1f}, your usual is {usual:.1f}"


async def test_cross_recommendations_from_real_history(make_user):
    u = await make_user("nonveg", [], "Chennai", 100000)
    liked = find_dish("Chennai", name=lambda n: "Chicken Biryani" in n)
    for _ in range(3):
        await order_at(u, liked["id"], MONDAY)
    usual = RESTAURANTS[liked["restaurant_id"]]["rating"]
    body = (await u.get("/api/suggestions")).json()
    assert_compact_and_unique(body)
    for d in body["for_you"]["dishes"]:
        same = base_name(d["name"]).lower() == base_name(liked["name"]).lower()
        if same and d["restaurant_id"] != liked["restaurant_id"]:
            assert round(RESTAURANTS[d["restaurant_id"]]["rating"] * 10) >= round(usual * 10) + 2


async def test_weather_section_never_offers_a_favourite_from_a_weaker_kitchen(
    monkeypatch, make_user
):
    set_weather(monkeypatch, 20)
    u = await make_user("nonveg", [], "Chennai", 100000)
    # Order the favourite from the best kitchen that has it: no other can beat it by 0.2.
    ids = {r["id"] for r in RESTAURANTS.values() if r["city"] == "Chennai" and r["is_open"]}
    options = [
        d for d in DISHES
        if d["restaurant_id"] in ids and "Chicken Biryani" in d["name"] and d["spice_level"] >= 3
    ]  # fmt: skip
    liked = max(options, key=lambda d: RESTAURANTS[d["restaurant_id"]]["rating"])
    for _ in range(3):
        await order_at(u, liked["id"], MONDAY)
    body = (await u.get("/api/suggestions")).json()
    assert body["weather"]["dishes"]
    for d in cards(body):
        if base_name(d["name"]) == base_name(liked["name"]):
            assert d["restaurant_id"] == liked["restaurant_id"]


# ------------------------------------------------------------- sections and dismissals
@pytest.mark.parametrize("temp", [36, 28, 20])
async def test_three_sections_share_no_dish_and_stay_compact(app, monkeypatch, make_user, temp):
    set_weather(monkeypatch, temp)
    u = await make_user("nonveg", [], "Chennai", 100000)
    hits = await u.tool("search_restaurants", {"query": "biryani"})
    pick = hits["restaurants"][0]["matching_dishes"][0]
    llm = Scripted(
        call("search_restaurants", query="biryani"),
        call("add_to_cart", dish_id=pick["id"]),
        "Added one.",
    )
    sid = (await chat(u, app, llm, "biryani please"))[0]["session_id"]

    body = (await u.get(f"/api/suggestions?session_id={sid}")).json()
    assert_compact_and_unique(body)
    search = body["this_search"]
    assert search["query_text"] == "biryani please" and search["picked"] == [pick["name"]]
    assert len(search["dishes"]) >= 2
    assert all("biryani" in d["name"].lower() for d in search["dishes"])
    assert pick["id"] not in [d["dish_id"] for d in cards(body)]
    assert body["weather"]["dishes"] and body["for_you"]["dishes"]


async def test_no_search_or_a_foreign_chat_leaves_that_section_empty(app, make_user):
    a, b = await make_user(), await make_user()
    llm = Scripted(call("search_restaurants", query="paneer"), "Here.")
    sid = (await chat(a, app, llm, "paneer"))[0]["session_id"]
    for u, query in ((a, ""), (b, f"?session_id={sid}"), (a, f"?session_id={uuid.uuid4()}")):
        r = await u.get(f"/api/suggestions{query}")
        assert r.status_code == 200, r.text
        assert r.json()["this_search"] == {
            "key": None, "query_text": None, "picked": [], "dishes": []
        }  # fmt: skip
        assert r.json()["for_you"]["dishes"]


async def test_hard_filters_apply_to_every_section(monkeypatch, make_user):
    set_weather(monkeypatch, 20)
    u = await make_user("veg", ["dairy"], "Mumbai", 200)
    body = (await u.get("/api/suggestions")).json()
    by_id = {d["id"]: d for d in DISHES}
    assert cards(body)
    for c in cards(body):
        d = by_id[c["dish_id"]]
        assert d["veg_type"] == "veg" and "dairy" not in d["allergens"] and d["price"] <= 200
        assert RESTAURANTS[d["restaurant_id"]]["is_open"]


async def test_dismissed_dishes_stay_gone(monkeypatch, make_user):
    set_weather(monkeypatch, 20)
    u, other = await make_user("nonveg", [], "Delhi"), await make_user("nonveg", [], "Delhi")
    gone: set[tuple[str, str]] = set()
    for _ in range(3):  # keeps working as replacements are dismissed too
        body = (await u.get("/api/suggestions")).json()
        for section in ("weather", "for_you"):
            victim = body[section]["dishes"][0]
            for _ in range(2):  # repeating is harmless
                r = await u.post("/api/suggestions/dismissals", {"dish_id": victim["dish_id"]})
                assert r.status_code == 200, r.text
            gone.add(dish_key(victim["restaurant_id"], victim["name"]))
        body = (await u.get("/api/suggestions")).json()
        assert_compact_and_unique(body)
        assert not gone & {dish_key(d["restaurant_id"], d["name"]) for d in cards(body)}
    old = (await u.get("/api/suggestions/overall")).json()
    assert not gone & {dish_key(d["restaurant_id"], d["name"]) for d in old["top_rated"]}
    fresh = (await other.get("/api/suggestions")).json()
    assert gone & {dish_key(d["restaurant_id"], d["name"]) for d in cards(fresh)}


async def test_dismissal_needs_a_login_and_a_real_dish(http, make_user):
    u = await make_user()
    r = await u.post("/api/suggestions/dismissals", {"dish_id": "D-nope"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "DISH_NOT_FOUND"
    r = await http.post("/api/suggestions/dismissals", json={"dish_id": "D0001"})
    assert r.status_code == 401


async def test_weekday_dinner_usual_is_labelled(make_user):
    u = await make_user("veg", [], "Delhi", 100000)
    dish = find_dish("Delhi", veg_type="veg", name=lambda n: "Thali" in n or "Paneer" in n)
    await order_at(u, dish["id"], datetime(2026, 12, 14, 14, 30, tzinfo=UTC))  # 20:00
    uid = decode_token(u.token)
    body = await run_tx(
        lambda s: suggestions.panel(
            s, uid, None, None, now=datetime(2026, 12, 22, 14, 0, tzinfo=UTC)
        )
    )
    mine = next(d for d in body.for_you.dishes if d.dish_id == dish["id"])
    assert mine.reason == "Your weekday dinner usual"
