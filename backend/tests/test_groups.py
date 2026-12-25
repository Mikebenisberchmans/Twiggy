"""Group orders: membership, shared cart rules, split checkout, analytics, chat and sharing."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import update

from tests.conftest import DISHES, open_restaurants
from tests.test_agent import Scripted, call
from twiggy import db
from twiggy.agent.gate import GateState
from twiggy.agent.genie import Genie, _compact
from twiggy.agent.toolbox import McpToolbox
from twiggy.models import Group
from twiggy.services.group_orders import split

CITY = "Bengaluru"


def _menu() -> tuple[dict, dict, dict, dict]:
    """(veg dish, non-veg dish, both from one open restaurant), a dish with an allergen there, and
    a dish from another restaurant."""
    for r in open_restaurants(CITY):
        ds = [d for d in DISHES if d["restaurant_id"] == r["id"]]
        veg = [d for d in ds if d["veg_type"] == "veg" and not d["allergens"]]
        meat = [d for d in ds if d["veg_type"] == "nonveg"]
        nutty = [d for d in ds if d["veg_type"] == "veg" and d["allergens"]]
        if veg and meat and nutty:
            other = next(
                d for d in DISHES
                if d["veg_type"] == "veg" and d["restaurant_id"] != r["id"]
                and d["restaurant_id"] in {x["id"] for x in open_restaurants(CITY)}
            )  # fmt: skip
            return veg[0], meat[0], nutty[0], other
    raise LookupError("dataset has no suitable restaurant")


VEG, MEAT, ALLERGEN_DISH, ELSEWHERE = _menu()


class Team:
    def __init__(self, gid, admin, members):
        self.gid, self.admin, self.members = gid, admin, members
        self.base = f"/api/groups/{gid}"


async def ok(coro, status=200):
    r = await coro
    assert r.status_code == status, r.text
    return r.json()


async def fails(coro, code):
    r = await coro
    assert r.status_code >= 400 and r.json()["error"]["code"] == code, r.text


async def member_id(u) -> str:
    return (await ok(u.get("/api/me")))["id"]


async def join(team: Team, user) -> str:
    token = (await ok(team.admin.post(f"{team.base}/invite")))["token"]
    await ok(user.post(f"/api/invites/{token}/request"))
    uid = await member_id(user)
    await ok(team.admin.post(f"{team.base}/requests/{uid}/approve"))
    return uid


async def patch(user, url, body):
    return await user.http.patch(url, headers=user.headers, json=body)


async def delete(user, url):
    return await user.http.delete(url, headers=user.headers)


@pytest_asyncio.fixture
async def team(make_user):
    admin = await make_user(diet="veg")
    a, b = await make_user(diet="nonveg"), await make_user(diet="veg")
    g = await ok(admin.post("/api/groups", {"name": "Office lunch"}), 201)
    t = Team(g["group_id"], admin, [a, b])
    await join(t, a)
    await join(t, b)
    await ok(patch(admin, t.base, {"city": CITY, "address": "12 MG Road"}))
    return t


async def add(team, user, dish, qty=1):
    return await ok(user.post(f"{team.base}/cart/items", {"dish_id": dish["id"], "quantity": qty}))


async def preview(team, *splitters):
    ids = [await member_id(u) for u in splitters]
    return await ok(team.admin.post(f"{team.base}/orders/preview", {"split_member_ids": ids}))


async def place(team, pv, **kw):
    return await ok(
        team.admin.post(
            "/api/group-orders",
            {"confirmation_id": pv["confirmation_id"], "acknowledge_warnings": True, **kw},
        ),
        201,
    )


def test_split_gives_leftover_rupees_to_the_first_in_line():
    assert list(split(1000, list("abc")).values()) == [334, 333, 333]
    assert split(2, list("abc")) == {"a": 1, "b": 1, "c": 0}
    assert split(100, []) == {}


# ---------------------------------------------------------------------------- membership
async def test_joining_needs_a_live_link_and_the_admins_approval(make_user, team):
    late = await make_user()
    token = (await ok(team.members[0].post(f"{team.base}/invite")))["token"]  # any member
    assert (await ok(late.get(f"/api/invites/{token}")))["status"] == "open"
    assert (await ok(late.post(f"/api/invites/{token}/request")))["status"] == "pending"
    await fails(late.get(team.base), "GROUP_NOT_FOUND")  # a request is not membership
    uid = await member_id(late)
    await fails(team.members[0].post(f"{team.base}/requests/{uid}/approve"), "NOT_GROUP_ADMIN")
    info = await ok(team.admin.get(team.base))
    assert [r["member_id"] for r in info["join_requests"]] == [uid]
    await ok(team.admin.post(f"{team.base}/requests/{uid}/reject"))
    await fails(late.get(team.base), "GROUP_NOT_FOUND")

    async def expire(s):
        await s.execute(
            update(Group).where(Group.invite_token == token)
            .values(invite_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )  # fmt: skip

    await db.run_tx(expire)
    await fails(late.post(f"/api/invites/{token}/request"), "INVITE_INVALID")
    fresh = (await ok(team.members[0].post(f"{team.base}/invite")))["token"]
    assert fresh != token
    await fails(team.members[0].post(f"{team.base}/invite?reset=true"), "NOT_GROUP_ADMIN")
    await ok(team.admin.post(f"{team.base}/invite?reset=true"))
    await fails(late.get(f"/api/invites/{fresh}"), "INVITE_INVALID")


async def test_many_groups_and_only_members_can_see_one(make_user, team):
    second = await ok(team.admin.post("/api/groups", {"name": "Family"}), 201)
    names = [g["name"] for g in await ok(team.admin.get("/api/groups"))]
    assert names == ["Office lunch", "Family"]
    stranger = await make_user()
    for url in ("", "/cart", "/messages", "/restaurants", "/stream"):
        await fails(stranger.get(team.base + url), "GROUP_NOT_FOUND")
    await fails(team.members[0].get(f"/api/groups/{second['group_id']}"), "GROUP_NOT_FOUND")
    await fails(stranger.get("/api/groups/not-a-uuid"), "GROUP_NOT_FOUND")


async def test_admin_powers_are_refused_to_members(team):
    a, admin_id = team.members[0], await member_id(team.admin)
    await fails(patch(a, team.base, {"budget": 5}), "NOT_GROUP_ADMIN")
    await fails(delete(a, f"{team.base}/members/{admin_id}"), "NOT_GROUP_ADMIN")
    await fails(delete(a, f"{team.base}/cart"), "NOT_GROUP_ADMIN")
    await fails(delete(a, team.base), "NOT_GROUP_ADMIN")
    await fails(
        a.post(f"{team.base}/orders/preview", {"split_member_ids": [admin_id]}), "NOT_GROUP_ADMIN"
    )


async def test_oldest_member_takes_over_and_the_last_one_closes_the_group(team):
    a, b = team.members
    await ok(team.admin.post(f"{team.base}/leave"))
    info = await ok(a.get(team.base))
    assert info["is_admin"] and len(info["members"]) == 2
    await ok(a.post(f"{team.base}/leave"))
    await ok(b.post(f"{team.base}/leave"))
    assert await ok(b.get("/api/groups")) == []


# ---------------------------------------------------------------------------- cart
async def test_members_remove_only_their_own_and_admin_removes_any(team):
    a, b = team.members
    await add(team, a, MEAT)
    cart = await add(team, b, VEG, 2)
    assert [(i["yours"], i["can_remove"]) for i in cart["items"]] == [(False, False), (True, True)]
    a_id = await member_id(a)
    remove_as = {"dish_id": MEAT["id"], "quantity": 0, "mode": "set", "member_id": a_id}
    await fails(b.post(f"{team.base}/cart/items", remove_as), "NOT_GROUP_ADMIN")
    await fails(
        team.admin.post(f"{team.base}/cart/items", remove_as | {"quantity": 5}), "FORBIDDEN"
    )
    cart = await ok(team.admin.post(f"{team.base}/cart/items", remove_as))
    assert [i["dish_id"] for i in cart["items"]] == [VEG["id"]]


async def test_each_dish_is_checked_against_its_owner_only(team):
    a, b = team.members
    await add(team, a, MEAT)  # non-veg member, veg admin
    await fails(b.post(f"{team.base}/cart/items", {"dish_id": MEAT["id"]}), "DIET_CONFLICT")
    pv = await preview(team, team.admin, a, b)  # the veg admin can still check out
    assert pv["total"] == MEAT["price"]


async def test_allergy_warning_is_shown_only_to_the_allergic_viewer(team):
    a, b = team.members
    allergen = ALLERGEN_DISH["allergens"][0]
    await ok(patch(b, "/api/me", {"allergens": [allergen]}))
    await add(team, a, ALLERGEN_DISH)
    assert (await ok(b.get(f"{team.base}/cart")))["items"][0]["your_allergens"] == [allergen]
    assert (await ok(a.get(f"{team.base}/cart")))["items"][0]["your_allergens"] == []


async def test_new_allergy_blocks_checkout_without_revealing_it(team):
    a = team.members[0]
    await add(team, a, ALLERGEN_DISH)
    await ok(patch(a, "/api/me", {"allergens": [ALLERGEN_DISH["allergens"][0]]}))
    r = await team.admin.post(
        f"{team.base}/orders/preview", {"split_member_ids": [await member_id(a)]}
    )
    assert r.json()["error"]["code"] == "ITEM_UNSUITABLE"
    assert ALLERGEN_DISH["allergens"][0] not in r.json()["error"]["message"].split("diet or")[0]
    codes = [w["code"] for w in (await ok(a.get(f"{team.base}/cart")))["warnings"]]
    assert "ITEM_UNSUITABLE" in codes


async def test_one_restaurant_forty_items_and_an_address_first(make_user, team):
    a, b = team.members
    await add(team, a, VEG)
    await fails(
        b.post(f"{team.base}/cart/items", {"dish_id": ELSEWHERE["id"]}),
        "GROUP_CART_RESTAURANT_CONFLICT",
    )
    await add(team, a, VEG, 19)  # 20 of one dish per person
    await fails(a.post(f"{team.base}/cart/items", {"dish_id": VEG["id"]}), "QUANTITY_TOO_HIGH")
    await add(team, b, VEG, 20)
    await fails(
        team.admin.post(f"{team.base}/cart/items", {"dish_id": VEG["id"]}), "CART_TOO_LARGE"
    )

    solo = await make_user()
    g = await ok(solo.post("/api/groups", {"name": "No address"}), 201)
    await fails(
        solo.post(f"/api/groups/{g['group_id']}/cart/items", {"dish_id": VEG["id"]}),
        "GROUP_ADDRESS_MISSING",
    )


async def test_group_menu_uses_the_group_city_and_the_callers_diet(team):
    b = team.members[1]
    await ok(patch(b, "/api/me", {"city": "Delhi"}))
    found = await ok(b.get(f"{team.base}/restaurants"))
    assert found["applied_profile"]["city"] == CITY
    menu = await ok(b.get(f"{team.base}/restaurants/{MEAT['restaurant_id']}/menu"))
    assert MEAT["id"] not in {d["id"] for d in menu["dishes"]}


# ---------------------------------------------------------------------------- checkout
async def test_contribution_is_shown_before_and_saved_after_checkout(team):
    a, b = team.members
    await add(team, a, MEAT)
    await add(team, b, VEG)
    total = MEAT["price"] + VEG["price"]
    before = await ok(b.get(f"{team.base}/cart"))
    assert before["your_estimated_share"] == total // 2  # two people have items
    assert (await ok(team.admin.get(f"{team.base}/cart")))["your_estimated_share"] == 0

    pv = await preview(team, team.admin, a)  # b is left out: treated
    amounts = [s["amount"] for s in pv["shares"]]
    assert sum(amounts) == total and amounts[-1] == 0
    seen = (await ok(b.get(f"{team.base}/cart")))["pending_shares"]
    assert [s["amount"] for s in seen] == amounts

    order = await place(team, pv)
    assert order["total"] == total and order["your_share"] == amounts[0]
    assert order["group_name"] == "Office lunch" and order["cancellable"]
    assert (await ok(team.admin.get(f"{team.base}/cart")))["items"] == []

    # Analytics: the share as money, only your own dishes as food.
    stats = await ok(team.admin.get("/api/analytics?period=overall"))
    assert stats["summary"]["spend"] == amounts[0] and stats["summary"]["portions"] == 0
    stats = await ok(a.get("/api/analytics?period=overall"))
    assert stats["summary"]["spend"] == amounts[1] and stats["summary"]["portions"] == 1
    assert [d["dish_id"] for d in stats["dishes"]] == [MEAT["id"]]
    stats = await ok(b.get("/api/analytics?period=overall"))
    assert stats["summary"]["spend"] == 0 and stats["summary"]["portions"] == 1

    mine = await ok(b.get("/api/orders"))
    assert [(o["order_id"], o["your_share"], o["cancellable"]) for o in mine] == [
        (order["order_id"], 0, False)
    ]
    url = f"/api/orders/{order['order_id']}"
    await fails(a.post(f"{url}/cancel"), "NOT_GROUP_ADMIN")
    assert (await ok(team.admin.post(f"{url}/cancel")))["status"] == "CANCELLED"
    stats = await ok(a.get("/api/analytics?period=overall"))
    assert stats["summary"]["spend"] == 0 and stats["summary"]["cancelled"] == 1


async def test_over_budget_needs_the_admin_to_accept(team):
    await ok(patch(team.admin, team.base, {"budget": 1}))
    await add(team, team.members[0], VEG)
    pv = await preview(team, team.members[0])
    assert pv["acknowledgement_reasons"] == ["GROUP_OVER_BUDGET"]
    await fails(
        team.admin.post("/api/group-orders", {"confirmation_id": pv["confirmation_id"]}),
        "ACKNOWLEDGEMENT_REQUIRED",
    )
    await place(team, pv)
    stats = await ok(team.members[0].get("/api/analytics?period=overall"))
    assert stats["over_budget_orders"] == 0  # the group's budget, not the member's


@pytest.mark.parametrize("change", ["cart", "kick", "join", "budget"])
async def test_a_preview_goes_stale_when_anything_changes(make_user, team, change):
    a, b = team.members
    await add(team, a, VEG)
    pv = await preview(team, team.admin, a)
    if change == "cart":
        await add(team, b, VEG)
    elif change == "kick":
        await ok(delete(team.admin, f"{team.base}/members/{await member_id(b)}"))
    elif change == "join":
        await join(team, await make_user())
    else:
        await ok(patch(team.admin, team.base, {"budget": 9999}))
    await fails(
        team.admin.post("/api/group-orders", {"confirmation_id": pv["confirmation_id"]}),
        "CONFIRMATION_STALE",
    )


async def test_group_and_personal_checkouts_do_not_mix(team):
    admin = team.admin
    await add(team, team.members[0], VEG)
    gpv = await preview(team, admin)
    await ok(admin.post("/api/cart/items", {"dish_id": VEG["id"]}))
    mine = await ok(admin.post("/api/orders/preview"))  # does not supersede the group one
    await fails(
        admin.post("/api/orders", {"confirmation_id": gpv["confirmation_id"]}),
        "CONFIRMATION_INVALID",
    )
    await fails(
        admin.post("/api/group-orders", {"confirmation_id": mine["confirmation_id"]}),
        "CONFIRMATION_INVALID",
    )
    await place(team, gpv)
    await fails(
        admin.post("/api/group-orders", {"confirmation_id": gpv["confirmation_id"]}),
        "CONFIRMATION_ALREADY_USED",
    )
    assert (await ok(admin.get("/api/cart")))["item_count"] == 1  # personal cart untouched


async def test_a_former_admin_cannot_place_their_old_preview(team):
    a = team.members[0]
    await add(team, a, VEG)
    pv = await preview(team, a)
    await ok(team.admin.post(f"{team.base}/members/{await member_id(a)}/admin"))
    await fails(
        team.admin.post("/api/group-orders", {"confirmation_id": pv["confirmation_id"]}),
        "NOT_GROUP_ADMIN",
    )


async def test_kicked_member_loses_items_but_keeps_past_orders(team):
    a, b = team.members
    await add(team, a, VEG)
    order = await place(team, await preview(team, a))
    await add(team, a, VEG)
    await add(team, b, VEG)
    await ok(delete(team.admin, f"{team.base}/members/{await member_id(a)}"))
    assert len((await ok(team.admin.get(f"{team.base}/cart")))["items"]) == 1
    await fails(a.get(team.base), "GROUP_NOT_FOUND")
    assert (await ok(a.get("/api/orders")))[0]["order_id"] == order["order_id"]
    await ok(delete(team.admin, team.base))
    assert (await ok(a.get("/api/analytics?period=overall")))["summary"]["spend"] == VEG["price"]


# ---------------------------------------------------------------------------- chat and sharing
async def test_chat_history_unread_and_deletion(make_user, team):
    a, b = team.members
    url = f"{team.base}/messages"
    await ok(b.post(f"{team.base}/read"))
    msg = await ok(a.post(url, {"body": "  pizza?  "}), 201)
    assert msg["body"] == "pizza?"
    assert (await ok(b.get("/api/groups")))[0]["unread"] == 1
    await ok(b.post(f"{team.base}/read"))
    assert (await ok(b.get("/api/groups")))[0]["unread"] == 0
    await fails(delete(b, f"{url}/{msg['id']}"), "FORBIDDEN")
    await ok(delete(team.admin, f"{url}/{msg['id']}"))
    last = (await ok(b.get(url)))[-1]
    assert last["deleted"] and last["body"] == ""
    late = await make_user()
    await join(team, late)
    assert [m["body"].endswith("joined the group") for m in await ok(late.get(url))] == [True]


async def _feed(team, user) -> list[str]:
    return [m["body"] for m in await ok(user.get(f"{team.base}/messages")) if m["kind"] == "share"]


@pytest.mark.parametrize(
    ("mode", "flagged", "announced"),
    [("off", True, False), ("on", False, True), ("limited", False, False), ("limited", True, True)],
)
async def test_personal_orders_are_announced_only_as_chosen(team, mode, flagged, announced):
    a, b = team.members
    assert (await ok(a.get("/api/me")))["share_mode"] == "off"
    await ok(patch(a, "/api/me", {"share_mode": mode}))
    await ok(patch(a, f"{team.base}/sharing", {"share_here": flagged}))
    await ok(a.post("/api/cart/items", {"dish_id": VEG["id"]}))
    pv = await ok(a.post("/api/orders/preview"))
    order = await ok(
        a.post(
            "/api/orders", {"confirmation_id": pv["confirmation_id"], "acknowledge_warnings": True}
        ),
        201,
    )
    feed = await _feed(team, b)
    assert bool(feed) == announced
    if announced:
        assert VEG["name"] in feed[0] and "₹" not in feed[0]
    await ok(a.post(f"/api/orders/{order['order_id']}/cancel"))
    assert len(await _feed(team, b)) == (2 if announced else 0)


# ---------------------------------------------------------------------------- MCP and Genie
async def test_mcp_tools_follow_the_same_rules(team):
    a = team.members[0]
    listed = await a.tool("list_groups")
    assert [g["name"] for g in listed["groups"]] == ["Office lunch"]
    cart = await a.tool(
        "add_to_group_cart", {"group_id": team.gid, "dish_id": VEG["id"], "is_junk": True}
    )
    assert cart["items"][0]["yours"]
    a_id = await member_id(a)
    refused = await a.tool(
        "preview_group_order",
        {"group_id": team.gid, "split_member_ids": [a_id], "junk_dish_ids": []},
    )
    assert refused["error"]["code"] == "NOT_GROUP_ADMIN"
    pv = await team.admin.tool(
        "preview_group_order",
        {"group_id": team.gid, "split_member_ids": [a_id], "junk_dish_ids": []},
    )
    order = await team.admin.tool("place_group_order", {"confirmation_id": pv["confirmation_id"]})
    assert order["total"] == VEG["price"]
    stats = await ok(a.get("/api/analytics?period=overall"))
    assert stats["junk"]["period_portions"] == 1  # counted against who added it


async def test_junk_limit_warns_only_the_member_concerned(team):
    a, b = team.members
    await ok(patch(a, "/api/me", {"junk_weekly_limit": 0}))
    cart = await a.tool(
        "add_to_group_cart", {"group_id": team.gid, "dish_id": VEG["id"], "is_junk": True}
    )
    assert "JUNK_WEEKLY_LIMIT" in [w["code"] for w in cart["warnings"]]
    other = await ok(b.get(f"{team.base}/cart"))
    assert other["warnings"] == []
    pv = await preview(team, a)
    assert pv["acknowledgement_reasons"] == []  # checkout is not affected


async def test_genie_places_a_group_order_only_after_a_yes(app, team):
    admin, a = team.admin, team.members[0]
    await add(team, a, VEG)
    a_id = await member_id(a)
    state, history = GateState(), []
    model = Scripted(
        call("preview_group_order", group_id=team.gid, split_member_ids=[a_id], junk_dish_ids=[]),
        call("place_group_order", confirmation_id="guess"),
        "Here is the preview.",
        scope="GROUP",
    )
    async with McpToolbox(admin.token, asgi_app=app) as toolbox:
        genie = Genie(model, toolbox)
        profile = await ok(admin.get("/api/me"))
        r = await genie.run_turn(
            profile=profile, history=history, state=state,
            user_text="order the office cart, only the first member pays",
        )  # fmt: skip
        assert r.order_placed is None and "place this group order" in r.reply
        assert f"₹{VEG['price']}" in r.reply and "Each pays:" in r.reply
        assert [c["error_code"] for c in r.tool_calls] == [None, "USER_CONFIRMATION_REQUIRED"]

        # A plain yes places it from code: the model has no steps left.
        r = await genie.run_turn(profile=profile, history=history, state=state, user_text="yes")
    assert r.order_placed and r.order_placed["total"] == VEG["price"]
    assert [c["name"] for c in r.tool_calls] == ["place_group_order"]


async def test_only_the_admin_is_warned_about_the_budget(team):
    await ok(patch(team.admin, team.base, {"budget": 1}))
    await add(team, team.members[0], VEG)
    assert (await ok(team.admin.get(f"{team.base}/cart")))["over_budget"]
    member = await ok(team.members[0].get(f"{team.base}/cart"))
    assert not member["over_budget"] and member["warnings"] == []


async def test_a_later_admin_can_cancel_an_earlier_order(make_user, team):
    await add(team, team.members[0], VEG)
    order = await place(team, await preview(team, team.members[0]))
    late = await make_user()
    late_id = await join(team, late)
    await ok(team.admin.post(f"{team.base}/members/{late_id}/admin"))
    r = await ok(late.post(f"/api/orders/{order['order_id']}/cancel"))
    assert r["status"] == "CANCELLED"


async def test_the_placer_keeps_an_order_after_deleting_the_group(team):
    await add(team, team.members[0], VEG)
    order = await place(team, await preview(team, team.members[0]))  # admin treats themselves out
    await ok(delete(team.admin, team.base))
    assert (await ok(team.admin.get(f"/api/orders/{order['order_id']}")))["cancellable"]


async def test_yes_after_a_side_question_still_offers_the_group_tools(app, team):
    admin = team.admin
    await add(team, team.members[0], VEG)
    state, history = GateState(), []
    split_to = [await member_id(team.members[0])]
    preview_call = call(
        "preview_group_order", group_id=team.gid, split_member_ids=split_to, junk_dish_ids=[]
    )
    async with McpToolbox(admin.token, asgi_app=app) as toolbox:
        profile = await ok(admin.get("/api/me"))
        for text, model in (
            ("order the office cart", Scripted(preview_call, "Preview.", scope="GROUP")),
            ("how long will it take?", Scripted("About half an hour.", scope="FOOD")),
        ):
            await Genie(model, toolbox).run_turn(
                profile=profile, history=history, state=state, user_text=text
            )
        r = await Genie(Scripted("unused"), toolbox).run_turn(
            profile=profile, history=history, state=state, user_text="yes"
        )
    assert r.order_placed or "place this group order" in r.reply


def test_a_large_group_preview_is_saved_whole():
    data = {"confirmation_id": "c", "shares": [{"name": "x" * 40}] * 500}
    assert json.loads(_compact(data)) == data
