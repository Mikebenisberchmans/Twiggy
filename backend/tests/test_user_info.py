"""user_info tools, the two tool groups, request routing and the settings confirmation gate."""

from __future__ import annotations

import pytest

from tests.conftest import RESTAURANTS, find_dish
from tests.test_agent import Scripted, call, last_tool_json, run
from tests.test_chat_api import chat
from twiggy.agent.gate import GateState
from twiggy.agent.genie import system_prompt
from twiggy.agent.llm import LLMError, LLMResult, ToolCall, Usage
from twiggy.agent.scope import CLASSIFIER_PROMPT, classify
from twiggy.mcp.groups import (
    FOOD_QUERY,
    FOOD_QUERY_TOOLS,
    GROUP_ORDER,
    GROUP_ORDER_TOOLS,
    USER_INFO,
    USER_INFO_TOOLS,
    tools_for,
)


class Spy(Scripted):
    """Also records what the agent was given on each step."""

    def __init__(self, *steps, scope="ACCOUNT"):
        super().__init__(*steps, scope=scope)
        self.offered: list[set[str]] = []
        self.prompts: list[str] = []

    async def complete(self, messages, tools, on_text=None):
        if messages[0]["content"] != CLASSIFIER_PROMPT:
            self.offered.append({t["function"]["name"] for t in tools})
            self.prompts.append(messages[0]["content"])
        return await super().complete(messages, tools, on_text)


async def me(u) -> dict:
    return (await u.get("/api/me")).json()


# -------------------------------------------------------------------------------- groups
async def test_every_tool_is_tagged_with_exactly_its_group(make_user):
    u = await make_user()
    async with u.mcp() as c:
        tools = await c.list_tools()
    tagged = {t.name: set(t.meta["fastmcp"]["tags"]) for t in tools}
    assert {n for n, tags in tagged.items() if tags == {FOOD_QUERY}} == FOOD_QUERY_TOOLS
    assert {n for n, tags in tagged.items() if tags == {USER_INFO}} == USER_INFO_TOOLS
    assert {n for n, tags in tagged.items() if tags == {GROUP_ORDER}} == GROUP_ORDER_TOOLS
    for t in tools:  # nothing can write the delivery location directly
        assert not {"address", "lat", "lng", "user_id"} & set(t.inputSchema["properties"])


def test_each_route_gets_only_its_own_tools_and_guide():
    assert tools_for("food") == FOOD_QUERY_TOOLS
    assert tools_for("account") == USER_INFO_TOOLS
    assert tools_for("group") == FOOD_QUERY_TOOLS | GROUP_ORDER_TOOLS
    assert tools_for("both") == FOOD_QUERY_TOOLS | USER_INFO_TOOLS | GROUP_ORDER_TOOLS
    food, account, both = (system_prompt(r, "p") for r in ("food", "account", "both"))
    assert "HOW TO ORDER FOOD" in food and "SAVED PREFERENCES" not in food
    assert "SAVED PREFERENCES" in account and "HOW TO ORDER FOOD" not in account
    assert "HOW TO ORDER FOOD" in both and "SAVED PREFERENCES" in both
    assert all("SECURITY" in p and "SCOPE" in p for p in (food, account, both))
    assert "GROUP ORDERS" in system_prompt("group", "p") and "GROUP ORDERS" not in food


@pytest.mark.parametrize(
    ("label", "route"),
    [
        ("FOOD", "food"),
        (" account.\n", "account"),
        ('"BOTH"', "both"),
        ("OUT", None),
        ("out.", None),
        ("IN", "both"),  # unreadable labels fail open
        ("I think FOOD", "both"),
        ("", "both"),
    ],
)
async def test_classifier_labels(label, route):
    assert await classify(Scripted(scope=label), [], "x", Usage()) == route


async def test_classifier_failure_fails_open():
    class Down:
        async def complete(self, *args):
            raise LLMError("down")

    assert await classify(Down(), [], "x", Usage()) == "both"


# ----------------------------------------------------------------------------- the tools
async def test_get_preferences(make_user):
    u = await make_user("veg", ["dairy"], "Pune", 700)
    got = await u.tool("get_preferences")
    assert (got["diet"], got["allergens"], got["city"], got["budget"]) == (
        "veg",
        ["dairy"],
        "Pune",
        700,
    )
    assert got["favourites"] == {"restaurants": [], "dishes": []}


async def test_safer_changes_apply_at_once_and_only_to_the_caller(make_user):
    u, other = await make_user("nonveg", [], "Delhi", 900), await make_user("nonveg", [], "Delhi")
    r = await u.tool(
        "update_preferences",
        {"diet": "veg", "add_allergens": ["Nuts"], "budget": 400, "name": "  Asha "},
    )
    assert r["pending"] == [] and r["pending_arguments"] is None
    now = await me(u)
    assert (now["diet"], now["budget"], now["name"]) == ("veg", 400, "Asha")
    assert now["allergens"] == ["peanut", "tree_nut"]
    assert (await me(other))["diet"] == "nonveg" and (await me(other))["allergens"] == []


@pytest.mark.parametrize(
    "args",
    [
        {"remove_allergens": ["peanut"]},
        {"diet": "nonveg"},
        {"diet": "eggetarian"},
        {"budget": 5000},
        {"city": "Mumbai"},
    ],
)
async def test_looser_changes_wait_for_confirmation(make_user, args):
    u = await make_user("veg", ["peanut"], "Delhi", 500)
    before = await me(u)
    r = await u.tool("update_preferences", args)
    assert r["applied"] == [] and len(r["pending"]) == 1
    assert await me(u) == before

    r = await u.tool("update_preferences", r["pending_arguments"] | {"confirm_relaxation": True})
    assert r["pending"] == [] and len(r["applied"]) == 1
    assert await me(u) != before


@pytest.mark.parametrize(("start", "target"), [("veg", "jain"), ("nonveg", "eggetarian")])
async def test_stricter_diets_do_not_ask(make_user, start, target):
    u = await make_user(start)
    r = await u.tool("update_preferences", {"diet": target})
    assert r["pending"] == [] and (await me(u))["diet"] == target


async def test_mixed_change_saves_the_safe_part_only(make_user):
    u = await make_user("veg", ["peanut"])
    r = await u.tool(
        "update_preferences", {"add_allergens": ["dairy"], "remove_allergens": ["peanut"]}
    )
    assert r["pending_arguments"] == {"remove_allergens": ["peanut"]}
    assert (await me(u))["allergens"] == ["peanut", "dairy"]


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({}, "NOTHING_TO_CHANGE"),
        ({"name": "   "}, "NOTHING_TO_CHANGE"),
        ({"add_allergens": ["milk"], "remove_allergens": ["dairy"]}, "VALIDATION_FAILED"),
        ({"city": "Kolkata"}, "CITY_NOT_SERVED"),
        ({"add_allergens": [f"x{i}" for i in range(20)]}, "VALIDATION_FAILED"),
    ],
)
async def test_bad_changes_are_refused_whole(make_user, args, code):
    u = await make_user("veg", ["peanut"])
    before = await me(u)
    r = await u.tool("update_preferences", args)
    assert r["error"]["code"] == code, r
    assert await me(u) == before


@pytest.mark.parametrize("args", [{"diet": "vegan"}, {"budget": 0}, {"budget": 10**7}])
async def test_schema_rejects_values_out_of_range(make_user, args):
    u = await make_user()
    before = await me(u)
    async with u.mcp() as c:
        with pytest.raises(Exception):  # noqa: B017
            await c.call_tool("update_preferences", args)
    assert await me(u) == before


async def test_no_op_and_unknown_values_are_explained(make_user):
    u = await make_user("veg", [], "Bengaluru", 500)
    r = await u.tool(
        "update_preferences",
        {"city": "bangalore", "budget": 500, "diet": "veg", "remove_allergens": ["soy"]},
    )
    assert r["applied"] == r["pending"] == []
    assert "soy was not one of your allergies" in r["notes"]
    r = await u.tool("update_preferences", {"add_allergens": ["mustard"]})
    assert any("not a tracked allergen" in n for n in r["notes"])
    assert (await me(u))["allergens"] == ["mustard"]


async def test_a_change_voids_the_open_preview_and_flags_the_cart(make_user):
    u = await make_user("veg", [], "Bengaluru", 100000)
    dish = find_dish("Bengaluru", veg_type="veg", allergens=lambda a: "dairy" in a)
    await u.tool("add_to_cart", {"dish_id": dish["id"]})
    pv = await u.tool("preview_order", {"junk_dish_ids": []})
    r = await u.tool("update_preferences", {"add_allergens": ["dairy"]})
    assert any("dairy" in n for n in r["notes"])
    placed = await u.tool("place_order", {"confirmation_id": pv["confirmation_id"]})
    assert placed["error"]["code"] == "CONFIRMATION_SUPERSEDED"
    assert (await u.tool("preview_order", {"junk_dish_ids": []}))["error"][
        "code"
    ] == "ALLERGEN_CONFLICT"


async def test_moving_city_clears_the_address_and_blocks_the_old_cart(make_user):
    u = await make_user("veg", [], "Bengaluru", 100000)
    await u.tool("add_to_cart", {"dish_id": find_dish("Bengaluru", veg_type="veg")["id"]})
    pv = await u.tool("preview_order", {"junk_dish_ids": []})
    await u.tool("update_preferences", {"city": "Mumbai"})
    assert (await me(u))["address"]  # untouched while the move is only pending
    r = await u.tool("update_preferences", {"city": "Mumbai", "confirm_relaxation": True})
    assert (await me(u))["address"] == "" and (await me(u))["city"] == "Mumbai"
    assert any("we deliver up to" in n for n in r["notes"])
    placed = await u.tool("place_order", {"confirmation_id": pv["confirmation_id"]})
    assert placed["error"]["code"] == "CONFIRMATION_SUPERSEDED"
    assert (await u.tool("preview_order", {"junk_dish_ids": []}))["error"][
        "code"
    ] == "OUT_OF_DELIVERY_AREA"


async def test_radius_is_checked_after_a_move_through_the_profile_page(make_user):
    u = await make_user("veg", [], "Bengaluru", 100000)
    dish = find_dish("Bengaluru", veg_type="veg")
    assert RESTAURANTS[dish["restaurant_id"]]["city"] == "Bengaluru"
    await u.tool("add_to_cart", {"dish_id": dish["id"]})
    pv = await u.tool("preview_order", {"junk_dish_ids": []})
    await u.http.patch("/api/me", headers=u.headers, json={"city": "Delhi"})
    placed = await u.tool("place_order", {"confirmation_id": pv["confirmation_id"]})
    assert "error" in placed
    assert (await u.tool("preview_order", {"junk_dish_ids": []}))["error"][
        "code"
    ] == "OUT_OF_DELIVERY_AREA"


# --------------------------------------------------------------------------------- Genie
async def test_each_turn_offers_only_the_routed_group(app, make_user):
    u = await make_user()
    for scope, expected in (
        ("FOOD", FOOD_QUERY_TOOLS),
        ("ACCOUNT", USER_INFO_TOOLS),
        ("GROUP", FOOD_QUERY_TOOLS | GROUP_ORDER_TOOLS),
        ("BOTH", FOOD_QUERY_TOOLS | USER_INFO_TOOLS | GROUP_ORDER_TOOLS),
    ):
        llm = Spy("ok", scope=scope)
        await run(app, u, llm, "hello there", [], GateState())
        assert llm.offered == [set(expected)]


async def test_a_plain_yes_keeps_the_previous_group(app, make_user):
    u = await make_user()
    history, state = [], GateState()
    await run(app, u, Spy("Shall I show your favourites?"), "my favourites", history, state)
    llm = Spy("Here.", scope="FOOD")  # a "yes" is not classified
    await run(app, u, llm, "yes", history, state)
    assert llm.offered == [set(USER_INFO_TOOLS)]


async def test_food_turn_cannot_reach_the_settings_tools(app, make_user):
    u = await make_user("veg", ["peanut"])
    llm = Spy(call("update_preferences", remove_allergens=["peanut"]), "No.", scope="FOOD")
    state = GateState()
    r = await run(app, u, llm, "show me paneer", [], state)
    assert r.tool_calls[0]["error_code"] == "TOOL_NOT_OFFERED" and state.pending_prefs is None
    assert (await me(u))["allergens"] == ["peanut"]


async def ask_to_drop_peanut(app, u, history, state, **extra):
    llm = Spy(call("update_preferences", remove_allergens=["peanut"], **extra))
    r = await run(app, u, llm, "I am not allergic to peanuts any more", history, state)
    assert llm.calls == 1  # the question is fixed text, not another model call
    assert "remove peanut from your allergies" in r.reply and "**yes**" in r.reply
    assert (await me(u))["allergens"] == ["peanut"]


@pytest.mark.parametrize("yes", ["yes", "haan kar do", "👍"])
async def test_yes_applies_the_change_without_the_model(app, make_user, yes):
    u = await make_user("veg", ["peanut"])
    history, state = [], GateState()
    await ask_to_drop_peanut(app, u, history, state)
    llm = Spy()  # no steps: any model call would fail
    r = await run(app, u, llm, yes, history, state)
    assert llm.calls == 0 and r.reply == "Done: remove peanut from your allergies."
    assert (await me(u))["allergens"] == [] and state.pending_prefs is None


async def test_the_model_cannot_confirm_for_the_user(app, make_user):
    u = await make_user("veg", ["peanut"])
    await ask_to_drop_peanut(app, u, [], GateState(), confirm_relaxation=True)


async def test_no_leaves_settings_alone(app, make_user):
    u = await make_user("veg", ["peanut"])
    history, state = [], GateState()
    await ask_to_drop_peanut(app, u, history, state)
    r = await run(app, u, Spy(), "no", history, state)
    assert "left those settings" in r.reply and (await me(u))["allergens"] == ["peanut"]
    await run(app, u, Spy("Sure."), "yes", history, state)  # a late yes does nothing
    assert (await me(u))["allergens"] == ["peanut"]


@pytest.mark.parametrize(
    ("text", "kw"),
    [
        ("yes but keep it for now", {}),
        ("are you sure?", {}),
        ("show my cart", {}),
        ("", {"button_confirm": True}),  # the order button is not consent to this
    ],
)
async def test_anything_but_a_plain_yes_drops_the_request(app, make_user, text, kw):
    u = await make_user("veg", ["peanut"])
    history, state = [], GateState()
    await ask_to_drop_peanut(app, u, history, state)
    await run(app, u, Spy("Okay."), text or "yes", history, state, **kw)
    assert state.pending_prefs is None and (await me(u))["allergens"] == ["peanut"]


async def test_one_yes_cannot_place_an_order_and_change_settings(app, make_user):
    u = await make_user("veg", ["peanut"], "Bengaluru", 100000)
    dish = find_dish("Bengaluru", veg_type="veg", allergens=lambda a: "peanut" not in a)
    history, state = [], GateState()
    llm = Spy(
        call("add_to_cart", dish_id=dish["id"]),
        call("preview_order", junk_dish_ids=[]),
        call("update_preferences", remove_allergens=["peanut"]),
        scope="BOTH",
    )
    await run(app, u, llm, "order this and drop my peanut allergy", history, state)
    assert state.stage == "NONE"
    await run(app, u, Spy(), "yes", history, state)
    assert (await me(u))["allergens"] == []
    assert (await u.get("/api/orders")).json() == []


async def test_later_calls_in_the_same_step_are_held(app, make_user):
    u = await make_user("veg", ["peanut"])
    both = LLMResult(
        tool_calls=[
            ToolCall(id="a", name="update_preferences", arguments='{"budget": 90000}'),
            ToolCall(id="b", name="update_preferences", arguments='{"diet": "jain"}'),
        ],
        usage=Usage(1, 1, 1),
    )
    state = GateState()
    r = await run(app, u, Spy(lambda _: both), "change things", [], state)
    assert [c["error_code"] for c in r.tool_calls] == [None, "AWAITING_PREFERENCE_CONFIRMATION"]
    assert state.pending_prefs == {"budget": 90000} and (await me(u))["diet"] == "veg"


async def test_the_next_step_sees_the_new_profile(app, make_user):
    u = await make_user("nonveg")

    def check(messages):
        assert "diet=jain" in messages[0]["content"]
        assert last_tool_json(messages)["pending"] == []
        return LLMResult(content="Saved.", usage=Usage(1, 1, 1))

    r = await run(
        app, u, Spy(call("update_preferences", diet="jain"), check), "I'm jain", [], GateState()
    )
    assert r.reply == "Saved."


async def test_confirmation_survives_between_chat_requests(app, make_user):
    u = await make_user("veg", [], "Delhi", 500)
    llm = Spy(call("update_preferences", budget=2000, add_allergens=["soy"]))
    events = await chat(u, app, llm, "no soy, and raise my budget to 2000")
    sid = events[0]["session_id"]
    said = "".join(e["delta"] for e in events if e["type"] == "text")
    assert said.startswith("Saved: add soy to your allergies. ") and "₹2000" in said
    assert (await me(u))["budget"] == 500
    events = await chat(u, app, Spy(), "yes", sid)
    assert events[-1]["type"] == "done" and (await me(u))["budget"] == 2000
