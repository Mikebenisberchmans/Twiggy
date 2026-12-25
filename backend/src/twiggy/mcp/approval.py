"""One-step order approval through MCP elicitation.

The server is stateless, so it cannot push a question to the client. Instead ``place_order``
returns an input request and the client calls it again with the user's answer (multi round-trip,
MCP 2026-07-28). Clients without it approve in chat.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable

import mcp_types
from fastmcp import Context
from fastmcp.exceptions import ToolError

from twiggy.db import run_tx
from twiggy.models import Confirmation
from twiggy.services import orders

_KEY = "approve"


def supports_popup(ctx: Context) -> bool:
    caps = getattr(ctx.session, "client_capabilities", None)
    elicitation = getattr(caps, "elicitation", None)
    if elicitation is None:
        return False
    # An empty declaration means form support; URL-only clients cannot show a form.
    return elicitation.form is not None or elicitation.url is None


async def ask_or_check(
    ctx: Context,
    user_id: uuid.UUID,
    confirmation_id: str,
    check: Callable[..., Awaitable[Confirmation]] = orders.check_confirmation,
) -> mcp_types.InputRequiredResult | None:
    """None when the user approved; the question on the first round; raises on a "no"."""
    answers = ctx.input_responses
    if answers is not None and ctx.request_state == confirmation_id:
        reply = answers.get(_KEY)
        if (
            isinstance(reply, mcp_types.ElicitResult)
            and reply.action == "accept"
            and (reply.content or {}).get(_KEY, True) is not False
        ):
            return None
        err = {"code": "ORDER_DECLINED", "details": {},
               "message": "The user did not approve. Nothing was ordered; do not retry unasked."}  # fmt: skip
        raise ToolError(json.dumps({"error": err}))

    # Fail on a stale or invalid preview before bothering the user.
    async def op(s):
        return await check(s, user_id, confirmation_id)

    conf = await run_tx(op)
    snap = conf.snapshot
    lines = [f"{i['quantity']} x {i['name']}  Rs {i['line_total']}" for i in snap["items"]]
    text = [f"Place this order from {snap['restaurant_name']}?", *lines,
            f"Total Rs {conf.total}, about {snap['eta_minutes']} min to {snap['address']}"]  # fmt: skip
    text += [f"Warning: {w}" for w in snap.get("warnings", [])]
    return mcp_types.InputRequiredResult(
        input_requests={
            _KEY: mcp_types.ElicitRequest(
                params=mcp_types.ElicitRequestFormParams(
                    message="\n".join(text),
                    requested_schema={
                        "type": "object",
                        "properties": {
                            _KEY: {"type": "boolean", "title": "Place the order", "default": True}
                        },
                    },
                )
            )
        },
        request_state=confirmation_id,
    )
