"""FastAPI application: REST API + MCP server (/mcp) + Genie chat, one deployable."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastmcp.utilities.lifespan import combine_lifespans
from sqlalchemy import text

from twiggy import __version__, db
from twiggy.api.groups import router as groups_router
from twiggy.api.routes import router
from twiggy.api.voice import router as voice_router
from twiggy.config import get_settings
from twiggy.errors import DomainError
from twiggy.mcp.server import build_mcp
from twiggy.simulator import run_simulator

log = logging.getLogger("twiggy")


@asynccontextmanager
async def app_lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    db.init_engine()
    stop = asyncio.Event()
    task = asyncio.create_task(run_simulator(stop)) if settings.sim_enabled else None
    try:
        yield
    finally:
        stop.set()
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await db.dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    mcp = build_mcp()
    mcp_app = mcp.http_app(path="/mcp", stateless_http=True, json_response=True)

    app = FastAPI(
        title="Twiggy",
        version=__version__,
        description="Commerce API, MCP server (/mcp) and Genie agent.",
        lifespan=combine_lifespans(app_lifespan, mcp_app.lifespan),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["mcp-session-id"],
    )

    @app.exception_handler(DomainError)
    async def _domain(_: Request, exc: DomainError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        return JSONResponse(exc.to_dict(), status_code=exc.status_code, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        errs = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        body = {"error": {"code": "VALIDATION_FAILED", "message": "Invalid request",
                          "details": {"errors": errs}}}  # fmt: skip
        return JSONResponse(body, status_code=422)

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, str]:
        async def ping(s):
            await s.execute(text("select 1"))

        await db.run_tx(ping)
        return {"status": "ok", "version": __version__}

    app.include_router(router)
    app.include_router(groups_router)
    app.include_router(voice_router)
    app.include_router(_genie_router())
    app.mount("/", mcp_app)  # serves /mcp; mounted last so REST routes win
    return app


def _genie_router():
    from twiggy.api.chat import router as chat_router

    return chat_router


app = create_app()
