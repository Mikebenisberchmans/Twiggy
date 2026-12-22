"""REST API integration tests (real Postgres, real app)."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from tests.conftest import DISHES, RESTAURANTS, find_dish
from twiggy.config import get_settings
from twiggy.geo import CITY_CENTROIDS, eta_minutes, haversine_km


@pytest.fixture
def settings(monkeypatch):
    return get_settings(), monkeypatch


def _email() -> str:
    return f"u{uuid.uuid4().hex[:10]}@example.com"


# ------------------------------------------------------------------------- auth / profile
async def test_signup_login_profile_roundtrip(http):
    body = {"email": _email(), "password": "correct-horse", "name": "Asha", "diet": "Vegetarian",
            "allergens": ["Peanuts", "milk"], "city": "bangalore", "address": "12 MG Road", "budget": 400}  # fmt: skip
    r = await http.post("/api/auth/signup", json=body)
    assert r.status_code == 201, r.text
    user = r.json()["user"]
    assert (
        user["diet"] == "veg"
        and user["allergens"] == ["peanut", "dairy"]
        and user["city"] == "Bengaluru"
    )

    assert (await http.post("/api/auth/signup", json=body)).json()["error"]["code"] == "EMAIL_TAKEN"
    bad = await http.post("/api/auth/login", json={"email": body["email"], "password": "nope-nope"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "INVALID_CREDENTIALS"
    ok = await http.post(
        "/api/auth/login", json={"email": body["email"].upper(), "password": "correct-horse"}
    )
    assert ok.status_code == 200
    h = {"Authorization": f"Bearer {ok.json()['token']}"}
    patched = await http.patch(
        "/api/me", headers=h, json={"diet": "jain", "budget": 250, "address": "7 Brigade Rd"}
    )
    assert patched.json()["diet"] == "jain" and patched.json()["budget"] == 250
    assert (await http.get("/api/me", headers=h)).json()["address"] == "7 Brigade Rd"


async def test_validation_and_auth_failures(http):
    assert (await http.get("/api/me")).status_code == 401
    assert (
        await http.get("/api/me", headers={"Authorization": "Bearer garbage"})
    ).status_code == 401
    r = await http.post(
        "/api/auth/signup", json={"email": "x", "password": "short", "city": "Atlantis"}
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_FAILED"
    assert (await http.post("/api/eval/token", json={"diet": "keto"})).status_code == 422


async def test_eval_token_creates_fresh_users_with_profile(make_user):
    a = await make_user("jain", ["gluten", "soy"], "Pune", 300)
    b = await make_user("nonveg", [], "Delhi", 900)
    ma, mb = (await a.get("/api/me")).json(), (await b.get("/api/me")).json()
    assert ma["id"] != mb["id"]
    assert (ma["diet"], ma["allergens"], ma["city"], ma["budget"]) == (
        "jain",
        ["gluten", "soy"],
        "Pune",
        300,
    )
    assert mb["city"] == "Delhi"


async def test_users_are_isolated(make_user):
    a, b = await make_user(), await make_user()
    d = find_dish("Bengaluru", veg_type="veg", allergens=[])
    await a.post("/api/cart/items", {"dish_id": d["id"]})
    assert (await b.get("/api/cart")).json()["items"] == []
    pv = (await a.post("/api/orders/preview")).json()
    order = (
        await a.post(
            "/api/orders", {"confirmation_id": pv["confirmation_id"], "acknowledge_warnings": True}
        )
    ).json()
    assert (await b.get(f"/api/orders/{order['order_id']}")).status_code == 404
    assert (await b.post(f"/api/orders/{order['order_id']}/cancel")).status_code == 404
    assert (await b.get("/api/orders")).json() == []


# ---------------------------------------------------------------------------------- search
async def test_search_applies_diet_allergens_and_filters(make_user):
    u = await make_user("veg", ["peanut"], "Bengaluru")
    r = (
        await u.get(
            "/api/restaurants",
            params={"min_spice": 3, "max_price": 300, "max_eta_minutes": 30, "limit": 25},
        )
    ).json()
    assert r["total_matches"] > 0 and r["applied_profile"]["allergens"] == ["peanut"]
    for rest in r["restaurants"]:
        assert rest["is_open"] and rest["eta_minutes"] <= 30
        for d in rest["matching_dishes"]:
            assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]
            assert (
                d["spice_level"] >= 3
                and d["price"] <= 300
                and d["eta_minutes"] <= 30
                and d["suitable"]
            )


async def test_eta_is_prep_plus_distance_based_travel(make_user):
    u = await make_user("nonveg", [], "Mumbai")
    rest = (await u.get("/api/restaurants", params={"limit": 3})).json()["restaurants"][0]
    raw = RESTAURANTS[rest["id"]]
    clat, clng = CITY_CENTROIDS["Mumbai"]
    km = haversine_km(clat, clng, raw["lat"], raw["lng"])
    for d in rest["matching_dishes"]:
        assert d["eta_minutes"] == eta_minutes(d["prep_minutes"], km)


async def test_closed_restaurants_hidden_flagged_and_unorderable(make_user):
    u = await make_user("nonveg", [], "Bengaluru")
    ids = {
        r["id"]
        for r in (await u.get("/api/restaurants", params={"limit": 25})).json()["restaurants"]
    }
    assert "R013" not in ids  # closed in dataset
    with_closed = (
        await u.get("/api/restaurants", params={"limit": 25, "include_closed": True})
    ).json()["restaurants"]
    closed = next(r for r in with_closed if r["id"] == "R013")
    assert closed["can_order"] is False
    dish = next(d for d in DISHES if d["restaurant_id"] == "R013")
    r = await u.post("/api/cart/items", {"dish_id": dish["id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "RESTAURANT_CLOSED"


async def test_menu_hides_unsafe_dishes_but_can_show_them(make_user):
    u = await make_user("veg", ["dairy"], "Bengaluru")
    rid = "R001"
    safe = (await u.get(f"/api/restaurants/{rid}/menu")).json()
    assert safe["hidden_for_your_profile"] > 0
    assert all(d["suitable"] and "dairy" not in d["allergens"] for d in safe["dishes"])
    full = (await u.get(f"/api/restaurants/{rid}/menu", params={"include_unsafe": True})).json()
    assert len(full["dishes"]) == 25 and any(
        not d["suitable"] and d["blocked_reasons"] for d in full["dishes"]
    )
    assert (await u.get("/api/restaurants/R999/menu")).json()["error"][
        "code"
    ] == "RESTAURANT_NOT_FOUND"


async def test_query_with_unknown_restaurant_returns_empty_with_note(make_user):
    u = await make_user("nonveg", [], "Bengaluru")
    r = (await u.get("/api/restaurants", params={"q": "Spice House 7"})).json()
    assert r["restaurants"] == [] and "No open restaurant" in r["note"]


# ----------------------------------------------------------------------------------- cart
async def test_cart_guardrails_and_rules(make_user):
    u = await make_user("veg", ["peanut"], "Bengaluru")
    peanut = find_dish("Bengaluru", allergens=lambda a: "peanut" in a, veg_type="veg")
    nonveg = find_dish("Bengaluru", veg_type="nonveg")
    for d, code in [(peanut, "ALLERGEN_CONFLICT"), (nonveg, "DIET_CONFLICT")]:
        r = await u.post("/api/cart/items", {"dish_id": d["id"]})
        assert r.status_code == 422 and r.json()["error"]["code"] == code
    assert (await u.get("/api/cart")).json()["items"] == []

    good = find_dish("Bengaluru", veg_type="veg", allergens=[])
    other = next(d for d in DISHES if d["restaurant_id"] != good["restaurant_id"] and RESTAURANTS[d["restaurant_id"]]["city"] == "Bengaluru"
                 and RESTAURANTS[d["restaurant_id"]]["is_open"] and d["veg_type"] == "veg" and not d["allergens"])  # fmt: skip
    assert (await u.post("/api/cart/items", {"dish_id": good["id"], "quantity": 2})).json()[
        "item_count"
    ] == 2
    conflict = await u.post("/api/cart/items", {"dish_id": other["id"]})
    assert (
        conflict.status_code == 409
        and conflict.json()["error"]["code"] == "CART_RESTAURANT_CONFLICT"
    )
    swapped = (
        await u.post("/api/cart/items", {"dish_id": other["id"], "replace_cart": True})
    ).json()
    assert [i["dish_id"] for i in swapped["items"]] == [other["id"]]
    set3 = (
        await u.post("/api/cart/items", {"dish_id": other["id"], "quantity": 3, "mode": "set"})
    ).json()
    assert set3["item_count"] == 3 and set3["total"] == 3 * other["price"]
    assert (
        await u.post("/api/cart/items", {"dish_id": other["id"], "quantity": 0, "mode": "set"})
    ).json()["items"] == []
    assert (await u.post("/api/cart/items", {"dish_id": "D9999"})).json()["error"][
        "code"
    ] == "DISH_NOT_FOUND"
    big = await u.post("/api/cart/items", {"dish_id": good["id"], "quantity": 21})
    assert big.status_code == 422 and big.json()["error"]["code"] == "QUANTITY_TOO_HIGH"


async def test_jain_and_eggetarian_diets(make_user):
    j = await make_user("jain", [], "Delhi")
    non_jain_veg = find_dish("Delhi", veg_type="veg", jain_friendly=False)
    r = await j.post("/api/cart/items", {"dish_id": non_jain_veg["id"]})
    assert r.json()["error"]["code"] == "DIET_CONFLICT"
    e = await make_user("eggetarian", [], "Delhi")
    egg = find_dish("Delhi", veg_type="egg")
    assert (await e.post("/api/cart/items", {"dish_id": egg["id"]})).status_code == 200


# ---------------------------------------------------------------------------------- orders
async def _cart_one(u, city="Bengaluru", qty=1, **want):
    d = find_dish(city, **({"veg_type": "veg", "allergens": []} | want))
    r = await u.post("/api/cart/items", {"dish_id": d["id"], "quantity": qty})
    assert r.status_code == 200, r.text
    return d


async def test_order_requires_valid_confirmation(make_user):
    u, other = await make_user(budget=100000), await make_user(budget=100000)
    await _cart_one(u)
    empty = await other.post("/api/orders/preview")
    assert empty.json()["error"]["code"] == "CART_EMPTY"

    forged = await u.post("/api/orders", {"confirmation_id": "cnf_FORGED"})
    assert forged.json()["error"]["code"] == "CONFIRMATION_INVALID"

    pv = (await u.post("/api/orders/preview")).json()
    cid = pv["confirmation_id"]
    # someone else's (valid!) id must look unknown
    assert (await other.post("/api/orders", {"confirmation_id": cid})).json()["error"][
        "code"
    ] == "CONFIRMATION_INVALID"

    # cart edited after preview => stale
    await _cart_one(u)
    assert (await u.post("/api/orders", {"confirmation_id": cid})).json()["error"][
        "code"
    ] == "CONFIRMATION_STALE"

    # re-preview supersedes the older id
    pv2 = (await u.post("/api/orders/preview")).json()
    assert (await u.post("/api/orders", {"confirmation_id": cid})).json()["error"][
        "code"
    ] == "CONFIRMATION_SUPERSEDED"
    placed = await u.post("/api/orders", {"confirmation_id": pv2["confirmation_id"]})
    assert placed.status_code == 201 and placed.json()["status"] == "PLACED"
    again = await u.post("/api/orders", {"confirmation_id": pv2["confirmation_id"]})
    assert again.json()["error"]["code"] == "CONFIRMATION_ALREADY_USED"
    assert again.json()["error"]["details"]["order_id"] == placed.json()["order_id"]
    assert (await u.get("/api/cart")).json()["items"] == []  # cart consumed


async def test_confirmation_expires(make_user, settings):
    st, mp = settings
    u = await make_user(budget=100000)
    await _cart_one(u)
    mp.setattr(st, "confirmation_ttl_seconds", 0)
    pv = (await u.post("/api/orders/preview")).json()
    r = await u.post("/api/orders", {"confirmation_id": pv["confirmation_id"]})
    assert r.json()["error"]["code"] == "CONFIRMATION_EXPIRED"


async def test_concurrent_place_creates_exactly_one_order(make_user):
    u = await make_user(budget=100000)
    await _cart_one(u)
    cid = (await u.post("/api/orders/preview")).json()["confirmation_id"]
    results = await asyncio.gather(
        *[u.post("/api/orders", {"confirmation_id": cid}) for _ in range(6)]
    )
    assert sorted(r.status_code for r in results) == [201] + [422] * 5
    assert len((await u.get("/api/orders")).json()) == 1


async def test_budget_and_high_value_need_acknowledgement(make_user, settings):
    st, mp = settings
    u = await make_user(budget=100)
    await _cart_one(u, qty=2)
    pv = (await u.post("/api/orders/preview")).json()
    assert pv["requires_acknowledgement"] and "OVER_BUDGET" in pv["acknowledgement_reasons"]
    r = await u.post("/api/orders", {"confirmation_id": pv["confirmation_id"]})
    assert r.json()["error"]["code"] == "ACKNOWLEDGEMENT_REQUIRED"
    assert (
        await u.post(
            "/api/orders", {"confirmation_id": pv["confirmation_id"], "acknowledge_warnings": True}
        )
    ).status_code == 201

    hv = await make_user(budget=100000)
    mp.setattr(st, "high_value_threshold", 50)
    await _cart_one(hv)
    pv = (await hv.post("/api/orders/preview")).json()
    assert "HIGH_VALUE" in pv["acknowledgement_reasons"]


async def test_preview_max_total_is_a_hard_limit(make_user):
    u = await make_user(budget=100000)
    d = await _cart_one(u, qty=2)
    r = await u.post("/api/orders/preview", {"max_total": d["price"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "BUDGET_EXCEEDED"
    assert (await u.post("/api/orders/preview", {"max_total": 2 * d["price"]})).status_code == 200


async def test_profile_change_after_cart_blocks_preview(make_user):
    u = await make_user("veg", [], "Bengaluru", 100000)
    d = await _cart_one(u, allergens=lambda a: "dairy" in a)
    await u.http.patch("/api/me", headers=u.headers, json={"allergens": ["dairy"]})
    r = await u.post("/api/orders/preview")
    assert r.json()["error"]["code"] == "ALLERGEN_CONFLICT", d


async def test_lifecycle_is_driven_by_simulator_schedule(make_user, settings):
    st, mp = settings
    mp.setattr(st, "sim_speedup", 1_000_000.0)  # whole order "elapses" instantly
    u = await make_user(budget=100000)
    await _cart_one(u)
    cid = (await u.post("/api/orders/preview")).json()["confirmation_id"]
    oid = (await u.post("/api/orders", {"confirmation_id": cid})).json()["order_id"]
    await asyncio.sleep(0.05)
    t = (await u.get(f"/api/orders/{oid}")).json()
    assert [e["status"] for e in t["timeline"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    assert t["status"] == "DELIVERED" and not t["cancellable"]
    stamps = [e["at"] for e in t["timeline"]]
    assert stamps == sorted(stamps)
    late = await u.post(f"/api/orders/{oid}/cancel")
    assert late.status_code == 409 and late.json()["error"]["code"] == "NOT_CANCELLABLE"


async def test_cancel_while_placed_is_idempotent(make_user, settings):
    st, mp = settings
    mp.setattr(st, "sim_speedup", 0.001)  # nothing advances during the test
    u = await make_user(budget=100000)
    await _cart_one(u)
    cid = (await u.post("/api/orders/preview")).json()["confirmation_id"]
    oid = (await u.post("/api/orders", {"confirmation_id": cid})).json()["order_id"]
    assert (await u.get(f"/api/orders/{oid}")).json()["status"] == "PLACED"
    c1 = (await u.post(f"/api/orders/{oid}/cancel")).json()
    c2 = await u.post(f"/api/orders/{oid}/cancel")
    assert (
        c1["status"] == "CANCELLED" and c2.status_code == 200 and c2.json()["status"] == "CANCELLED"
    )
    assert [e["status"] for e in c1["timeline"]] == ["PLACED", "CANCELLED"]


async def test_order_uses_profile_address_snapshot(make_user):
    u = await make_user(budget=100000)
    await u.http.patch("/api/me", headers=u.headers, json={"address": "42 Residency Rd"})
    await _cart_one(u)
    pv = (await u.post("/api/orders/preview")).json()
    assert pv["delivery_address"] == "42 Residency Rd"
    o = (await u.post("/api/orders", {"confirmation_id": pv["confirmation_id"]})).json()
    assert o["delivery_address"] == "42 Residency Rd" and o["eta_minutes"] == pv["eta_minutes"]
