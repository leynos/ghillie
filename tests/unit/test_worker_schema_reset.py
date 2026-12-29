"""Exercise schema isolation through the live PGlite listener.

The worker owns the database. Never run generated resets on a supplied URL.
Each step commits rows in a marker table and exercises the fixture's actual
schema reset before the next step reuses the same table name.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text

from tests import conftest, worker_database


@pytest.mark.asyncio
# Bound work per pytest item while always exercising the longest history.
@pytest.mark.parametrize("batch_count", [1, 2, 3])
@settings(max_examples=2, deadline=None)
@given(data=st.data())
async def test_worker_reuses_server_across_committed_batches(
    worker_pglite_url: str | None, batch_count: int, data: st.DataObject
) -> None:
    """A reset removes committed tables, even after empty and repeated writes."""
    if worker_pglite_url is None:
        pytest.skip("this test needs an isolated PGlite listener")
    batch = st.lists(st.integers(-100, 100), max_size=4)
    batches = data.draw(st.lists(batch, min_size=batch_count, max_size=batch_count))
    engine = worker_database.local_engine(worker_pglite_url)
    try:
        await conftest._reset_postgres(engine)
        for batch in batches:
            async with engine.begin() as writer:
                await writer.execute(text("CREATE TABLE batch_marker (value integer)"))
                for value in batch:
                    await writer.execute(
                        text("INSERT INTO batch_marker VALUES (:value)"),
                        {"value": value},
                    )
            async with engine.connect() as reader:
                count = await reader.scalar(text("SELECT COUNT(*) FROM batch_marker"))
                assert count == len(batch), "the marker rows must be committed"
            await conftest._reset_postgres(engine)
            async with engine.connect() as reader:
                marker = await reader.scalar(
                    text("SELECT to_regclass('public.batch_marker')")
                )
                assert marker is None, "a reset must remove the table and its rows"
                repositories = await reader.scalar(
                    text("SELECT COUNT(*) FROM repositories")
                )
                assert repositories == 0, "the rebuilt Silver table must be empty"
    finally:
        await engine.dispose()
