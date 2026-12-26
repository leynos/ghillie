"""Guard tests for the external-Postgres test fixture."""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import typing as typ
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from tests import conftest

_UNREACHABLE_URL = "postgresql+asyncpg://postgres:postgres@127.0.0.1:1/ghillie_test"

# A table that no storage layer creates, so its absence after setup proves the
# reset dropped pre-existing state rather than merely adding tables.
_RESET_PROBE_TABLE = "reset_probe"


def test_collection_ignores_items_without_fixtures() -> None:
    """Plugins can collect plain items without pytest's function fixture API."""
    config = mock.Mock(spec=pytest.Config)
    config.option = argparse.Namespace(collectonly=False, numprocesses=0)
    conftest.pytest_collection_modifyitems(config, [mock.Mock(spec=pytest.Item)])
    config.add_cleanup.assert_not_called()


def test_slow_worker_start_precedes_test_timeout(tmp_path: Path) -> None:
    """Run a slow server start before the first test's one-second budget."""
    plugin = tmp_path / "slow_pglite.py"
    plugin.write_text(
        """import time
from py_pglite import PGliteManager


def pytest_configure(config):
    original = PGliteManager.start

    def start(self):
        time.sleep(1.5)
        return original(self)

    PGliteManager.start = start
""",
        encoding="utf-8",
    )
    test_file = tmp_path / "test_worker_start.py"
    test_file.write_text(
        """import pytest


@pytest.mark.timeout(1)
def test_worker_start(worker_pglite_url):
    assert worker_pglite_url is not None
""",
        encoding="utf-8",
    )
    repo = Path(__file__).resolve().parents[2]
    env = os.environ | {
        "GHILLIE_TEST_DB": "pglite",
        "PYTHONPATH": os.pathsep.join((str(tmp_path), str(repo))),
    }
    completed = subprocess.run(  # noqa: S603 - fixed interpreter and test file
        [
            sys.executable,
            "-m",
            "pytest",
            "--noconftest",
            "-p",
            "slow_pglite",
            "-p",
            "tests.conftest",
            "-c",
            str(repo / "pyproject.toml"),
            "-q",
            str(test_file),
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("mode", ["selection", "collect-only"])
def test_unrun_database_fixtures_do_not_start_pglite(tmp_path: Path, mode: str) -> None:
    """Only a worker executing a selected database test provisions PGlite."""
    (tmp_path / "forbid_pglite.py").write_text(
        """from py_pglite import PGliteManager


def pytest_configure(config):
    def fail_start(self):
        raise AssertionError("unneeded PGlite startup")

    PGliteManager.start = fail_start
""",
        encoding="utf-8",
    )
    (tmp_path / "test_selection.py").write_text(
        """def test_plain():
    assert True


def test_database(worker_pglite_url):
    assert worker_pglite_url is not None
""",
        encoding="utf-8",
    )
    repo = Path(__file__).resolve().parents[2]
    args = ["--collect-only"] if mode == "collect-only" else ["-k", "test_plain"]
    completed = subprocess.run(  # noqa: S603 - fixed interpreter and test file
        [
            sys.executable,
            "-m",
            "pytest",
            "--noconftest",
            "-p",
            "forbid_pglite",
            "-p",
            "tests.conftest",
            "-c",
            str(repo / "pyproject.toml"),
            "-q",
            *args,
            str(tmp_path / "test_selection.py"),
        ],
        cwd=repo,
        env=os.environ
        | {
            "GHILLIE_TEST_DB": "pglite",
            "PYTHONPATH": os.pathsep.join((str(tmp_path), str(repo))),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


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
        monkeypatch.setattr(conftest.PGliteManager, "start", fail_start)


@pytest.mark.usefixtures("forbid_second_start")
@pytest.mark.asyncio
@pytest.mark.parametrize("attempt", [1, 2])
async def test_worker_reuses_server_but_resets_schema(
    session_factory: async_sessionmaker[AsyncSession],
    worker_server: str | None,
    attempt: int,
) -> None:
    """A committed table must disappear between uses of the same server."""
    if os.getenv("GHILLIE_TEST_DB", "").lower() == "pglite":
        assert worker_server is not None, (
            "explicit PGlite selection fell back to SQLite"
        )
    async with session_factory() as session:
        engine = session.bind
        assert isinstance(engine, AsyncEngine)
        if worker_server is None:
            assert engine.dialect.name == (
                "postgresql" if conftest._external_postgres_url() else "sqlite"
            )
            return
        assert engine.url.render_as_string(hide_password=False) == worker_server
        assert _RESET_PROBE_TABLE not in await _public_tables(engine)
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

    monkeypatch.setattr(conftest, "_local_engine", local_engine)
    await conftest._probe_worker("sqlite+aiosqlite://")
    assert statements == ["SELECT 1", "SELECT 1"]
    assert len(connections) == 2
    assert connections[0] is not connections[1]
