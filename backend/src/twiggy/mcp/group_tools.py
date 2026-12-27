"""group_order tools: the caller's groups, their shared buckets, and admin checkout.

Group chat is deliberately not readable here: it is other people's free text, and must not reach
a model that can place orders.
"""

from __future__ import annotations

from typing import Annotated, Literal

import mcp_types
from fastmcp import Context, FastMCP
from pydantic import Field

from twiggy.db import run_tx
from twiggy.mcp import approval
from twiggy.mcp.common import current_uid, tool_errors
from twiggy.mcp.groups import GROUP_ORDER
from twiggy.schemas import (
    GroupCartOut,
    GroupPreviewOut,
    GroupsOut,
    OrderOut,
    SearchResult,
)
from twiggy.services import catalog, group_orders, groups

GroupId = Annotated[str, Field(description="From list_groups")]


def register(mcp: FastMCP) -> None:
    READ = {"readOnlyHint": True, "openWorldHint": False}

    @mcp.tool(tags={GROUP_ORDER}, annotations=READ, run_in_thread=False)
    @tool_errors
    async def list_groups() -> GroupsOut:
        """The groups the user is in, and whether they are each one's admin."""
        uid = current_uid()
        return GroupsOut(groups=await run_tx(lambda s: groups.list_groups(s, uid)))

    @mcp.tool(tags={GROUP_ORDER}, annotations=READ, run_in_thread=False)
    @tool_errors
    async def view_group_cart(group_id: GroupId) -> GroupCartOut:
        """A group's shared bucket: members, who added each dish, total, budget and the user's
        estimated contribution."""
        uid = current_uid()
        return await run_tx(lambda s: group_orders.view_cart(s, uid, group_id))

    @mcp.tool(tags={GROUP_ORDER}, annotations=READ, run_in_thread=False)
    @tool_errors
    async def search_group_menu(
        group_id: GroupId,
        query: Annotated[str | None, Field(description="Dish, cuisine or restaurant name")] = None,
        max_price: Annotated[int | None, Field(ge=1, description="Max price per dish")] = None,
        min_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
        max_spice: Annotated[int | None, Field(ge=0, le=5)] = None,
    ) -> SearchResult:  # fmt: skip
        """Like search_restaurants, but for restaurants that deliver to the GROUP's address.
        The user's own diet and allergens are applied."""
        uid = current_uid()
        f = catalog.SearchFilters(
            query=query, max_price=max_price, min_spice=min_spice, max_spice=max_spice, limit=8
        )
        return await run_tx(lambda s: group_orders.search(s, uid, group_id, f))

    @mcp.tool(tags={GROUP_ORDER}, run_in_thread=False)
    @tool_errors
    async def add_to_group_cart(
        group_id: GroupId,
        dish_id: str,
        quantity: Annotated[int, Field(ge=0, le=20)] = 1,
        mode: Annotated[Literal["add", "set"], Field(description="'set' with 0 removes the dish")] = "add",
        is_junk: Annotated[bool, Field(description="True if this dish is junk food (fried snacks, fast food, sweets, desserts, sugary drinks); counted against the user's junk limits")] = False,
        member_id: Annotated[str | None, Field(description="Group admin only, to REMOVE another member's dish (mode='set', quantity=0)")] = None,
    ) -> GroupCartOut:  # fmt: skip
        """Add, change or remove the user's own dish in a group bucket. This is not their personal
        bucket."""
        uid = current_uid()
        return await run_tx(
            lambda s: group_orders.add_item(
                s, uid, group_id, dish_id, quantity, mode, member_id=member_id, junk_food=is_junk
            )
        )

    @mcp.tool(tags={GROUP_ORDER}, run_in_thread=False)
    @tool_errors
    async def preview_group_order(
        ctx: Context,
        group_id: GroupId,
        split_member_ids: Annotated[list[str], Field(description="member_id of everyone who splits the bill, as the admin chose. Ask if they did not say.")],
        junk_dish_ids: Annotated[list[str], Field(description="dish_id of every junk-food dish in the group bucket; [] if none")],
    ) -> GroupPreviewOut:  # fmt: skip
        """Group admin only. Preview the group order with each person's contribution and get a
        single-use confirmation_id. Ask for approval once, as `approval` says, then call
        place_group_order."""
        uid = current_uid()
        out = await run_tx(
            lambda s: group_orders.preview_order(s, uid, group_id, split_member_ids, junk_dish_ids)
        )
        out.approval = "popup" if approval.supports_popup(ctx) else "chat"
        return out

    @mcp.tool(
        tags={GROUP_ORDER},
        annotations={"destructiveHint": False, "idempotentHint": False},
        run_in_thread=False,
    )
    @tool_errors
    async def place_group_order(
        ctx: Context,
        confirmation_id: Annotated[str, Field(description="From preview_group_order")],
        acknowledge_warnings: Annotated[bool, Field(description="True when the user's approval covered the warnings")] = False,
    ) -> OrderOut | mcp_types.InputRequiredResult:  # fmt: skip
        """Group admin only. Place the previewed group order."""
        uid = current_uid()
        if approval.supports_popup(ctx):
            question = await approval.ask_or_check(
                ctx, uid, confirmation_id, group_orders.check_confirmation
            )
            if question is not None:
                return question
            acknowledge_warnings = True  # the popup listed them
        return await run_tx(
            lambda s: group_orders.place_order(s, uid, confirmation_id, acknowledge_warnings)
        )
