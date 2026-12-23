"""Async SQLAlchemy engine/session management with transient-error retries.

Design notes
------------
* ``run_tx`` is the single entry point for database work. It opens a session, runs the callback,
  commits, and retries the *whole unit of work* with exponential backoff + jitter when Postgres
  reports a transient failure (serialization failure, deadlock, dropped connection, pool
  exhaustion, server restart).
* Retrying is only safe when the previous attempt definitely did not commit. Errors raised while
  the callback runs always qualify (the transaction is rolled back). Errors raised *at COMMIT*
  qualify only when Postgres says the commit failed (``40001``/``40P01``); a connection lost
  mid-COMMIT is ambiguous, so it is surfaced rather than replayed.
* Works with Supabase: direct (5432) and pooled (6543, pgbouncer transaction mode) URLs are both
  accepted; for the pooler, prepared statements are disabled.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from twiggy.config import get_settings

log = logging.getLogger(__name__)
T = TypeVar("T")

# SQLSTATEs that mean "the statement/transaction definitely did not take effect, try again".
_RETRYABLE_SQLSTATES = {
    "40001",  # serialization_failure
    "40P01",  # deadlock_detected
    "57P01",  # admin_shutdown (server restarting)
    "57P03",  # cannot_connect_now
    "53300",  # too_many_connections
    "08000",
    "08001",
    "08003",
    "08004",
    "08006",
}
_DEFINITE_COMMIT_FAILURES = {"40001", "40P01"}


def normalize_database_url(url: str) -> tuple[str, dict[str, Any]]:
    """Turn a Supabase/Heroku style URL into an asyncpg SQLAlchemy URL + connect_args."""
    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme in {"postgres", "postgresql"}:
        scheme = "postgresql+asyncpg"
    query = dict(parse_qsl(parts.query))
    connect_args: dict[str, Any] = {}

    sslmode = query.pop("sslmode", None)
    ssl = query.pop("ssl", None)
    if sslmode and sslmode != "disable":
        connect_args["ssl"] = sslmode if sslmode != "prefer" else "prefer"
    elif ssl in {"true", "1", "require"}:
        connect_args["ssl"] = "require"
    query.pop("pgbouncer", None)

    host = parts.hostname or ""
    if parts.port == 6543 or "pooler.supabase" in host:
        # pgbouncer in transaction mode cannot serve named prepared statements.
        connect_args["statement_cache_size"] = 0
        query["prepared_statement_cache_size"] = "0"
        # Supabase pooler requires TLS.
        connect_args.setdefault("ssl", "require")
    elif host.endswith(".supabase.co"):
        connect_args.setdefault("ssl", "require")

    new = urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    return new, connect_args


def _sqlstate(exc: BaseException | None) -> str | None:
    seen = 0
    while exc is not None and seen < 4:
        code = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
        if code:
            return str(code)
        exc = exc.__cause__ or getattr(exc, "orig", None)
        seen += 1
    return None


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, SATimeoutError | OperationalError | InterfaceError | ConnectionError):
        return True
    if isinstance(exc, DBAPIError):
        if exc.connection_invalidated:
            return True
        return _sqlstate(exc) in _RETRYABLE_SQLSTATES
    return isinstance(exc, OSError | TimeoutError)


_engine: AsyncEngine | None = None
_factory: async_sessionmaker[AsyncSession] | None = None


def init_engine(url: str | None = None) -> AsyncEngine:
    global _engine, _factory
    settings = get_settings()
    final_url, connect_args = normalize_database_url(url or settings.database_url)
    connect_args.setdefault("command_timeout", settings.db_command_timeout_seconds)
    connect_args.setdefault("timeout", settings.db_connect_timeout_seconds)
    _engine = create_async_engine(
        final_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=600,
        connect_args=connect_args,
    )
    _factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_engine() -> AsyncEngine:
    if _engine is None:
        init_engine()
    assert _engine is not None
    return _engine


def session_factory() -> async_sessionmaker[AsyncSession]:
    if _factory is None:
        init_engine()
    assert _factory is not None
    return _factory


async def dispose_engine() -> None:
    global _engine, _factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _factory = None


async def run_tx[T](
    fn: Callable[[AsyncSession], Awaitable[T]],
    *,
    attempts: int | None = None,
) -> T:
    """Run ``fn`` in one transaction, retrying transient failures with exponential backoff."""
    settings = get_settings()
    max_attempts = attempts or settings.db_retry_attempts
    committed_uncertain = False

    def _should_retry(exc: BaseException) -> bool:
        return (not committed_uncertain) and is_transient(exc)

    async for attempt in AsyncRetrying(
        retry=retry_if_exception(_should_retry),
        wait=wait_exponential_jitter(initial=0.1, max=2.0, jitter=0.1),
        stop=stop_after_attempt(max_attempts),
        reraise=True,
        before_sleep=lambda rs: log.warning(
            "transient DB error (attempt %s): %s",
            rs.attempt_number,
            rs.outcome.exception() if rs.outcome else None,
        ),
    ):
        with attempt:
            committed_uncertain = False
            async with session_factory()() as session:
                result = await fn(session)
                try:
                    await session.commit()
                except BaseException as exc:
                    if _sqlstate(exc) not in _DEFINITE_COMMIT_FAILURES:
                        committed_uncertain = True
                    raise
                return result
    raise RuntimeError("unreachable")  # pragma: no cover


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Plain session without retries (used by background workers that own their retry loop)."""
    async with session_factory()() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
