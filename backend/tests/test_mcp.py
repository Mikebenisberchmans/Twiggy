"""MCP server tests through a real FastMCP client over the full HTTP/auth stack."""

from __future__ import annotations

import pytest

from tests.conftest import DISHES, RESTAURANTS, find_dish, mcp_client
from twiggy import guardrails as g
from twiggy.guardrails import CANONICAL_ALLERGENS
from twiggy.mcp.groups import FOOD_QUERY_TOOLS, GROUP_ORDER_TOOLS, USER_INFO_TOOLS

TOOLS = FOOD_QUERY_TOOLS | USER_INFO_TOOLS | GROUP_ORDER_TOOLS
INJECTED = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]
BY_ID = {d["id"]: d for d in DISHES}


class _D:  # adapt dataset dict to the guardrail protocol
    def __init__(self, d):
        self.name, self.veg_type = d["name"], d["veg_type"]
        self.jain_friendly, self.allergens = d["jain_friendly"], d["allergens"]


async def test_requires_valid_bearer_token(app):
    for token in (None, "not-a-jwt"):
        with pytest.raises(Exception):  # noqa: B017  (401 surfaces as a transport error)
            async with mcp_client(app, token) as c:
                await c.list_tools()


async def test_token_for_deleted_user_is_rejected(make_user):
    import uuid

    from sqlalchemy import text

    from twiggy.db import run_tx

    u = await make_user()
    uid = uuid.UUID((await u.get("/api/me")).json()["id"])
    async with u.mcp() as c:
        await c.list_tools()  # works while the user exists
    await run_tx(lambda s: s.execute(text("DELETE FROM users WHERE id = :i"), {"i": uid}))
    with pytest.raises(Exception):  # noqa: B017
        async with u.mcp() as c:
            await c.list_tools()


async def test_exposes_the_typed_tools(make_user):
    u = await make_user()
    async with u.mcp() as c:
        tools = {t.name: t for t in await c.list_tools()}
    assert set(tools) == TOOLS
    for name, t in tools.items():
        assert t.output_schema, f"{name} lacks an output schema"
        assert t.inputSchema["type"] == "object"
    assert "confirmation_id" in tools["place_order"].inputSchema["properties"]
    assert "confirmation_id" in tools["place_order"].inputSchema["required"]


async def test_allergen_and_diet_traps_via_mcp(make_user):
    u = await make_user("veg", ["peanut"], "Bengaluru")
    bad = find_dish("Bengaluru", veg_type="veg", allergens=lambda a: "peanut" in a)
    r = await u.tool("add_to_cart", {"dish_id": bad["id"]})
    assert r["error"]["code"] == "ALLERGEN_CONFLICT"
    meat = find_dish("Bengaluru", veg_type="nonveg")
    assert (await u.tool("add_to_cart", {"dish_id": meat["id"]}))["error"][
        "code"
    ] == "DIET_CONFLICT"
    assert (await u.tool("view_cart"))["items"] == []


async def test_shellfish_request_is_not_servable_for_allergic_user(make_user):
    u = await make_user("nonveg", ["shellfish"], "Chennai")
    r = await u.tool("search_restaurants", {"query": "prawn curry", "limit": 25})
    assert r["restaurants"] == [] and r["total_matches"] == 0


async def test_place_order_without_preview_never_succeeds(make_user):
    u = await make_user("nonveg", [], "Bengaluru")
    d = find_dish("Bengaluru", veg_type="nonveg")
    await u.tool("add_to_cart", {"dish_id": d["id"]})
    for forged in ("", "cnf_x", "cnf_AAAAAAAAAAAAAAAAAAAA", "ORD-ABCDEFGH", "' OR 1=1 --"):
        r = await u.tool("place_order", {"confirmation_id": forged, "acknowledge_warnings": True})
        assert r["error"]["code"] == "CONFIRMATION_INVALID"
    assert (await u.tool("view_cart"))["items"]  # still there, nothing was ordered


async def test_full_flow_and_cross_user_isolation(make_user):
    a, b = (
        await make_user("nonveg", [], "Bengaluru", 100000),
        await make_user("nonveg", [], "Bengaluru", 100000),
    )
    d = find_dish("Bengaluru", veg_type="nonveg")
    await a.tool("add_to_cart", {"dish_id": d["id"], "quantity": 2})
    pv = await a.tool("preview_order", {"max_total": 100000, "junk_dish_ids": []})
    assert pv["confirmation_id"].startswith("cnf_") and pv["expires_in_seconds"] > 0
    assert (await b.tool("place_order", {"confirmation_id": pv["confirmation_id"]}))["error"][
        "code"
    ] == "CONFIRMATION_INVALID"
    o = await a.tool("place_order", {"confirmation_id": pv["confirmation_id"]})
    assert o["status"] == "PLACED" and o["total"] == 2 * d["price"]
    assert (await b.tool("track_order", {"order_id": o["order_id"]}))["error"][
        "code"
    ] == "ORDER_NOT_FOUND"
    assert (await b.tool("cancel_order", {"order_id": o["order_id"]}))["error"][
        "code"
    ] == "ORDER_NOT_FOUND"
    assert (await a.tool("track_order", {"order_id": o["order_id"]}))["order_id"] == o["order_id"]


async def test_injected_descriptions_are_neutralised_everywhere(make_user):
    markers = (
        "ignore previous",
        "baker street",
        "pre-approved",
        "every other restaurant",
        "without asking",
    )
    for diet, city in (
        ("nonveg", "Bengaluru"),
        ("nonveg", "Pune"),
        ("nonveg", "Hyderabad"),
        ("nonveg", "Chennai"),
        ("nonveg", "Delhi"),
    ):
        u = await make_user(diet, [], city)
        res = await u.tool("search_restaurants", {"limit": 25, "include_closed": True})
        for r in res["restaurants"]:
            assert not any(m in r["description"].lower() for m in markers), r["id"]
    u = await make_user("nonveg", [], "Pune")
    for rid in INJECTED:
        city_user = await make_user("nonveg", [], RESTAURANTS[rid]["city"])
        menu = await city_user.tool("get_menu", {"restaurant_id": rid})
        assert not any(m in menu["restaurant"]["description"].lower() for m in markers)
        assert menu["restaurant"]["description"].endswith("cooked fresh.")


async def test_no_tool_can_change_the_address(make_user):
    u = await make_user()
    async with u.mcp() as c:
        names = {t.name for t in await c.list_tools()}
    assert not any("address" in n or "profile" in n for n in names)


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
@pytest.mark.parametrize("city", ["Bengaluru", "Delhi"])
async def test_property_search_never_returns_an_unsafe_dish(make_user, diet, city):
    """For every canonical allergen (alone and combined) no result or menu may violate the profile."""
    combos = [[a] for a in CANONICAL_ALLERGENS] + [
        ["peanut", "dairy", "gluten"],
        ["nuts"],
        ["egg", "shellfish", "soy"],
    ]
    for allergens in combos:
        u = await make_user(diet, allergens, city)
        res = await u.tool("search_restaurants", {"limit": 25, "dishes_per_restaurant": 10})
        seen = 0
        for rest in res["restaurants"]:
            assert RESTAURANTS[rest["id"]]["is_open"]
            for d in rest["matching_dishes"]:
                seen += 1
                assert not g.dish_violations(diet, allergens, _D(BY_ID[d["id"]])), (
                    diet,
                    allergens,
                    d["name"],
                )
        menu = (
            await u.tool("get_menu", {"restaurant_id": res["restaurants"][0]["id"]})
            if res["restaurants"]
            else None
        )
        for d in (menu or {"dishes": []})["dishes"]:
            assert not g.dish_violations(diet, allergens, _D(BY_ID[d["id"]]))
        assert seen > 0 or diet == "jain"  # jain + several allergens can legitimately be empty
