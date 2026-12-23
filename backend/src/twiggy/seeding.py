"""Schema migrations and dataset seeding (both idempotent)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from twiggy.config import BACKEND_ROOT
from twiggy.models import Dish, Restaurant

log = logging.getLogger(__name__)
MIGRATIONS_DIR = BACKEND_ROOT / "migrations"
DATA_DIR = BACKEND_ROOT / "data"


async def apply_migrations(engine: AsyncEngine, directory: Path = MIGRATIONS_DIR) -> list[str]:
    applied: list[str] = []
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
        )
        done = {r[0] for r in await conn.execute(text("SELECT version FROM schema_migrations"))}
        for path in sorted(directory.glob("*.sql")):  # noqa: ASYNC240
            if path.stem in done:
                continue
            raw = await conn.get_raw_connection()
            # simple-query protocol: multi-statement script runs atomically
            await raw.driver_connection.execute(path.read_text(encoding="utf-8"))  # type: ignore[union-attr]
            await conn.execute(
                text("INSERT INTO schema_migrations (version) VALUES (:v)"), {"v": path.stem}
            )
            applied.append(path.stem)
            log.info("applied migration %s", path.stem)
    return applied


def _load(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


async def seed_catalog(engine: AsyncEngine, data_dir: Path = DATA_DIR) -> tuple[int, int]:
    """Upsert restaurants and dishes. Ids are preserved exactly as supplied."""
    restaurants = _load(data_dir / "restaurants.json")
    dishes = _load(data_dir / "dishes.json")
    async with engine.begin() as conn:
        for chunk in _chunks(restaurants, 500):
            stmt = insert(Restaurant).values(chunk)
            await conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=[Restaurant.id],
                    set_={c: stmt.excluded[c] for c in chunk[0] if c != "id"},
                )
            )
        for chunk in _chunks(dishes, 500):
            stmt = insert(Dish).values(chunk)
            await conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=[Dish.id],
                    set_={c: stmt.excluded[c] for c in chunk[0] if c != "id"},
                )
            )
    return len(restaurants), len(dishes)


def _chunks(rows: list[dict[str, Any]], n: int) -> list[list[dict[str, Any]]]:
    return [rows[i : i + n] for i in range(0, len(rows), n)]
