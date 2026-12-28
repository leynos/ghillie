"""Check which catalogue rows are read and retained across imports.

Observe SQLAlchemy loader paths during a second revision and query persisted
projects and edges after pruning to catch unintended cascading deletes.
"""

import asyncio
import typing as typ
from pathlib import Path

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import ORMExecuteState, Session

from ghillie.catalogue import (
    CatalogueImporter,
    ComponentEdgeRecord,
    ComponentRecord,
    ProjectRecord,
)
from tests.fixtures.catalogue_import import count_rows as _count_rows
from tests.fixtures.catalogue_import import session_factory as session_factory

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


async def _assert_retained_dependency(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Check the surviving rows and the direction and kind of the updated edge."""
    async with session_factory() as session:
        projects = await session.scalars(select(ProjectRecord.key))
        assert projects.all() == ["alpha"], "only alpha should survive"
        rows = await session.scalars(select(ComponentRecord))
        components = {row.key: row.id for row in rows}
        assert components.keys() == {"alpha-api", "alpha-worker"}, (
            "both alpha components should survive"
        )
        edges = await session.scalars(select(ComponentEdgeRecord))
        edge = edges.one()
        assert edge.from_component_id == components["alpha-api"], (
            "the API should remain the source"
        )
        assert edge.to_component_id == components["alpha-worker"], (
            "the worker should remain the target"
        )
        assert edge.relationship_type == "depends_on", (
            "only the dependency should survive"
        )
        assert edge.kind == "dev", "the dependency should change to dev"


def test_importer_prunes_project_and_edge(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Count project and edge deletion while retaining another project's rows."""
    importer = CatalogueImporter(session_factory, estate_key="demo")
    initial = tmp_path / "with-edge.yaml"
    initial.write_text(
        """version: 1
projects:
  - key: alpha
    name: Alpha
    components:
      - key: alpha-api
        name: Alpha API
        depends_on:
          - component: alpha-worker
            kind: runtime
        emits_events_to:
          - component: alpha-worker
      - key: alpha-worker
        name: Alpha Worker
  - key: beta
    name: Beta
    components:
      - key: beta-api
        name: Beta API
""",
        encoding="utf-8",
    )
    updated = tmp_path / "without-edge.yaml"
    updated.write_text(
        """version: 1
projects:
  - key: alpha
    name: Alpha
    components:
      - key: alpha-api
        name: Alpha API
        depends_on:
          - component: alpha-worker
            kind: dev
      - key: alpha-worker
        name: Alpha Worker
""",
        encoding="utf-8",
    )

    first = asyncio.run(importer.import_path(initial, commit_sha="v1"))
    assert first.projects_created == 2, "both projects should be inserted"
    assert first.edges_created == 2, "both relationships should be inserted"
    assert _count_rows(session_factory) == (2, 3, 2, 0), (
        "expected two projects, three components, two edges and no repositories"
    )

    second = asyncio.run(importer.import_path(updated, commit_sha="v2"))
    assert not second.skipped, "the revised catalogue should be imported"
    assert second.projects_deleted == 1, "only beta should be deleted"
    assert second.edges_updated == 1, "only the dependency kind should change"
    assert second.edges_deleted == 1, "only the event edge should be deleted"
    assert _count_rows(session_factory) == (1, 2, 1, 0), (
        "expected one project, two components, one edge and no repositories"
    )
    asyncio.run(_assert_retained_dependency(session_factory))


@pytest.mark.asyncio
async def test_repeat_import_does_not_load_project_components(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Component reconciliation owns the load even on a fresh revision."""
    importer = CatalogueImporter(session_factory, estate_key="demo")
    path = Path("examples/wildside-catalogue.yaml")
    await importer.import_path(path, commit_sha="first")
    loads: list[str] = []
    selects: list[str] = []

    def record_load(state: ORMExecuteState) -> None:
        """Observe relationship paths without depending on SQL spelling."""
        if state.is_relationship_load:
            loads.append(str(state.loader_strategy_path))
        elif state.is_select:
            selects.append(" ".join(str(state.statement).lower().split()))

    event.listen(Session, "do_orm_execute", record_load)
    try:
        result = await importer.import_path(path, commit_sha="second")
    finally:
        event.remove(Session, "do_orm_execute", record_load)
    assert not any("ProjectRecord.components" in path_name for path_name in loads), (
        "repeat import should avoid the project components relationship"
    )
    assert not result.skipped, "a new revision should be reconciled"
    assert result.projects_created == result.projects_deleted == 0, (
        "repeat import should preserve all projects"
    )
    assert result.components_created == result.components_deleted == 0, (
        "repeat import should preserve all components"
    )
    assert result.edges_created == result.edges_deleted == 0, (
        "repeat import should preserve all edges"
    )
    assert any(" from components " in f" {statement} " for statement in selects), (
        "component reconciliation should query components"
    )
    assert any(" from component_edges " in f" {statement} " for statement in selects), (
        "edge reconciliation should query component edges"
    )
