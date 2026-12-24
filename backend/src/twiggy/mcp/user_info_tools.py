"""user_info tools: read and change the caller's saved preferences.

The delivery address is deliberately not writable here.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from twiggy.db import run_tx
from twiggy.geo import CITIES
from twiggy.mcp.common import current_uid, tool_errors
from twiggy.mcp.groups import USER_INFO
from twiggy.schemas import PreferencesOut, PreferencesUpdateOut
from twiggy.services import preferences


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        tags={USER_INFO},
        annotations={"readOnlyHint": True, "openWorldHint": False},
        run_in_thread=False,
    )
    @tool_errors
    async def get_preferences() -> PreferencesOut:
        """The user's saved diet, allergies, budget, city, name and favourites."""
        uid = current_uid()
        return await run_tx(lambda s: preferences.get(s, uid))

    @mcp.tool(
        tags={USER_INFO},
        annotations={"destructiveHint": True, "idempotentHint": True},
        run_in_thread=False,
    )
    @tool_errors
    async def update_preferences(
        diet: Literal["veg", "nonveg", "jain", "eggetarian"] | None = None,
        add_allergens: Annotated[list[str] | None, Field(max_length=20, description="Allergies to ADD to the saved ones")] = None,
        remove_allergens: Annotated[list[str] | None, Field(max_length=20, description="Saved allergies to remove")] = None,
        budget: Annotated[int | None, Field(ge=50, le=100_000, description="Default budget per order, rupees")] = None,
        city: Annotated[str | None, Field(description=f"One of {', '.join(CITIES)}")] = None,
        name: Annotated[str | None, Field(min_length=1, max_length=100)] = None,
        confirm_relaxation: Annotated[bool, Field(description="True only after the user explicitly agreed to the pending changes")] = False,
    ) -> PreferencesUpdateOut:  # fmt: skip
        """Change saved preferences. Send only what the user asked to change. Safer changes apply at
        once; removing an allergen, loosening the diet, raising the budget or changing city is
        returned as `pending` until confirmed."""
        uid = current_uid()
        change = preferences.Change(
            diet=diet, add_allergens=add_allergens or [], remove_allergens=remove_allergens or [],
            budget=budget, city=city, name=name,
        )  # fmt: skip
        return await run_tx(lambda s: preferences.update(s, uid, change, confirm_relaxation))
