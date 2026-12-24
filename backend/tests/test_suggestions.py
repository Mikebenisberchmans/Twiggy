"""Suggestions: weekday/weekend preferences and the other options behind Genie's pick."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import update

from tests.conftest import find_dish
from tests.test_agent import Scripted, call
from tests.test_chat_api import chat
from twiggy.db import run_tx
from twiggy.models import Order
from twiggy.services.suggestions import base_name, day_type, latest_search

SATURDAY = datetime(2026, 12, 19, 8, tzinfo=UTC)
MONDAY = datetime(2026, 12, 21, 8, tzinfo=UTC)


async def order_at(u, dish_id: str, placed_at: datetime) -> str:
    r = await u.post("/api/cart/items", {"dish_id": dish_id})
    assert r.status_code == 200, r.text
    pv = (await u.post("/api/orders/preview")).json()
    r = await u.post("/api/orders", {"confirmation_id": pv["confirmation_id"]})
    assert r.status_code == 201, r.text
    order_id = r.json()["order_id"]
    await run_tx(
        lambda s: s.execute(update(Order).where(Order.id == order_id).values(placed_at=placed_at))
    )
    return order_id


def test_weekend_is_decided_in_local_time():
    assert day_type(datetime(2026, 12, 18, 18, 0, tzinfo=UTC)) == "weekday"  # Fri 23:30 IST
    assert day_type(datetime(2026, 12, 18, 19, 0, tzinfo=UTC)) == "weekend"  # Sat 00:30 IST
    assert day_type(datetime(2026, 12, 20, 19, 0, tzinfo=UTC)) == "weekday"  # Mon 00:30 IST


async def test_overall_splits_history_by_day_type(make_user):
    u = await make_user("nonveg", [], "Bengaluru", 100000)
    weekend = find_dish("Bengaluru", veg_type="nonveg")
    weekday = find_dish("Bengaluru", veg_type="veg")
    await order_at(u, weekend["id"], SATURDAY)
    await order_at(u, weekday["id"], MONDAY)

    sat = (await u.get("/api/suggestions/overall?day=weekend")).json()
    mon = (await u.get("/api/suggestions/overall?day=weekday")).json()
    assert [d["dish_id"] for d in sat["usuals"]] == [weekend["id"]]
    assert [d["dish_id"] for d in mon["usuals"]] == [weekday["id"]]
    assert sat["preferences"]["weekend"]["order_count"] == 1
    assert sat["preferences"]["weekday"]["order_count"] == 1
    ratings = [d["rating"] for d in sat["top_rated"]]
    assert ratings and ratings == sorted(ratings, reverse=True)


async def test_cancelled_orders_and_other_users_do_not_count(make_user):
    a, b = await make_user("nonveg", [], "Bengaluru", 100000), await make_user()
    order_id = await order_at(a, find_dish("Bengaluru")["id"], SATURDAY)
    assert (await a.post(f"/api/orders/{order_id}/cancel")).status_code == 200
    for u in (a, b):
        body = (await u.get("/api/suggestions/overall?day=weekend")).json()
        assert body["usuals"] == [] and body["preferences"]["weekend"]["order_count"] == 0


async def test_overall_obeys_diet_allergens_and_later_profile_changes(make_user):
    u = await make_user("veg", [], "Bengaluru", 100000)
    d = find_dish("Bengaluru", veg_type="veg", allergens=lambda a: "dairy" in a)
    await order_at(u, d["id"], SATURDAY)
    r = await u.http.patch("/api/me", headers=u.headers, json={"allergens": ["dairy"]})
    assert r.status_code == 200
    body = (await u.get("/api/suggestions/overall?day=weekend")).json()
    cards = body["usuals"] + body["top_rated"]
    assert cards and d["id"] not in [c["dish_id"] for c in cards]
    for c in cards:
        menu = (await u.get(f"/api/restaurants/{c['restaurant_id']}/menu")).json()
        safe = next(x for x in menu["dishes"] if x["id"] == c["dish_id"])
        assert safe["veg_type"] == "veg" and "dairy" not in safe["allergens"]


async def test_query_tab_lists_the_options_genie_did_not_pick(app, make_user):
    # Chennai: the dataset has no open Bengaluru dish actually named biryani.
    u = await make_user("nonveg", [], "Chennai", 100000)
    hits = await u.tool("search_restaurants", {"query": "biryani"})
    pick = hits["restaurants"][0]["matching_dishes"][0]
    llm = Scripted(
        call("search_restaurants", query="biryani", limit=1, dishes_per_restaurant=1),
        call("add_to_cart", dish_id=pick["id"]),
        "Added one biryani.",
        "Anything else?",
    )
    sid = (await chat(u, app, llm, "biryani please"))[0]["session_id"]
    await chat(u, app, llm, "thanks", sid)  # a turn without a search keeps the list

    body = (await u.get(f"/api/suggestions/query?session_id={sid}")).json()
    assert body["query_text"] == "biryani please"
    assert body["picked"] == [pick["name"]]
    [group] = body["groups"]
    assert group["total_matches"] > 1 and len(group["dishes"]) > 1  # beyond the model's limit=1
    assert pick["id"] not in [d["dish_id"] for d in group["dishes"]]
    assert all("biryani" in d["name"].lower() for d in group["dishes"])


async def test_query_tab_is_private_and_empty_without_a_search(app, make_user):
    a, b = await make_user(), await make_user()
    sid = (await chat(a, app, Scripted("hello"), "hi"))[0]["session_id"]
    body = (await a.get(f"/api/suggestions/query?session_id={sid}")).json()
    assert body == {"key": None, "query_text": None, "picked": [], "groups": []}
    assert (await b.get(f"/api/suggestions/query?session_id={sid}")).status_code == 404
    assert (await a.get(f"/api/suggestions/query?session_id={uuid.uuid4()}")).status_code == 404


def _turn(text, *calls):
    out = [{"role": "user", "content": text}]
    for i, (name, args, result) in enumerate(calls):
        cid = f"{text}-{i}"
        fn = {"name": name, "arguments": json.dumps(args)}
        out.append({"role": "assistant", "tool_calls": [{"id": cid, "function": fn}]})
        out.append({"role": "tool", "tool_call_id": cid, "content": result})
    return out


def test_latest_search_parsing():
    truncated = '{"restaurants":[{"id":"R0..."[truncated]'
    history = _turn(
        "biryani under 300",
        ("search_restaurants", {"query": "biryani"}, truncated),
        ("get_menu", {"restaurant_id": "R001"}, "{}"),
        ("search_restaurants", {"query": "x"}, '{"error":{"code":"BAD"}}'),
        ("add_to_cart", {"dish_id": "D0001"}, "{}"),
        ("preview_order", {"max_total": 300, "junk_dish_ids": []}, "{}"),
    ) + _turn("swap it", ("add_to_cart", {"dish_id": "D0001", "quantity": 0, "mode": "set"}, "{}"),
              ("add_to_cart", {"dish_id": "D0002"}, "{}"))  # fmt: skip
    found = latest_search(history)
    assert found is not None and found.turn == 0 and found.max_total == 300
    assert found.calls == [("search_restaurants", {"query": "biryani"})]
    assert found.picked == ["D0002"]
    assert latest_search(_turn("hi")) is None


async def test_favourites_need_more_than_two_orders_and_drive_cross_recommendations(make_user):
    u = await make_user("nonveg", [], "Chennai", 100000)
    biryani = find_dish("Chennai", name=lambda n: "Chicken Biryani" in n)
    for _ in range(2):
        await order_at(u, biryani["id"], MONDAY)
    assert (await u.get("/api/me/favourites")).json() == {"restaurants": [], "dishes": []}

    await order_at(u, biryani["id"], SATURDAY)  # third order: now a favourite
    fav = (await u.get("/api/me/favourites")).json()
    assert [r["restaurant_id"] for r in fav["restaurants"]] == [biryani["restaurant_id"]]
    assert [d["name"] for d in fav["dishes"]] == [base_name(biryani["name"])]

    body = (await u.get("/api/suggestions/overall")).json()
    cross = body["from_favourites"]
    same_place = [c for c in cross if c["restaurant_id"] == biryani["restaurant_id"]]
    elsewhere = [c for c in cross if c["restaurant_id"] != biryani["restaurant_id"]]
    assert len(same_place) == 1 and len(elsewhere) == 1
    assert base_name(same_place[0]["name"]) != base_name(biryani["name"])
    assert base_name(elsewhere[0]["name"]) == base_name(biryani["name"])
    assert all(c["reason"] for c in cross)
    top = {c["dish_id"] for c in body["top_rated"]}
    assert not top & {c["dish_id"] for c in cross}


def test_portion_sizes_are_one_dish_but_recipes_are_not():
    assert base_name("Chicken Biryani (Large)") == base_name("Chicken Biryani (Combo)")
    assert base_name("Veg Thali (Coastal) (Combo)") == "Veg Thali (Coastal)"
