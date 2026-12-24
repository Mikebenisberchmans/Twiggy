"""Test harness: real Postgres (twiggy_test), real FastAPI app, real MCP stack over ASGI."""

from __future__ import annotations

import json
import os

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://postgres:sahayanithya@localhost:5432/twiggy_test"
)
os.environ["SIM_ENABLED"] = "false"
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-123"
os.environ["EVAL_TOKEN_RATE_PER_MINUTE"] = "100000"

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

from twiggy import db
from twiggy.main import create_app
from twiggy.seeding import apply_migrations, seed_catalog
from twiggy.services import weather

DATA = Path(__file__).resolve().parents[1] / "data"
RESTAURANTS = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text())}
DISHES = json.loads((DATA / "dishes.json").read_text())


@pytest_asyncio.fixture(scope="session")
async def app():
    engine = db.init_engine()
    await apply_migrations(engine)
    await seed_catalog(engine)
    await db.dispose_engine()
    application = create_app()
    async with LifespanManager(application):
        yield application


@pytest_asyncio.fixture(scope="session")
async def http(app) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


@pytest.fixture(autouse=True)
def no_real_weather(monkeypatch):
    """Tests never reach Open-Meteo: it is "down" unless a test says otherwise."""

    async def down(*args, **kwargs):
        raise httpx.ConnectError("no network in tests")

    weather.clear_cache()
    monkeypatch.setattr(weather, "_get_json", down)
    yield
    weather.clear_cache()


class TestUser:
    def __init__(self, http: httpx.AsyncClient, app: Any, token: str, profile: dict) -> None:
        self.http, self.app, self.token, self.profile = http, app, token, profile
        self.headers = {"Authorization": f"Bearer {token}"}

    async def get(self, url: str, **kw):
        return await self.http.get(url, headers=self.headers, **kw)

    async def post(self, url: str, json: dict | None = None):
        return await self.http.post(url, headers=self.headers, json=json)

    def mcp(self, token: str | None = None) -> Client:
        return mcp_client(self.app, token or self.token)

    async def tool(self, name: str, args: dict | None = None) -> dict:
        """Call an MCP tool; return structured content, or {'error': ...} on a tool error."""
        async with self.mcp() as c:
            try:
                r = await c.call_tool(name, args or {})
                return r.structured_content
            except ToolError as exc:
                return json.loads(str(exc))


def mcp_client(app: Any, token: str | None) -> Client:
    def factory(headers=None, timeout=None, auth=None, **kwargs):
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers=headers,
            timeout=timeout or httpx2.Timeout(30.0), auth=auth, **kwargs,
        )  # fmt: skip

    return Client(
        StreamableHttpTransport("http://test/mcp", auth=token, httpx_client_factory=factory)
    )


@pytest.fixture
def make_user(http, app):
    async def _make(diet="veg", allergens=(), city="Bengaluru", budget=5000) -> TestUser:
        profile = {"diet": diet, "allergens": list(allergens), "city": city, "budget": budget}
        r = await http.post("/api/eval/token", json=profile)
        assert r.status_code == 200, r.text
        return TestUser(http, app, r.json()["token"], profile)

    return _make


def open_restaurants(city: str) -> list[dict]:
    return [r for r in RESTAURANTS.values() if r["city"] == city and r["is_open"]]


def find_dish(city: str, **want: Any) -> dict:
    """First dish in an open restaurant of `city` matching all `want` predicates."""
    ids = {r["id"] for r in open_restaurants(city)}
    for d in DISHES:
        if d["restaurant_id"] not in ids:
            continue
        if all((v(d[k]) if callable(v) else d[k] == v) for k, v in want.items()):
            return d
    raise LookupError(f"no dish for {city} {want}")
