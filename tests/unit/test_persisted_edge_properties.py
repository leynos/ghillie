"""Generate edge changes and compare a real import with a mapping model.

Each example uses a private in-memory SQLite database so that the stored rows
and counts reflect just that example's three successive revisions.
"""

from __future__ import annotations

import typing as typ

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ghillie.catalogue import (
    CatalogueImporter,
    CatalogueImportResult,
    init_catalogue_storage,
)
from ghillie.catalogue.models import Catalogue, Component, ComponentLink, Project
from ghillie.catalogue.storage import ComponentEdgeRecord, ComponentRecord

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

type Edges = dict[str, typ.Literal["dev", "runtime"]]
_TARGETS = ("one", "two", "three")
_EDGES = st.dictionaries(st.sampled_from(_TARGETS), st.sampled_from(("dev", "runtime")))


def _catalogue(edges: Edges) -> Catalogue:
    """Keep the components fixed so edge removal cannot rely on a cascade."""
    source = Component(
        key="source",
        name="Source",
        depends_on=[
            ComponentLink(component=key, kind=kind) for key, kind in edges.items()
        ],
    )
    components = [source, *(Component(key=k, name=k) for k in _TARGETS)]
    return Catalogue(
        version=1, projects=[Project(key="alpha", name="Alpha", components=components)]
    )


async def _assert_persisted(
    factory: async_sessionmaker[AsyncSession], expected: Edges
) -> None:
    """Read committed edge identities in a new session after each revision."""
    async with factory() as session:
        keys = {
            row.id: row.key for row in await session.scalars(select(ComponentRecord))
        }
        edges = await session.scalars(select(ComponentEdgeRecord))
        actual = [
            (
                keys[row.from_component_id],
                keys[row.to_component_id],
                row.relationship_type,
                row.kind,
            )
            for row in edges
        ]
    desired = [
        ("source", target, "depends_on", kind) for target, kind in expected.items()
    ]
    assert sorted(actual) == sorted(desired), (
        "stored edges should match the latest revision"
    )


@pytest.mark.asyncio
@settings(max_examples=12, deadline=None)
@example(
    before={"one": "dev", "two": "runtime"}, after={"two": "dev", "three": "runtime"}
)
@given(before=_EDGES, after=_EDGES)
async def test_persisted_edge_counters_converge(before: Edges, after: Edges) -> None:
    """Check insert, kind change, delete and repeat counters independently."""
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        await init_catalogue_storage(engine)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        importer = CatalogueImporter(factory, estate_key="alpha")
        previous: Edges = {}
        for revision, desired in enumerate((before, after, after)):
            result = await importer.import_catalogue(
                _catalogue(desired), commit_sha=str(revision)
            )
            assert not result.skipped, "each revision must exercise reconciliation"
            assert result.edges_created == len(desired.keys() - previous.keys()), (
                "only new targets should be created"
            )
            assert result.edges_deleted == len(previous.keys() - desired.keys()), (
                "only removed targets should be pruned"
            )
            changed = sum(
                previous[k] != desired[k] for k in previous.keys() & desired.keys()
            )
            assert result.edges_updated == changed, (
                "only kind changes should count as updates"
            )
            if revision == 2:
                assert result == CatalogueImportResult("alpha", str(revision)), (
                    "repeating identical data should leave every counter at zero"
                )
            await _assert_persisted(factory, desired)
            previous = desired
    finally:
        await engine.dispose()
