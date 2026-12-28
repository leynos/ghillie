"""Exercise Phlump replacement through Ghillie's stable session URL.

Use the selected strict backend to check bound data, schema reconstruction
and private peer survival across a deliberately small setup budget.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import typing as typ

import pytest
from sqlalchemy import text

from tests import conftest, worker_database

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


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
