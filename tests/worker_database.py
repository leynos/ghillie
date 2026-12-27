"""Own the PGlite process and connections used by worker database tests.

The pytest fixture chooses a backend. This module starts its private PGlite
server, checks two fresh connections, and creates engines whose sockets close
at the end of each session.
"""

from __future__ import annotations

import asyncio
import tempfile
import typing as typ
from pathlib import Path

from sqlalchemy import URL, event, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import contextlib

    from sqlalchemy.engine import AdaptedConnection


def close_local_socket(connection: AdaptedConnection, _record: object) -> None:
    """Terminate a bridge socket before another event loop reuses it."""
    connection.driver_connection.terminate()


def local_engine(url: str) -> AsyncEngine:
    """Create a local engine without TLS or cross-loop connection reuse."""
    engine = create_async_engine(url, poolclass=NullPool, connect_args={"ssl": False})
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


def start_worker(
    stack: contextlib.ExitStack,
    *,
    manager_factory: cabc.Callable[[object], contextlib.AbstractContextManager[object]]
    | None = None,
    probe: cabc.Callable[[str], cabc.Awaitable[None]] | None = None,
) -> str:
    """Start and probe one private PGlite server owned by ``stack``."""
    from py_pglite import PGliteConfig, PGliteManager

    tmp_path = Path(
        stack.enter_context(tempfile.TemporaryDirectory(prefix="worker-db-"))
    )
    # A private socket path avoids the gap between choosing and binding a port.
    config = PGliteConfig(
        socket_path=str(tmp_path / ".s.PGSQL.5432"),
        work_dir=tmp_path / "pglite",
    )
    url = URL.create(
        "postgresql+asyncpg",
        username="postgres",
        password="postgres",  # noqa: S106 - fixed private test credentials
        database="postgres",
        query={"host": str(tmp_path)},
    ).render_as_string(hide_password=False)
    make_manager = manager_factory or PGliteManager
    stack.enter_context(make_manager(config))
    asyncio.run(asyncio.wait_for((probe or probe_worker)(url), timeout=5))
    return url
