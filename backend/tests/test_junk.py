"""Junk limits, the junk history, and the one-step approval popup over MCP."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx2
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.client.transports import StreamableHttpTransport
from sqlalchemy import select

from tests.conftest import find_dish
from twiggy.db import run_tx
from twiggy.models import JunkItem
from twiggy.services import junk


def test_week_starts_monday_and_month_on_the_first_in_ist():
    # 20:00 UTC on Sunday 31 Jan 2027 is already Monday 1 Feb in India.
    week, month = junk.period_starts(datetime(2027, 1, 31, 20, 0, tzinfo=UTC))
    assert week == month == datetime(2027, 1, 31, 18, 30, tzinfo=UTC)


async def _user(make_user, **limits):
    u = await make_user("nonveg", [], "Bengaluru", 100000)
    if limits:
        assert (await u.http.patch("/api/me", headers=u.headers, json=limits)).status_code == 200
    return u


async def _preview(u, quantity, is_junk=True):
    d = find_dish("Bengaluru", veg_type="nonveg")
    await u.tool("add_to_cart", {"dish_id": d["id"], "quantity": quantity})
    return await u.tool("preview_order", {"junk_dish_ids": [d["id"]] if is_junk else []})


async def _place(u, pv, ack=False):
    args = {"confirmation_id": pv["confirmation_id"], "acknowledge_warnings": ack}
    return await u.tool("place_order", args)


async def test_counts_portions_warns_over_the_limit_and_stores_history(make_user):
    u = await _user(make_user, junk_weekly_limit=3, junk_monthly_limit=10)
    pv = await _preview(u, 3)  # exactly the limit is fine
    assert pv["acknowledgement_reasons"] == [] and pv["junk"]["this_order"] == 3
    order = await _place(u, pv)
    assert order["junk_count"] == 3

    pv = await _preview(u, 1)
    assert pv["acknowledgement_reasons"] == ["JUNK_WEEKLY_LIMIT"]
    assert (await _place(u, pv))["error"]["code"] == "ACKNOWLEDGEMENT_REQUIRED"
    assert (await _place(u, pv, ack=True))["junk_count"] == 1
    cart = (await u.get("/api/cart")).json()
    assert cart["junk"]["week_used"] == 4 and cart["junk"]["month_used"] == 4

    rows = await run_tx(
        lambda s: s.scalars(select(JunkItem).where(JunkItem.order_id == order["order_id"]))
    )
    assert [(r.quantity, bool(r.dish_name)) for r in rows] == [(3, True)]


async def test_no_limit_is_unlimited_and_cancelled_orders_do_not_count(make_user):
    u = await _user(make_user)
    pv = await _preview(u, 20)
    assert pv["acknowledgement_reasons"] in ([], ["HIGH_VALUE"])
    order = await _place(u, pv, ack=True)
    assert (await u.get("/api/cart")).json()["junk"]["week_used"] == 20
    await u.tool("cancel_order", {"order_id": order["order_id"]})
    assert (await u.get("/api/cart")).json()["junk"]["week_used"] == 0


async def test_junk_ids_must_be_in_the_cart(make_user):
    u = await _user(make_user)
    d = find_dish("Bengaluru", veg_type="nonveg")
    await u.tool("add_to_cart", {"dish_id": d["id"]})
    res = await u.tool("preview_order", {"junk_dish_ids": ["D9999"]})
    assert res["error"]["code"] == "JUNK_DISH_NOT_IN_CART"


async def test_setting_is_saved_at_once_and_loosening_waits_for_yes(make_user):
    u = await _user(make_user)
    res = await u.tool("update_preferences", {"junk_weekly_limit": 3})
    assert res["preferences"]["junk_weekly_limit"] == 3 and res["pending"] == []
    for change in ({"junk_weekly_limit": 5}, {"remove_junk_limits": ["week"]}):
        res = await u.tool("update_preferences", change)
        assert res["pending"] and res["preferences"]["junk_weekly_limit"] == 3
    res = await u.tool(
        "update_preferences", {**res["pending_arguments"], "confirm_relaxation": True}
    )
    assert res["preferences"]["junk_weekly_limit"] is None


async def _popup_client(app, token, answer, seen):
    def factory(headers=None, timeout=None, auth=None, **kwargs):
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers=headers,
            timeout=timeout or httpx2.Timeout(30.0), auth=auth, **kwargs,
        )  # fmt: skip

    async def handler(message, response_type, params, context):
        seen.append(message)
        return ElicitResult(
            action=answer, content={"approve": True} if answer == "accept" else None
        )

    transport = StreamableHttpTransport("http://test/mcp", auth=token, httpx_client_factory=factory)
    return Client(transport, elicitation_handler=handler)


async def test_popup_asks_once_with_every_warning(app, make_user):
    for answer, orders in (("decline", 0), ("accept", 1)):
        u = await _user(make_user, junk_weekly_limit=0)
        d = find_dish("Bengaluru", veg_type="nonveg")
        seen: list[str] = []
        async with await _popup_client(app, u.token, answer, seen) as c:
            await c.call_tool("add_to_cart", {"dish_id": d["id"]})
            pv = (
                await c.call_tool("preview_order", {"junk_dish_ids": [d["id"]]})
            ).structured_content
            assert pv["approval"] == "popup"
            res = await c.call_tool(
                "place_order", {"confirmation_id": pv["confirmation_id"]}, raise_on_error=False
            )
        assert len(seen) == 1 and "your limit is 0" in seen[0]
        assert res.is_error is (answer == "decline")
        assert len((await u.get("/api/orders")).json()) == orders


async def test_clients_without_popup_are_told_to_ask_in_chat(make_user):
    u = await _user(make_user)
    assert (await _preview(u, 1))["approval"] == "chat"
