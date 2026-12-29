"""Provide isolated database sessions to unit and feature tests.

During collection each xdist worker starts one private PGlite Unix listener.
The session_factory fixture resets its schema before each test. Set
GHILLIE_TEST_DB to pglite to propagate startup errors, sqlite to skip startup,
or a disposable Postgres URL to run serially. Automatic selection falls back
to SQLite on startup failure.

The tests/slow_worker.py plugin injects a delayed starter through WORKER_START.
Tests in tests/unit/test_conftest_external_postgres.py exercise the selection,
lifecycle, and reset contracts.
"""

from __future__ import annotations

import collections.abc as cabc
import contextlib
import importlib.util
import os
import typing as typ

import pytest
import pytest_asyncio
from sqlalchemy import text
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
from tests import worker_database

_PGLITE_AVAILABLE = importlib.util.find_spec("py_pglite") is not None

if typ.TYPE_CHECKING:
    from pathlib import Path

logger = get_logger(__name__)
WORKER_START = pytest.StashKey[
    cabc.Callable[[contextlib.ExitStack], worker_database.Worker]
]()
_WORKER_PGLITE_URL: pytest.StashKey[worker_database.Worker | None] = pytest.StashKey()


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
    if not any("worker_pglite" in getattr(item, "fixturenames", ()) for item in items):
        return
    config.stash[_WORKER_PGLITE_URL] = _provision_worker(config)


def start_configured_worker(
    stack: contextlib.ExitStack,
    *,
    recycle_after: int = worker_database.DEFAULT_RECYCLE_AFTER,
) -> worker_database.Worker:
    """Apply the test environment's dependency policy to each private worker."""
    return worker_database.start_worker(
        stack,
        recycle_after=recycle_after,
        dependency_offline=os.getenv("GHILLIE_PGLITE_OFFLINE") == "1",
    )


def _provision_worker(config: pytest.Config) -> worker_database.Worker | None:
    """Respect the selected backend and retain a healthy server until shutdown."""
    required = os.getenv("GHILLIE_TEST_DB", "").lower() == "pglite"
    if required and not _PGLITE_AVAILABLE:
        message = "GHILLIE_TEST_DB=pglite requires py-pglite"
        raise RuntimeError(message)
    if not _should_use_pglite():
        return None

    try:
        with contextlib.ExitStack() as stack:
            start = config.stash.get(WORKER_START, start_configured_worker)
            worker = start(stack)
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
    return worker


@pytest.fixture(scope="session")
def external_postgres_url() -> str | None:
    """Expose the configured external database for tests needing MVCC."""
    return _external_postgres_url()


@pytest.fixture(scope="session")
def worker_pglite(pytestconfig: pytest.Config) -> worker_database.Worker | None:
    """Share a provisioned server per worker while test pools stay local."""
    if _WORKER_PGLITE_URL not in pytestconfig.stash:
        pytestconfig.stash[_WORKER_PGLITE_URL] = _provision_worker(pytestconfig)
    return pytestconfig.stash[_WORKER_PGLITE_URL]


@pytest.fixture(scope="session")
def worker_pglite_url(worker_pglite: worker_database.Worker | None) -> str | None:
    """Expose the stable socket URL to consumers that only need a connection."""
    return worker_pglite.url if worker_pglite else None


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
    return await _reset_postgres(create_async_engine(url, poolclass=NullPool))


async def _reset_postgres(engine: AsyncEngine) -> AsyncEngine:
    """Rebuild the public schema on a caller-selected engine.

    The caller chooses local socket or external PostgreSQL connections. Local
    engines use unpooled connections so they cannot cross event loops.
    """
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


@contextlib.asynccontextmanager
async def session_scope(
    tmp_path: Path,
    worker: worker_database.Worker | None,
) -> typ.AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Yield a fresh async session factory for the configured test database."""
    async with contextlib.AsyncExitStack() as stack:
        external_url = _external_postgres_url()
        if external_url is not None:
            engine = await _setup_external_postgres(external_url)
        elif worker is not None:
            await stack.enter_async_context(worker.database.lease())
            engine = await _reset_postgres(worker_database.local_engine(worker.url))
        else:
            engine = await _setup_sqlite(tmp_path)

        stack.push_async_callback(engine.dispose)
        yield async_sessionmaker(engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def session_factory(
    tmp_path: Path,
    worker_pglite: worker_database.Worker | None,
) -> typ.AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Hold the selected worker's lease through session engine disposal."""
    async with session_scope(tmp_path, worker_pglite) as factory:
        yield factory
