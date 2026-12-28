"""Guard tests for the external-Postgres test fixture."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import inspect
import os
import typing as typ
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from tests import conftest, worker_database

_UNREACHABLE_URL = "postgresql+asyncpg://postgres:postgres@127.0.0.1:1/ghillie_test"

# A table that no storage layer creates, so its absence after setup proves the
# reset dropped pre-existing state rather than merely adding tables.
_RESET_PROBE_TABLE = "reset_probe"


def _worker_fixture() -> typ.Callable[[pytest.Config], worker_database.Worker | None]:
    """Return the fixture's undecorated function for direct contract tests."""
    wrapped = inspect.unwrap(
        typ.cast("typ.Callable[..., object]", conftest.worker_pglite)
    )
    return typ.cast(
        "typ.Callable[[pytest.Config], worker_database.Worker | None]", wrapped
    )


def _session_factory_fixture() -> typ.Callable[..., typ.AsyncIterator[object]]:
    """Return the session fixture for setup-error contract tests."""
    wrapped = inspect.unwrap(
        typ.cast("typ.Callable[..., object]", conftest.session_factory)
    )
    return typ.cast("typ.Callable[..., typ.AsyncIterator[object]]", wrapped)


def test_collection_ignores_items_without_fixtures() -> None:
    """Plugins can collect plain items without pytest's function fixture API."""
    config = mock.Mock(spec=pytest.Config)
    config.option = argparse.Namespace(collectonly=False, numprocesses=0)
    conftest.pytest_collection_modifyitems(config, [mock.Mock(spec=pytest.Item)])
    config.add_cleanup.assert_not_called()


def test_worker_fixture_provisions_once_when_stash_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker requested after collection still gets one backend decision."""
    config = mock.Mock(spec=pytest.Config)
    config.stash = pytest.Stash()
    provision = mock.Mock(return_value=None)
    monkeypatch.setattr(conftest, "_provision_worker", provision)

    fixture = _worker_fixture()
    assert fixture(config) is None, "the dynamic request should select SQLite"
    assert fixture(config) is None, "the repeat must reuse the cached SQLite decision"

    provision.assert_called_once_with(config)
    assert conftest._WORKER_PGLITE_URL in config.stash, (
        "the None backend decision must be cached in the worker stash"
    )


def test_worker_fixture_propagates_required_backend_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On-demand strict backend startup errors must reach the requesting test."""
    config = mock.Mock(spec=pytest.Config)
    config.stash = pytest.Stash()
    monkeypatch.setenv("GHILLIE_TEST_DB", "pglite")
    provision = mock.Mock(side_effect=RuntimeError("PGlite is unavailable"))
    monkeypatch.setattr(conftest, "_provision_worker", provision)

    with pytest.raises(RuntimeError, match="PGlite is unavailable"):
        _worker_fixture()(config)

    provision.assert_called_once_with(config)
    assert conftest._WORKER_PGLITE_URL not in config.stash, (
        "a failed required backend must not be cached as a usable fallback"
    )


def test_required_pglite_selection_fails_when_dependency_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit PGlite selection must not silently choose SQLite."""
    config = mock.Mock(spec=pytest.Config)
    config.stash = pytest.Stash()
    monkeypatch.setenv("GHILLIE_TEST_DB", "pglite")
    monkeypatch.setattr(conftest, "_PGLITE_AVAILABLE", False)

    with pytest.raises(RuntimeError, match="requires py-pglite"):
        conftest._provision_worker(config)

    config.add_cleanup.assert_not_called()


def test_disabled_pglite_selection_does_not_start_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A selected non-PGlite backend bypasses the worker lifecycle."""
    config = mock.Mock(spec=pytest.Config)
    config.stash = pytest.Stash()
    start_worker = mock.Mock(return_value="unused")
    config.stash[conftest.WORKER_START] = start_worker
    monkeypatch.setenv("GHILLIE_TEST_DB", "auto")
    monkeypatch.setattr(conftest, "_PGLITE_AVAILABLE", True)
    monkeypatch.setattr(conftest, "_should_use_pglite", lambda: False)

    assert conftest._provision_worker(config) is None, (
        "disabled PGlite must not return a worker URL"
    )

    start_worker.assert_not_called()
    config.add_cleanup.assert_not_called()


def test_required_pglite_startup_failure_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicitly required worker failure must propagate to collection."""
    config = mock.Mock(spec=pytest.Config)
    config.stash = pytest.Stash()
    monkeypatch.setenv("GHILLIE_TEST_DB", "pglite")
    monkeypatch.setattr(conftest, "_PGLITE_AVAILABLE", True)
    start_worker = mock.Mock(side_effect=OSError("listener did not start"))
    config.stash[conftest.WORKER_START] = start_worker

    with pytest.raises(OSError, match="listener did not start"):
        conftest._provision_worker(config)

    start_worker.assert_called_once()
    config.add_cleanup.assert_not_called()


def test_automatic_pglite_startup_failure_logs_sqlite_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Automatic mode falls back only after an initial worker startup error."""
    config = mock.Mock(spec=pytest.Config)
    config.stash = pytest.Stash()
    monkeypatch.setenv("GHILLIE_TEST_DB", "auto")
    monkeypatch.setattr(conftest, "_PGLITE_AVAILABLE", True)
    start_worker = mock.Mock(side_effect=OSError("listener did not start"))
    warning = mock.Mock()
    config.stash[conftest.WORKER_START] = start_worker
    monkeypatch.setattr(conftest, "log_warning", warning)

    assert conftest._provision_worker(config) is None, (
        "automatic startup failure must select SQLite"
    )

    start_worker.assert_called_once()
    warning.assert_called_once()
    assert "falling back to SQLite" in warning.call_args.args[1], (
        "the warning must identify SQLite fallback"
    )
    config.add_cleanup.assert_not_called()


def test_local_worker_engine_disables_tls_and_connection_pooling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Local bridge engines use socket-only, event-loop-local connections."""
    original_create = worker_database.create_async_engine
    observed: dict[str, object] = {}

    def create_engine(
        url: str, *, connect_args: dict[str, object], poolclass: type[NullPool]
    ) -> AsyncEngine:
        """Observe connection options and build the actual engine."""
        observed.update(connect_args=connect_args, poolclass=poolclass)
        return original_create(url, connect_args=connect_args, poolclass=poolclass)

    monkeypatch.setattr(worker_database, "create_async_engine", create_engine)
    engine = worker_database.local_engine("sqlite+aiosqlite://")

    try:
        assert observed["connect_args"] == {
            "ssl": False,
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
        }, "the private bridge must not attempt TLS"
        assert observed["poolclass"] is NullPool, (
            "local sockets cannot move between asyncio event loops"
        )
        assert isinstance(engine.sync_engine.pool, NullPool), (
            "the local engine must actually use NullPool"
        )
    finally:
        asyncio.run(engine.dispose())


@pytest.mark.asyncio
async def test_session_factory_propagates_local_schema_reset_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed PostgreSQL reset cannot silently switch to SQLite."""
    local_engine = mock.Mock(spec=AsyncEngine)
    reset = mock.AsyncMock(side_effect=OSError("schema reset failed"))
    sqlite_setup = mock.AsyncMock(return_value=mock.Mock(spec=AsyncEngine))
    monkeypatch.setenv("GHILLIE_TEST_DB", "pglite")
    monkeypatch.setattr(
        worker_database, "local_engine", mock.Mock(return_value=local_engine)
    )
    monkeypatch.setattr(conftest, "_reset_postgres", reset)
    monkeypatch.setattr(conftest, "_setup_sqlite", sqlite_setup)

    session_factory = _session_factory_fixture()(
        tmp_path,
        worker_database.Worker("postgresql+asyncpg://worker", mock.MagicMock()),
    )
    with pytest.raises(OSError, match="schema reset failed"):
        await anext(session_factory)

    reset.assert_awaited_once_with(local_engine)
    sqlite_setup.assert_not_awaited()


def test_successful_worker_start_registers_manager_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The backend policy transfers its live server cleanup to pytest."""
    config = mock.Mock(spec=pytest.Config)
    config.stash = pytest.Stash()
    manager = mock.MagicMock()
    manager.__enter__.return_value = manager

    def start_worker(stack: contextlib.ExitStack) -> worker_database.Worker:
        """Attach a manager whose cleanup can be checked."""
        stack.enter_context(manager)
        return worker_database.Worker("postgresql+asyncpg://worker", manager)

    config.stash[conftest.WORKER_START] = start_worker
    monkeypatch.setenv("GHILLIE_TEST_DB", "pglite")
    monkeypatch.setattr(conftest, "_PGLITE_AVAILABLE", True)

    worker = conftest._provision_worker(config)
    assert worker is not None, "a successful start should retain its owner"
    assert worker.url == "postgresql+asyncpg://worker", (
        "pytest should retain the selected worker URL"
    )

    config.add_cleanup.assert_called_once()
    config.add_cleanup.call_args.args[0]()
    manager.__exit__.assert_called_once()


@pytest.mark.skipif(
    os.getenv("GHILLIE_TEST_DB", "").lower() != "pglite",
    reason="Only the strict worker check requires Node.js and PGlite",
)
@pytest.mark.timeout(1)
def test_slow_worker_start_precedes_test_timeout(worker_pglite_url: str | None) -> None:
    """The dedicated CI plugin delays real startup beyond this test's budget."""
    assert worker_pglite_url is not None, "strict startup must provide the worker URL"


@pytest.mark.parametrize("mode", ["selection", "collect-only", "controller"])
def test_unrun_database_fixtures_do_not_start_pglite(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Only workers collecting selected database tests provision PGlite."""
    config = mock.Mock(spec=pytest.Config)
    config.option = argparse.Namespace(
        collectonly=mode == "collect-only",
        numprocesses=2 if mode == "controller" else 0,
    )
    item = mock.Mock(spec=pytest.Function)
    item.fixturenames = (
        [] if mode == "selection" else ["worker_pglite_url", "worker_pglite"]
    )
    provision = mock.Mock()
    monkeypatch.setattr(conftest, "_provision_worker", provision)
    conftest.pytest_collection_modifyitems(config, [item])
    provision.assert_not_called()


async def _seed_reset_probe(url: str) -> None:
    """Create the marker table the reset must remove."""
    engine = conftest.create_async_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(f"CREATE TABLE {_RESET_PROBE_TABLE} (id integer)")
            )
    finally:
        await engine.dispose()


async def _public_tables(engine: AsyncEngine) -> set[str]:
    """Read the public table names without changing them."""
    async with engine.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public'"
            )
        )
        return {str(row[0]) for row in rows}


async def _exercise_serial_setup(url: str) -> set[str]:
    """Seed a marker, run the fixture's setup, and return the tables it leaves."""
    await _seed_reset_probe(url)
    engine = await conftest._setup_external_postgres(url)
    try:
        return await _public_tables(engine)
    finally:
        await engine.dispose()


def test_external_postgres_setup_raises_under_xdist_before_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fixture refuses a shared schema before it opens any connection.

    The URL points at a closed port, so reaching the engine at all would fail
    with a connection error rather than the guard's diagnostic.
    """
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    created: list[tuple[object, ...]] = []

    def _record_engine(*args: object, **kwargs: object) -> object:
        """Record any engine construction, which the guard must never reach."""
        created.append(args)
        return object()

    monkeypatch.setattr(conftest, "create_async_engine", _record_engine)

    with pytest.raises(conftest.ExternalPostgresUnderXdistError):
        asyncio.run(conftest._setup_external_postgres(_UNREACHABLE_URL))

    assert created == [], "The guard must raise before any engine is created"


@pytest.mark.skipif(
    conftest._external_postgres_url() is None,
    reason="needs GHILLIE_TEST_DB pointing at a disposable Postgres",
)
@pytest.mark.skipif(
    os.getenv("PYTEST_XDIST_WORKER") is not None,
    reason="the external Postgres fixture resets a shared schema; run serially",
)
def test_external_postgres_setup_works_serially() -> None:
    """A serial run drops seeded state and initializes both storages."""
    url = conftest._external_postgres_url()
    assert url is not None, "The skip guard guarantees a URL"

    tables = asyncio.run(_exercise_serial_setup(url))

    assert _RESET_PROBE_TABLE not in tables, (
        "Setup must drop the schema, removing the seeded marker table"
    )
    assert {"estates", "repositories"} <= tables, (
        "Setup must initialize the catalogue and Silver storage tables"
    )


@pytest.fixture(scope="session")
def worker_server(worker_pglite_url: str | None) -> str | None:
    """Require a session lifetime through pytest scope checking."""
    return worker_pglite_url


@pytest.fixture
def forbid_second_start(
    worker_server: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail on per-test launches even when the worker fell back to SQLite."""

    def fail_start(_manager: object) -> typ.Never:
        """Bypass the optional backend's ordinary exception handler."""
        pytest.fail("session_factory started a second PGlite server")

    if conftest._PGLITE_AVAILABLE:
        monkeypatch.setattr(worker_database, "start_worker", fail_start)


@pytest.mark.usefixtures("forbid_second_start")
@pytest.mark.asyncio
@pytest.mark.parametrize("attempt", [1, 2])
async def test_worker_reuses_server_but_resets_schema(
    session_factory: async_sessionmaker[AsyncSession],
    worker_server: str | None,
    external_postgres_url: str | None,
    attempt: int,
) -> None:
    """A committed table must disappear between uses of the same server."""
    if os.getenv("GHILLIE_TEST_DB", "").lower() == "pglite":
        assert worker_server is not None, (
            "explicit PGlite selection fell back to SQLite"
        )
    if worker_server is None and external_postgres_url is None:
        pytest.skip("SQLite fallback does not exercise PostgreSQL schema reset")
    async with session_factory() as session:
        engine = session.bind
        assert isinstance(engine, AsyncEngine), (
            "the session must have a database engine"
        )
        if worker_server is not None:
            assert engine.url.render_as_string(hide_password=False) == worker_server, (
                "the same worker must reuse its server"
            )
        else:
            assert external_postgres_url is not None, (
                "the external backend requires a URL"
            )
            assert make_url(engine.url) == make_url(external_postgres_url), (
                "the external fixture must use its configured database URL"
            )
        assert _RESET_PROBE_TABLE not in await _public_tables(engine), (
            "the reset must remove the previous marker table"
        )
        await session.execute(text("CREATE TABLE reset_probe (id integer)"))
        await session.execute(
            text("INSERT INTO reset_probe VALUES (:id)"), {"id": attempt}
        )
        await session.commit()


@pytest.mark.asyncio
async def test_worker_probe_reconnects_without_initialising_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both probes must open new connections and issue only a read."""
    statements: list[str] = []
    connections: list[object] = []

    def capture(connection: object, _record: object) -> None:
        """Retain the underlying connection so its identity cannot be recycled."""
        connections.append(connection)

    def record(
        _connection: object, _cursor: object, statement: str, *_args: object
    ) -> None:
        """Record all SQL issued by the availability check."""
        statements.append(statement)

    def local_engine(url: str) -> AsyncEngine:
        """Use SQLite to observe the probe independently of PGlite availability."""
        engine = conftest.create_async_engine(url)
        event.listen(engine.sync_engine, "connect", capture)
        event.listen(engine.sync_engine, "before_cursor_execute", record)
        return engine

    monkeypatch.setattr(worker_database, "local_engine", local_engine)
    await worker_database.probe_worker("sqlite+aiosqlite://")
    assert statements == ["SELECT 1", "SELECT 1"], (
        "each probe should issue exactly one read"
    )
    assert len(connections) == 2, "the probe requires two connections"
    assert connections[0] is not connections[1], "the second connection must be fresh"


@pytest.mark.asyncio
async def test_worker_probe_disposes_engine_when_second_connection_fails() -> None:
    """A failed reconnect must dispose both the failed and earlier engines."""
    disposed: list[int] = []

    class ProbeEngine:
        """Record disposal independently for each probe attempt."""

        def __init__(self, ordinal: int) -> None:
            """Select the connection attempt to model."""
            self.ordinal = ordinal

        def connect(self) -> object:
            """Refuse the second connection before entering its context."""
            if self.ordinal == 2:
                raise ConnectionRefusedError
            return self._connection()

        @contextlib.asynccontextmanager
        async def _connection(self) -> typ.AsyncIterator[object]:
            """Allow a successful first probe."""
            yield mock.Mock(execute=mock.AsyncMock())

        async def dispose(self) -> None:
            """Record cleanup even after a refused connection."""
            disposed.append(self.ordinal)

    engines = [ProbeEngine(1), ProbeEngine(2)]

    def engine_factory(_url: str) -> AsyncEngine:
        """Return the next instrumented probe engine."""
        return typ.cast("AsyncEngine", engines.pop(0))

    with pytest.raises(ConnectionRefusedError):
        await worker_database.probe_worker(
            "postgresql+asyncpg://unused", engine_factory=engine_factory
        )

    assert disposed == [1, 2], "every probe engine must be disposed on failure"


@pytest.mark.skipif(not conftest._PGLITE_AVAILABLE, reason="requires py-pglite")
def test_workers_use_private_socket_directories() -> None:
    """Two workers sharing a PostgreSQL port number must have distinct listeners."""
    managers = [mock.MagicMock(), mock.MagicMock()]
    manager_factory = mock.Mock(side_effect=managers)

    async def probe(_url: str) -> None:
        """Skip network access when inspecting the private paths."""

    with contextlib.ExitStack() as stack:
        urls = [
            make_url(
                worker_database.start_worker(
                    stack,
                    bridge=worker_database.WorkerBridge(manager_factory, probe),
                ).url
            )
            for _ in range(2)
        ]
        directories = [Path(str(url.query.get("host", ""))) for url in urls]
        assert len(set(directories)) == 2, "workers must never share a socket"
        for directory, call in zip(
            directories, manager_factory.call_args_list, strict=True
        ):
            config = call.args[0]
            assert directory.is_dir(), "the private directory must survive startup"
            assert (
                Path(config.socket_path).resolve()
                == directory.resolve() / ".s.PGSQL.5432"
            ), "the client and server must use the same worker directory"
    assert not any(path.exists() for path in directories), "worker sockets must close"


@pytest.mark.skipif(not conftest._PGLITE_AVAILABLE, reason="requires py-pglite")
def test_worker_start_timeout_closes_the_entered_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timed-out connection probe releases the server through its stack."""
    manager = mock.MagicMock()
    manager.__enter__.return_value = manager

    async def probe(_url: str) -> None:
        """Keep the readiness probe pending until cancelled."""
        await asyncio.Event().wait()

    async def expire(
        awaitable: typ.Coroutine[object, object, None], timeout: float
    ) -> typ.NoReturn:
        """Trigger the deadline without spending five seconds waiting."""
        assert timeout == 5, "startup must keep a bounded readiness wait"
        awaitable.close()
        raise TimeoutError

    monkeypatch.setattr(worker_database.asyncio, "wait_for", expire)

    with pytest.raises(TimeoutError), contextlib.ExitStack() as stack:
        worker_database.start_worker(
            stack,
            bridge=worker_database.WorkerBridge(lambda _config: manager, probe),
        )

    manager.stop.assert_called_once()


@pytest.mark.skipif(not conftest._PGLITE_AVAILABLE, reason="requires Phlump")
@pytest.mark.parametrize("offline", [True, False])
def test_worker_offline_policy(
    monkeypatch: pytest.MonkeyPatch, *, offline: bool
) -> None:
    """Only the pytest adapter interprets the cache policy environment."""
    import py_pglite

    if offline:
        monkeypatch.setenv("GHILLIE_PGLITE_OFFLINE", "1")
    else:
        monkeypatch.delenv("GHILLIE_PGLITE_OFFLINE", raising=False)
    factory = mock.MagicMock()
    monkeypatch.setattr(py_pglite, "PGliteManager", factory)
    monkeypatch.setattr(worker_database, "probe_worker", mock.AsyncMock())
    with contextlib.ExitStack() as stack:
        worker = conftest.start_configured_worker(stack)
        assert factory.call_args.args[0].dependency_offline is offline
        assert worker.database.recycle_after == 400
        direct = worker_database.start_worker(stack, dependency_offline=not offline)
        assert direct.database.recycle_after == 400
        assert factory.call_args.args[0].dependency_offline is not offline
