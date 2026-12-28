"""Exercise Phlump replacement through Ghillie's stable session URL.

Use the selected strict backend to check bound data, schema reconstruction
and private peer survival across a deliberately small setup budget.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import typing as typ
from unittest import mock

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests import conftest, worker_database

if typ.TYPE_CHECKING:
    from pathlib import Path


async def _round_trip(engine: AsyncEngine, size: int) -> None:
    """Store an oversized bound parameter and read it via a fresh connection."""
    payload = "λ" * size
    async with engine.begin() as writer:
        await writer.execute(text("CREATE TABLE marker (payload text)"))
        await writer.execute(
            text("INSERT INTO marker VALUES (:value)"), {"value": payload}
        )
    async with engine.connect() as reader:
        assert await reader.scalar(text("SELECT payload FROM marker")) == payload, (
            "large bound value must survive reconnect"
        )


async def _exercise(worker: worker_database.Worker, size: int) -> int:
    """Dispose the application engine before allowing another generation."""
    async with worker.database.lease() as endpoint:
        engine = await conftest._reset_postgres(
            worker_database.local_engine(worker.url)
        )
        try:
            await _round_trip(engine, size)
        finally:
            await engine.dispose()
        return endpoint.pid


# Bound the real process launches while retaining the large-payload regression.
@pytest.mark.timeout(120)
@settings(max_examples=3, deadline=None)
@example(recycle_after=2, sizes=[16_384, 200_000, 200_000])
@given(
    recycle_after=st.integers(1, 3),
    sizes=st.lists(st.integers(1, 200_000), min_size=1, max_size=4),
)
def test_worker_url_survives_recycling_across_loops(
    worker_pglite_url: str | None, recycle_after: int, sizes: list[int]
) -> None:
    """Each setup consumes one lease, regardless of its bound parameter size."""
    if worker_pglite_url is None:
        pytest.skip("this test needs an isolated PGlite listener")
    with contextlib.ExitStack() as stack:
        worker = conftest.start_configured_worker(stack, recycle_after=recycle_after)
        initial = worker.database.endpoint
        assert initial is not None, "the worker must be primed"
        previous_pid = initial.pid
        for index, size in enumerate(sizes):
            pid = asyncio.run(_exercise(worker, size))
            expected = index // recycle_after
            changed = index > 0 and index % recycle_after == 0
            assert (pid != previous_pid) == changed, "unexpected process turnover"
            current = worker.database.endpoint
            assert current is not None, "the listener must remain available"
            assert current.generation == initial.generation + expected, (
                "only exhausted generations should change"
            )
            assert worker.database.recycles == expected, "incorrect recycle count"
            assert worker.database.crashes == 0, "no unplanned restart is acceptable"
            previous_pid = pid
    asyncio.run(worker_database.probe_worker(worker_pglite_url))


async def _marker(url: str, value: str | None = None) -> str:
    """Read the worker-local marker, optionally creating it in a fresh schema."""
    engine = worker_database.local_engine(url)
    try:
        async with engine.begin() as connection:
            if value is not None:
                await connection.execute(text("CREATE TABLE peer_data (v text)"))
                await connection.execute(
                    text("INSERT INTO peer_data VALUES (:v)"), {"v": value}
                )
            return str(await connection.scalar(text("SELECT v FROM peer_data")))
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_session_scope_leases_explicit_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the supplied owner leased until its engine has been disposed."""
    engine = mock.Mock(spec=AsyncEngine)
    events: list[str] = []

    @contextlib.asynccontextmanager
    async def lease() -> typ.AsyncIterator[None]:
        """Record entry and verify disposal before releasing the owner."""
        events.append("acquired")
        yield
        engine.dispose.assert_awaited_once_with()
        events.append("released")

    owner = mock.Mock(lease=lease)
    worker = worker_database.Worker(url="private", database=owner)
    local_engine = mock.Mock(return_value=engine)
    monkeypatch.setenv("GHILLIE_TEST_DB", "pglite")
    monkeypatch.setattr(worker_database, "local_engine", local_engine)
    monkeypatch.setattr(
        conftest, "_reset_postgres", mock.AsyncMock(return_value=engine)
    )

    async with conftest.session_scope(tmp_path, worker):
        assert events == ["acquired"], "session must use its supplied owner"
        local_engine.assert_called_once_with(worker.url)
        engine.dispose.assert_not_awaited()

    assert events == ["acquired", "released"], "owner must be released once"


async def _through_fixture(worker: worker_database.Worker, directory: Path) -> int:
    """Drive one real fixture lifetime and verify disposal under the lease."""
    disposed = []

    def observe_disposal(_engine: object) -> None:
        """Fail if the generation was made available before disposal."""
        with pytest.raises(RuntimeError, match="worker database is busy"):
            worker.database.close()
        disposed.append(True)

    async with conftest.session_scope(directory, worker) as factory:
        engine = factory.kw["bind"]
        event.listen(engine.sync_engine, "engine_disposed", observe_disposal)
        endpoint = worker.database.endpoint
        assert endpoint is not None, "the fixture needs a live generation"
        with pytest.raises(RuntimeError, match="worker database is busy"):
            await worker.database.start()
        async with factory() as session:
            assert await session.scalar(text("SELECT 42")) == 42, (
                "lease lost its engine"
            )
    assert disposed == [True], "the fixture must dispose exactly one engine"
    return endpoint.pid


@pytest.mark.skipif(
    os.getenv("GHILLIE_TEST_DB") != "pglite", reason="strict bridge tier"
)
def test_worker_reuses_server_until_fixture_disposal(
    worker_pglite_url: str | None, tmp_path: Path
) -> None:
    """Cross a one-use boundary while an independent worker retains its data."""
    assert worker_pglite_url is not None, "strict workers must have a URL"
    with contextlib.ExitStack() as stack:
        peer = conftest.start_configured_worker(stack, recycle_after=1)
        first = asyncio.run(_through_fixture(peer, tmp_path))
        second = asyncio.run(_through_fixture(peer, tmp_path))
        assert first != second, "the second fixture must select a replacement"
        assert asyncio.run(_marker(worker_pglite_url, "original")) == "original", (
            "missing original"
        )
        assert asyncio.run(_marker(peer.url, "peer")) == "peer", "peer data leaked"
        assert asyncio.run(_marker(worker_pglite_url)) == "original", (
            "peer overwrote original"
        )
    assert asyncio.run(_marker(worker_pglite_url)) == "original", (
        "peer shutdown lost data"
    )


if __name__ == "__main__":
    # Run a full recycle horizon separately from the bounded pytest cases.
    # Always construct a private worker, even when a database URL is exported.
    with contextlib.ExitStack() as resources:
        owner = conftest.start_configured_worker(resources)
        children = [
            asyncio.run(_exercise(owner, 200_000 if index % 100 == 0 else 16_384))
            for index in range(401)
        ]
        assert len(set(children[:400])) == 1, "the first generation retired early"
        assert children[-1] != children[0], "the exhausted generation survived"
        assert owner.database.recycles == 1, "expected one planned replacement"
        assert owner.database.crashes == 0, "a failed generation cannot be ignored"
