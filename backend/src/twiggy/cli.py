"""Console entry points: twiggy-migrate, twiggy-seed, twiggy-serve."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from twiggy import db
from twiggy.config import get_settings
from twiggy.seeding import DATA_DIR, apply_migrations, seed_catalog


def _logging() -> None:
    logging.basicConfig(
        level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )


def migrate() -> None:
    _logging()

    async def _run() -> None:
        engine = db.init_engine()
        try:
            applied = await apply_migrations(engine)
            print(f"migrations applied: {applied or 'none (up to date)'}")
        finally:
            await db.dispose_engine()

    asyncio.run(_run())


def seed() -> None:
    _logging()
    ap = argparse.ArgumentParser(description="Seed restaurants and dishes (idempotent)")
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--no-migrate", action="store_true")
    args = ap.parse_args()

    async def _run() -> None:
        engine = db.init_engine()
        try:
            if not args.no_migrate:
                await apply_migrations(engine)
            r, d = await seed_catalog(engine, args.data_dir)
            print(f"seeded {r} restaurants and {d} dishes")
        finally:
            await db.dispose_engine()

    asyncio.run(_run())


def serve() -> None:
    import uvicorn

    _logging()
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--reload", action="store_true")
    args = ap.parse_args()
    uvicorn.run("twiggy.main:app", host=args.host, port=args.port, reload=args.reload)
