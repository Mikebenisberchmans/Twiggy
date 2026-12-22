"""Background worker that drives the order lifecycle.

DB-backed (``orders.next_transition_at``) rather than in-memory timers, so it survives restarts
and is safe to run on several instances (SKIP LOCKED). Reads also catch up lazily, so correctness
never depends on the worker being alive.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random

from twiggy.config import get_settings
from twiggy.db import run_tx
from twiggy.services import orders

log = logging.getLogger(__name__)


async def run_simulator(stop: asyncio.Event) -> None:
    s = get_settings()
    failures = 0
    while not stop.is_set():
        try:
            await run_tx(orders.advance_due_orders, attempts=1)
            failures = 0
            delay = s.sim_tick_seconds
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # keep the worker alive; back off exponentially with jitter
            failures += 1
            delay = min(30.0, s.sim_tick_seconds * 2**failures) * random.uniform(0.8, 1.2)
            log.warning("simulator tick failed (%s); retrying in %.1fs", exc, delay)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=delay)
