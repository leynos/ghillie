"""Shared fixtures for unit and feature tests."""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
import typing as typ
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import URL, event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from ghillie.bronze import init_bronze_storage
from ghillie.catalogue import init_catalogue_storage
from ghillie.gold import init_gold_storage
from ghillie.logging import get_logger, log_warning
from ghillie.silver import init_silver_storage

if typ.TYPE_CHECKING:
    from sqlalchemy.engine import AdaptedConnection

try:
    from py_pglite import PGliteConfig, PGliteManager

    _PGLITE_AVAILABLE = True
except ImportError:  # pragma: no cover - optional dependency
    _PGLITE_AVAILABLE = False

logger = get_logger(__name__)
_WORKER_PGLITE_URL: pytest.StashKey[str | None] = pytest.StashKey()


class ExternalPostgresUnderXdistError(RuntimeError):
    """Raised when parallel workers would share one external Postgres.

    The fixture drops the ``public`` schema before every test, so workers would
    destroy each other's state. Keeping the diagnostic here leaves the raise
    site a single message object.
    """

    def __init__(self) -> None:
        """Explain the unsafe configuration and the serial command to use."""
        super().__init__(
            "GHILLIE_TEST_DB names an external Postgres, and the fixture resets "
            "its public schema per test, which is unsafe under pytest-xdist. "
            "Run serially, for example: uv run pytest -q tests/"
        )


def _external_postgres_url() -> str | None:
    """Return an explicitly configured Postgres URL, if any.

    ``GHILLIE_TEST_DB`` normally names a backend (``pglite`` or ``sqlite``).
    Setting it to a ``postgresql+asyncpg://`` URL runs the suite against an
    external Postgres instead, which is how the overlapping-transaction tests
    are reproduced without py-pglite.
    """
    value = os.getenv("GHILLIE_TEST_DB", "").strip()
    if value.startswith("postgresql+asyncpg://"):
        return value
    return None


def _should_use_pglite() -> bool:
    """Return True when tests should run against py-pglite Postgres."""
    if _external_postgres_url() is not None:
        return False
    target = os.getenv("GHILLIE_TEST_DB", "auto").lower()
    return target != "sqlite" and _PGLITE_AVAILABLE


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Start a selected worker's server before test setup timeouts begin."""
    if config.option.collectonly or not items:
        return
    # Xdist's controller owns scheduling; only its workers collect tests.
    if getattr(config.option, "numprocesses", None) and not hasattr(
        config, "workerinput"
    ):
        return
    if not any(
        "worker_pglite_url" in getattr(item, "fixturenames", ()) for item in items
    ):
        return
    config.stash[_WORKER_PGLITE_URL] = _provision_worker(config)


def _provision_worker(config: pytest.Config) -> str | None:
    """Respect the selected backend and retain a healthy server until shutdown."""
    required = os.getenv("GHILLIE_TEST_DB", "").lower() == "pglite"
    if required and not _PGLITE_AVAILABLE:
        message = "GHILLIE_TEST_DB=pglite requires py-pglite"
        raise RuntimeError(message)
    if not _should_use_pglite():
        return None

    try:
        with contextlib.ExitStack() as stack:
            url = _start_worker(stack)
            config.add_cleanup(stack.pop_all().close)
    except Exception as exc:
        # Only initial availability may trigger fallback. A failed reset
        # during a test must surface instead of silently changing backend.
        if required:
            raise
        log_warning(
            logger, "py-pglite unavailable, falling back to SQLite", exc_info=exc
        )
        return None
    return url


def _start_worker(stack: contextlib.ExitStack) -> str:
    """Probe a private server before transferring ownership to pytest."""
    tmp_path = Path(
        stack.enter_context(tempfile.TemporaryDirectory(prefix="worker-db-"))
    )
    # Each private directory owns its listener even if workers start together.
    # A free TCP port could be claimed by a peer before Node binds it.
    pglite_config = PGliteConfig(
        socket_path=str(tmp_path / ".s.PGSQL.5432"),
        work_dir=tmp_path / "pglite",
    )
    url = URL.create(
        "postgresql+asyncpg",
        username="postgres",
        password="postgres",  # noqa: S106 - fixed credentials for the private test socket
        database="postgres",
        query={"host": str(tmp_path)},
    ).render_as_string(hide_password=False)
    stack.enter_context(PGliteManager(pglite_config))
    asyncio.run(asyncio.wait_for(_probe_worker(url), timeout=5))
    return url


@pytest.fixture(scope="session")
def worker_pglite_url(pytestconfig: pytest.Config) -> str | None:
    """Share a provisioned server per worker while test pools stay local."""
    return pytestconfig.stash.get(_WORKER_PGLITE_URL, None)


async def _init_all_storage(engine: AsyncEngine) -> None:
    """Initialise bronze, silver, gold, and catalogue storage layers."""
    await init_bronze_storage(engine)
    await init_silver_storage(engine)
    await init_gold_storage(engine)
    await init_catalogue_storage(engine)


async def _setup_external_postgres(url: str) -> AsyncEngine:
    """Create an engine for an external Postgres and initialise storage.

    The ``public`` schema is dropped first so every test starts from an empty
    database. Without that, rows from an earlier test leak into the next one
    and the concurrency tests see state they did not create. This is only
    reached when ``GHILLIE_TEST_DB`` names a URL, so the destructive reset is
    always an explicit opt-in.
    """
    if os.getenv("PYTEST_XDIST_WORKER") is not None:
        raise ExternalPostgresUnderXdistError
    return await _reset_postgres(url)


def _close_local_socket(connection: AdaptedConnection, _record: object) -> None:
    """Close local sockets without waiting for the bridge to disconnect."""
    connection.driver_connection.terminate()


def _local_engine(url: str, *, pooled: bool = False) -> AsyncEngine:
    """Terminate bridge sockets promptly when closing a local pool."""
    # The private bridge cannot negotiate TLS. External URLs keep their defaults.
    engine = create_async_engine(
        url, poolclass=None if pooled else NullPool, connect_args={"ssl": False}
    )
    event.listen(engine.sync_engine, "close", _close_local_socket)
    return engine


async def _probe_worker(url: str) -> None:
    """Detect bridges that omit server_version on the second connection."""
    for _ in range(2):
        engine = _local_engine(url)
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        finally:
            await engine.dispose()


async def _reset_postgres(
    url: str, *, local: bool = False, pooled: bool = False
) -> AsyncEngine:
    """Rebuild the public schema in a database exclusive to this worker."""
    # Synchronous tests use separate asyncio.run calls for seed and read.
    # An asyncpg connection must never cross those event loops.
    engine = (
        _local_engine(url, pooled=pooled)
        if local
        else create_async_engine(url, poolclass=NullPool)
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await connection.execute(text("CREATE SCHEMA public"))
        await _init_all_storage(engine)
    except Exception:
        await engine.dispose()
        raise
    return engine


async def _setup_sqlite(tmp_path: Path) -> AsyncEngine:
    """Create a SQLite engine and initialise all storage layers."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ghillie_test.db'}")
    try:
        await _init_all_storage(engine)
    except Exception:
        await engine.dispose()
        raise
    return engine


@pytest_asyncio.fixture
async def session_factory(
    tmp_path: Path,
    worker_pglite_url: str | None,
    request: pytest.FixtureRequest,
) -> typ.AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Yield a fresh async session factory for the configured test database."""
    external_url = _external_postgres_url()
    if external_url is not None:
        engine = await _setup_external_postgres(external_url)
    elif worker_pglite_url is not None:
        engine = await _reset_postgres(
            worker_pglite_url,
            local=True,
            pooled=pytest_asyncio.is_async_test(request.node),
        )
    else:
        engine = await _setup_sqlite(tmp_path)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()
