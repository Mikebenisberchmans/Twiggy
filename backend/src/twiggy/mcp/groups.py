"""The three tool groups, and which of them a kind of request needs.

Kept free of imports so both the MCP server and the agent can use it.
"""

from __future__ import annotations

from typing import Literal

FOOD_QUERY = "food_query"
USER_INFO = "user_info"
GROUP_ORDER = "group_order"

FOOD_QUERY_TOOLS = frozenset(
    {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
     "place_order", "track_order", "cancel_order"}
)  # fmt: skip
USER_INFO_TOOLS = frozenset({"get_preferences", "update_preferences"})
GROUP_ORDER_TOOLS = frozenset(
    {"list_groups", "view_group_cart", "search_group_menu", "add_to_group_cart",
     "preview_group_order", "place_group_order"}
)  # fmt: skip

# What the scope classifier can answer, besides OUT.
# "group" keeps the food tools too, for tracking and cancelling; "both" means everything.
Route = Literal["food", "account", "group", "both"]


def groups_for(route: Route) -> tuple[str, ...]:
    return {
        "food": (FOOD_QUERY,),
        "account": (USER_INFO,),
        "group": (FOOD_QUERY, GROUP_ORDER),
    }.get(route, (FOOD_QUERY, USER_INFO, GROUP_ORDER))


def tools_for(route: Route) -> frozenset[str]:
    by_group = {
        FOOD_QUERY: FOOD_QUERY_TOOLS,
        USER_INFO: USER_INFO_TOOLS,
        GROUP_ORDER: GROUP_ORDER_TOOLS,
    }
    return frozenset().union(*(by_group[g] for g in groups_for(route)))
