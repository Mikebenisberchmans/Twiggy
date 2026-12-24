"""Helpers shared by the tool modules: who is calling, and how errors are reported."""

from __future__ import annotations

import functools
import json
import logging
import uuid
from collections.abc import Awaitable, Callable

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token

from twiggy.errors import DomainError, Unauthorized

log = logging.getLogger(__name__)


def current_uid() -> uuid.UUID:
    tok = get_access_token()
    if tok is None:
        raise ToolError(json.dumps(Unauthorized("Not authenticated").to_dict()))
    return uuid.UUID(tok.claims["sub"])


def tool_errors[**P, R](fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Map DomainError -> ToolError(JSON). Unexpected errors are logged, details withheld."""

    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await fn(*args, **kwargs)
        except DomainError as exc:
            raise ToolError(json.dumps(exc.to_dict(), ensure_ascii=False)) from exc
        except ToolError:
            raise
        except Exception as exc:
            log.exception("tool %s failed", fn.__name__)
            err = {"error": {"code": "INTERNAL_ERROR", "message": "Temporary failure, retry shortly.",
                             "details": {}}}  # fmt: skip
            raise ToolError(json.dumps(err)) from exc

    return wrapper
