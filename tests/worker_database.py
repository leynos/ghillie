"""Own the PGlite process and connections used by worker database tests.

The pytest fixture chooses a backend. This module starts its private PGlite
server, checks two fresh connections, and creates engines whose sockets close
at the end of each session.
"""

from __future__ import annotations

import asyncio
import dataclasses
import tempfile
import typing as typ
from functools import partial
from pathlib import Path

from sqlalchemy import URL, event, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import contextlib

    from py_pglite import PGliteConfig, PGliteManager
    from py_pglite.worker import Endpoint, WorkerDatabase
    from sqlalchemy.engine import AdaptedConnection


DEFAULT_RECYCLE_AFTER = 400


def close_local_socket(connection: AdaptedConnection, _record: object) -> None:
    """Terminate a bridge socket before another event loop reuses it."""
    connection.driver_connection.terminate()


def local_engine(url: str) -> AsyncEngine:
    """Create a local engine without TLS or cross-loop connection reuse."""
    engine = create_async_engine(
        url,
        poolclass=NullPool,
        connect_args={
            "ssl": False,
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
        },
    )
    event.listen(engine.sync_engine, "close", close_local_socket)
    return engine


async def probe_worker(
    url: str,
    *,
    engine_factory: cabc.Callable[[str], AsyncEngine] | None = None,
) -> None:
    """Require two new connections to the worker's own listener."""
    make_engine = engine_factory or local_engine
    for _ in range(2):
        engine = make_engine(url)
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        finally:
            await engine.dispose()


@dataclasses.dataclass(frozen=True)
class Worker:
    """Keep the session URL stable while Phlump replaces generations."""

    url: str
    database: WorkerDatabase


def _url(directory: Path) -> str:
    """Use libpq's host-directory convention for PostgreSQL Unix sockets."""
    return URL.create(
        "postgresql+asyncpg",
        username="postgres",
        password="postgres",  # noqa: S106 - fixed private test credentials
        database="postgres",
        query={"host": str(directory)},
    ).render_as_string(hide_password=False)


@dataclasses.dataclass(frozen=True)
class WorkerBridge:
    """Pair a substitute listener factory with its matching readiness probe."""

    manager_factory: cabc.Callable[[PGliteConfig], PGliteManager]
    probe: cabc.Callable[[str], cabc.Awaitable[None]]


def start_worker(
    stack: contextlib.ExitStack,
    *,
    bridge: WorkerBridge | None = None,
    recycle_after: int = DEFAULT_RECYCLE_AFTER,
    dependency_offline: bool = False,
) -> Worker:
    """Prime one Phlump owner and preserve the session-scoped URL contract."""
    from py_pglite import PGliteConfig, PGliteManager
    from py_pglite.worker import WorkerDatabase

    if bridge is None:
        bridge = WorkerBridge(PGliteManager, probe_worker)
    directory = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="gh-")))
    current = directory / "current"

    async def ready(endpoint: Endpoint) -> None:
        """Publish a generation only after two fresh connections succeed."""
        await asyncio.wait_for(bridge.probe(_url(endpoint.directory)), timeout=5)
        # Existing session-scoped URL consumers must see the new socket.
        pending = directory / "pending"
        pending.symlink_to(endpoint.directory, target_is_directory=True)
        pending.replace(current)

    database = WorkerDatabase(
        probe=ready,
        manager_factory=bridge.manager_factory,
        config_factory=partial(PGliteConfig, dependency_offline=dependency_offline),
        recycle_after=recycle_after,
    )
    stack.callback(database.close)
    asyncio.run(database.start())
    return Worker(_url(current), database)
