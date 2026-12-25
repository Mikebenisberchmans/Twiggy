"""MCP client used by Genie: the agent consumes exactly the same tools as any external client.

By default it talks to the app's own /mcp endpoint in-process over ASGI (full HTTP stack, real
bearer-token auth, no network hop). Set MCP_INTERNAL_BASE_URL to dial a remote server instead.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

from twiggy.agent.llm import backoff_delay
from twiggy.config import get_settings

log = logging.getLogger(__name__)

# Safe to repeat after an ambiguous failure (reads, or protected by server-side idempotency).
RETRY_SAFE = {
    "search_restaurants", "get_menu", "view_cart", "track_order",
    "preview_order", "place_order", "cancel_order", "get_preferences", "update_preferences",
    "list_groups", "view_group_cart", "search_group_menu", "preview_group_order",
    "place_group_order",
}  # fmt: skip


@dataclass(slots=True)
class ToolResult:
    ok: bool
    data: dict[str, Any]

    @property
    def error_code(self) -> str | None:
        return None if self.ok else (self.data.get("error") or {}).get("code")


def _parse_error(text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and "error" in parsed:
            return parsed
    except json.JSONDecodeError:
        pass
    return {"error": {"code": "TOOL_ERROR", "message": text[:500], "details": {}}}


class McpToolbox:
    def __init__(
        self, token: str, *, asgi_app: Any | None = None, base_url: str | None = None
    ) -> None:
        self._token = token
        base = base_url or get_settings().mcp_internal_base_url
        factory = None
        if base is None:
            if asgi_app is None:
                raise ValueError("McpToolbox needs asgi_app or a base_url")
            base = "http://twiggy.internal"

            def factory(headers=None, timeout=None, auth=None, **kwargs):
                return httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=asgi_app),
                    headers=headers,
                    timeout=timeout or httpx2.Timeout(30.0),
                    auth=auth,
                    **kwargs,
                )

        transport = StreamableHttpTransport(
            url=base.rstrip("/") + "/mcp", auth=token, httpx_client_factory=factory
        )
        self._client = Client(transport)
        self._specs: list[dict[str, Any]] = []
        self._props: dict[str, set[str]] = {}

    async def __aenter__(self) -> McpToolbox:
        await self._client.__aenter__()
        tools = await self._client.list_tools()
        self._specs = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": (t.description or "")[:1000],
                    "parameters": _clean_schema(t.input_schema),
                },
            }
            for t in tools
        ]
        self._props = {
            s["function"]["name"]: set(s["function"]["parameters"].get("properties", {}))
            for s in self._specs
        }
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.__aexit__(*exc)

    @property
    def specs(self) -> list[dict[str, Any]]:
        return self._specs

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        args, ignored = self._sanitise(name, args)
        res = await self._call(name, args)
        if ignored:  # tell the model, so it can correct itself instead of silently losing a filter
            if res.ok:
                res.data["ignored_arguments"] = ignored
            else:
                res.data.setdefault("error", {}).setdefault("details", {})["ignored_arguments"] = (
                    ignored
                )
        return res

    def _sanitise(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Drop nulls and parameters the tool does not declare (models invent e.g. `user_id`).

        The server would reject the whole call (`unexpected_keyword_argument`), wasting a step.
        Unknown names are reported back via `ignored_arguments`."""
        known = self._props.get(name)
        clean = {k: v for k, v in args.items() if v is not None}
        if known is None:
            return clean, []
        ignored = sorted(k for k in clean if k not in known)
        return {k: v for k, v in clean.items() if k in known}, ignored

    async def _call(self, name: str, args: dict[str, Any]) -> ToolResult:
        attempts = 3 if name in RETRY_SAFE else 1
        for attempt in range(attempts):
            try:
                res = await self._client.call_tool(name, args)
                data = res.structured_content
                if data is None:
                    data = {"result": getattr(res, "data", None)}
                return ToolResult(True, data)
            except ToolError as exc:
                err = _parse_error(str(exc))
                if err["error"]["code"] == "INTERNAL_ERROR" and attempt + 1 < attempts:
                    await asyncio.sleep(backoff_delay(attempt, base=0.3, cap=3.0))
                    continue
                return ToolResult(False, err)
            except (httpx2.TransportError, OSError, TimeoutError) as exc:
                if attempt + 1 < attempts:
                    log.warning(
                        "MCP transport error on %s (attempt %s): %s", name, attempt + 1, exc
                    )
                    await asyncio.sleep(backoff_delay(attempt, base=0.3, cap=3.0))
                    continue
                return ToolResult(False, {"error": {"code": "TOOL_UNAVAILABLE", "message": "The ordering service is temporarily unreachable.", "details": {}}})  # fmt: skip
            except Exception as exc:  # malformed args rejected by schema validation etc.
                return ToolResult(False, _parse_error(str(exc)))
        raise RuntimeError("unreachable")  # pragma: no cover


def _clean_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Gemini's function-calling schema dislikes some JSON-Schema keywords; strip them."""
    drop = {"$schema", "title", "additionalProperties", "$defs", "examples", "default"}

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            out = {k: walk(v) for k, v in node.items() if k not in drop}
            # anyOf [X, null] -> X (nullable params become simply optional)
            if "anyOf" in out:
                variants = [v for v in out["anyOf"] if v.get("type") != "null"]
                if len(variants) == 1:
                    merged = {**{k: v for k, v in out.items() if k != "anyOf"}, **variants[0]}
                    return merged
            return out
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)
