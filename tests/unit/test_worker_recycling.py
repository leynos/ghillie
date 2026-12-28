"""Exercise Phlump replacement through Ghillie's stable session URL.

Use the selected strict backend to check bound data, schema reconstruction
and private peer survival across a deliberately small setup budget.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
import typing as typ

import pytest
from sqlalchemy import event, text

from tests import conftest, worker_database

if typ.TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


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


@pytest.mark.skipif(
    os.getenv("GHILLIE_TEST_DB") != "pglite", reason="strict bridge tier"
)
def test_worker_url_survives_recycling_across_loops(
    worker_pglite_url: str | None,
) -> None:
    """A short-lived peer must preserve the original session listener."""
    assert worker_pglite_url is not None, "strict workers must have a URL"
    with contextlib.ExitStack() as stack:
        worker = worker_database.start_worker(stack, recycle_after=2)
        first, second, third = [
            asyncio.run(_exercise(worker, size)) for size in (16_384, 200_000, 200_000)
        ]
        assert first == second, "the first two setups share one generation"
        assert third != second, "the next setup must replace the exhausted child"
        assert worker.database.recycles == 1, "only one replacement was scheduled"
        assert worker.database.crashes == 0, "no unplanned restart is acceptable"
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


async def _through_fixture(
    worker: worker_database.Worker, config: pytest.Config, directory: Path
) -> int:
    """Drive one real fixture lifetime and verify disposal under the lease."""
    disposed = []

    def observe_disposal(_engine: object) -> None:
        """Fail if the generation was made available before disposal."""
        with pytest.raises(RuntimeError, match="worker database is busy"):
            worker.database.close()
        disposed.append(True)

    fixture = inspect.unwrap(
        typ.cast("typ.Callable[..., object]", conftest.session_factory)
    )
    generator = typ.cast(
        "typ.AsyncGenerator[async_sessionmaker[AsyncSession]]",
        fixture(directory, worker.url, config),
    )
    async with contextlib.aclosing(generator):
        factory = await anext(generator)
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
    worker_pglite_url: str | None, pytestconfig: pytest.Config, tmp_path: Path
) -> None:
    """Cross a one-use boundary while an independent worker retains its data."""
    assert worker_pglite_url is not None, "strict workers must have a URL"
    key = conftest._WORKER_PGLITE_URL
    survivor = pytestconfig.stash[key]
    assert survivor is not None, "collection must provision the session worker"
    with contextlib.ExitStack() as stack:
        peer = worker_database.start_worker(stack, recycle_after=1)
        pytestconfig.stash[key] = peer
        stack.callback(pytestconfig.stash.__setitem__, key, survivor)
        first = asyncio.run(_through_fixture(peer, pytestconfig, tmp_path))
        second = asyncio.run(_through_fixture(peer, pytestconfig, tmp_path))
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
        owner = worker_database.start_worker(resources)
        children = [
            asyncio.run(_exercise(owner, 200_000 if index % 100 == 0 else 16_384))
            for index in range(401)
        ]
        assert len(set(children[:400])) == 1, "the first generation retired early"
        assert children[-1] != children[0], "the exhausted generation survived"
        assert owner.database.recycles == 1, "expected one planned replacement"
        assert owner.database.crashes == 0, "a failed generation cannot be ignored"
