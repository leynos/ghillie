"""Unit tests for the catalogue importer and reconciler."""

import asyncio
import typing as typ
from pathlib import Path

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import ORMExecuteState, Session

from ghillie.catalogue import (
    CatalogueImporter,
    CatalogueImportRecord,
    CatalogueImportResult,
    CatalogueValidationError,
    Component,
    ComponentEdgeRecord,
    ComponentRecord,
    Estate,
    ProjectRecord,
    Repository,
    RepositoryRecord,
    init_catalogue_storage,
)

EXPECTED_PROJECTS = 2
EXPECTED_COMPONENTS = 7
EXPECTED_REPOS = 6
EXPECTED_EDGES = 6
EXPECTED_IMPORT_RECORDS = 2


@pytest.fixture
def session_factory(tmp_path: Path) -> typ.Iterator[async_sessionmaker[AsyncSession]]:
    """Provide an async session factory bound to a temporary SQLite DB."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'catalogue.db'}")
    asyncio.run(init_catalogue_storage(engine))
    factory = async_sessionmaker(engine, expire_on_commit=False)

    yield factory

    asyncio.run(engine.dispose())


def _count_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[int, int, int, int]:
    """Return the row counts for projects, components, edges and repositories."""

    async def _inner() -> tuple[int, int, int, int]:
        """Count the catalogue rows in a fresh session."""
        async with session_factory() as session:
            projects = (await session.scalars(select(ProjectRecord))).all()
            components = (await session.scalars(select(ComponentRecord))).all()
            edges = (await session.scalars(select(ComponentEdgeRecord))).all()
            repos = (await session.scalars(select(RepositoryRecord))).all()
            return len(projects), len(components), len(edges), len(repos)

    return asyncio.run(_inner())


def test_importer_populates_and_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Check the first import populates rows and a repeat import is skipped."""
    importer = CatalogueImporter(
        session_factory, estate_key="demo", estate_name="Demo Estate"
    )

    first = asyncio.run(
        importer.import_path(
            Path("examples/wildside-catalogue.yaml"), commit_sha="abc123"
        )
    )

    assert first.projects_created == EXPECTED_PROJECTS, (
        "projects_created should match seeded catalogue"
    )
    assert first.components_created == EXPECTED_COMPONENTS, (
        "components_created should match seeded catalogue"
    )
    assert first.repositories_created == EXPECTED_REPOS, (
        "repositories_created should match seeded catalogue"
    )
    assert first.edges_created == EXPECTED_EDGES, (
        "edges_created should match seeded relationships"
    )

    counts_after_first = _count_rows(session_factory)
    assert counts_after_first == (
        EXPECTED_PROJECTS,
        EXPECTED_COMPONENTS,
        EXPECTED_EDGES,
        EXPECTED_REPOS,
    ), (
        "expected counts after first import "
        f"{(EXPECTED_PROJECTS, EXPECTED_COMPONENTS, EXPECTED_EDGES, EXPECTED_REPOS)}, "
        f"got {counts_after_first}"
    )

    second = asyncio.run(
        importer.import_path(
            Path("examples/wildside-catalogue.yaml"), commit_sha="abc123"
        )
    )

    assert second.skipped is True, "duplicate commit should be skipped"
    assert second.projects_created == 0, "no new projects on duplicate commit"
    assert second.components_created == 0, "no new components on duplicate commit"
    assert second.repositories_created == 0, "no new repositories on duplicate commit"
    assert second.edges_created == 0, "no new edges on duplicate commit"

    counts_after_second = _count_rows(session_factory)
    assert counts_after_second == counts_after_first, (
        "counts should remain unchanged after duplicate import"
    )


def test_importer_allows_same_commit_per_estate(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Check two estates can import the same commit SHA."""
    importer_a = CatalogueImporter(session_factory, estate_key="alpha")
    importer_b = CatalogueImporter(session_factory, estate_key="beta")

    first = asyncio.run(
        importer_a.import_path(
            Path("examples/wildside-catalogue.yaml"), commit_sha="sharedsha"
        )
    )
    second = asyncio.run(
        importer_b.import_path(
            Path("examples/wildside-catalogue.yaml"), commit_sha="sharedsha"
        )
    )

    assert first.skipped is False
    assert second.skipped is False

    async def _count_imports() -> int:
        """Count the catalogue import records."""
        async with session_factory() as session:
            count = await session.scalar(
                select(func.count()).select_from(CatalogueImportRecord)
            )
            return int(count or 0)

    count = asyncio.run(_count_imports())
    assert count == EXPECTED_IMPORT_RECORDS


def test_importer_rolls_back_on_invalid_catalogue(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Check an invalid catalogue leaves existing rows unchanged."""
    importer = CatalogueImporter(session_factory, estate_key="demo")
    asyncio.run(
        importer.import_path(
            Path("examples/wildside-catalogue.yaml"), commit_sha="good"
        )
    )
    before = _count_rows(session_factory)

    invalid = tmp_path / "invalid.yaml"
    invalid.write_text(
        """
version: 1
projects:
  - key: bad slug!
    name: Broken
    components: []
""",
        encoding="utf-8",
    )

    with pytest.raises(CatalogueValidationError):
        asyncio.run(importer.import_path(invalid, commit_sha="bad"))

    after = _count_rows(session_factory)
    assert after == before


def test_importer_updates_and_prunes(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Check an updated catalogue updates and prunes existing rows."""
    importer = CatalogueImporter(session_factory, estate_key="demo")

    initial = tmp_path / "catalogue-v1.yaml"
    initial.write_text(
        """
version: 1
projects:
  - key: alpha
    name: Alpha
    components:
      - key: alpha-api
        name: Alpha API
        repository:
          owner: org
          name: alpha-api
          default_branch: main
      - key: alpha-worker
        name: Alpha Worker
        repository:
          owner: org
          name: alpha-worker
          default_branch: main
""",
        encoding="utf-8",
    )

    updated = tmp_path / "catalogue-v2.yaml"
    updated.write_text(
        """
version: 1
projects:
  - key: alpha
    name: Alpha v2
    components:
      - key: alpha-api
        name: Alpha API
        repository:
          owner: org
          name: alpha-api
          default_branch: develop
""",
        encoding="utf-8",
    )

    asyncio.run(importer.import_path(initial, commit_sha="v1"))
    first_counts = _count_rows(session_factory)
    assert first_counts == (1, 2, 0, 2)

    result = asyncio.run(importer.import_path(updated, commit_sha="v2"))

    assert result.projects_updated == 1
    assert result.components_deleted == 1
    assert result.repositories_deleted == 1
    assert result.repositories_updated == 1

    final_counts = _count_rows(session_factory)
    assert final_counts == (1, 1, 0, 1)

    async def _check_branch() -> str:
        """Return the default branch of the stored repository record."""
        async with session_factory() as session:
            repo = await session.scalar(select(RepositoryRecord))
            assert repo is not None
            return repo.default_branch

    branch = asyncio.run(_check_branch())
    assert branch == "develop"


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


def _make_noise_catalogue_yaml(
    *,
    is_enabled: bool,
    toggles: dict[str, bool],
) -> str:
    """Generate a catalogue YAML with noise configuration."""
    return f"""\
version: 1
projects:
  - key: alpha
    name: Alpha
    noise:
      enabled: {str(is_enabled).lower()}
      toggles:
        ignore_authors: {str(toggles["ignore_authors"]).lower()}
        ignore_labels: {str(toggles["ignore_labels"]).lower()}
        ignore_paths: {str(toggles["ignore_paths"]).lower()}
        ignore_title_prefixes: {str(toggles["ignore_title_prefixes"]).lower()}
      ignore_authors:
        - dependabot[bot]
      ignore_labels:
        - chore/deps
      ignore_paths:
        - docs/generated/**
      ignore_title_prefixes:
        - "chore:"
    components:
      - key: alpha-api
        name: Alpha API
        repository:
          owner: org
          name: alpha-api
          default_branch: main
"""


async def _load_project_noise(
    session_factory: async_sessionmaker[AsyncSession],
    project_key: str,
) -> dict[str, typ.Any]:
    """Load noise configuration from a project record."""
    async with session_factory() as session:
        project = await session.scalar(
            select(ProjectRecord).where(ProjectRecord.key == project_key)
        )
        assert project is not None
        return project.noise


def _assert_noise_config(
    noise: dict[str, typ.Any],
    *,
    enabled: bool,
    toggles: dict[str, bool],
) -> None:
    """Assert noise configuration matches expected values."""
    assert noise["enabled"] is enabled
    assert noise["toggles"] == toggles
    assert noise["ignore_authors"] == ["dependabot[bot]"]
    assert noise["ignore_labels"] == ["chore/deps"]
    assert noise["ignore_paths"] == ["docs/generated/**"]
    assert noise["ignore_title_prefixes"] == ["chore:"]


def test_importer_persists_noise_configuration(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    """Check noise configuration is persisted and updated on re-import."""
    # Arrange
    importer = CatalogueImporter(session_factory, estate_key="noise-test")
    toggles_v1 = {
        "ignore_authors": False,
        "ignore_labels": True,
        "ignore_paths": False,
        "ignore_title_prefixes": True,
    }
    toggles_v2 = {
        "ignore_authors": True,
        "ignore_labels": False,
        "ignore_paths": True,
        "ignore_title_prefixes": False,
    }

    first = tmp_path / "catalogue-noise-v1.yaml"
    first.write_text(
        _make_noise_catalogue_yaml(is_enabled=False, toggles=toggles_v1),
        encoding="utf-8",
    )

    second = tmp_path / "catalogue-noise-v2.yaml"
    second.write_text(
        _make_noise_catalogue_yaml(is_enabled=True, toggles=toggles_v2),
        encoding="utf-8",
    )

    # Act
    asyncio.run(importer.import_path(first, commit_sha="noise-v1"))

    # Assert
    noise = asyncio.run(_load_project_noise(session_factory, "alpha"))
    _assert_noise_config(noise, enabled=False, toggles=toggles_v1)

    # Act
    asyncio.run(importer.import_path(second, commit_sha="noise-v2"))

    # Assert
    noise_updated = asyncio.run(_load_project_noise(session_factory, "alpha"))
    _assert_noise_config(noise_updated, enabled=True, toggles=toggles_v2)


def test_ensure_repository_normalises_documentation_paths(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Check duplicate documentation paths are dropped in first-seen order."""
    importer = CatalogueImporter(session_factory)

    async def _create_repo(doc_paths: list[str]) -> RepositoryRecord:
        """Ensure a repository is stored for the component with ``doc_paths``."""
        async with session_factory() as session, session.begin():
            repo_index: dict[str, RepositoryRecord] = {}
            component = Component(
                key="alpha-api",
                name="Alpha API",
                repository=Repository(
                    owner="org",
                    name="alpha",
                    documentation_paths=doc_paths,
                ),
            )
            result = CatalogueImportResult("default", None)
            repository = importer._ensure_repository(
                session, repo_index, component, result
            )
            assert repository is not None
            await session.flush()
            return repository

    repository = asyncio.run(
        _create_repo(["docs/roadmap.md", "docs/adrs/", "docs/adrs/"])
    )
    assert repository.documentation_paths == [
        "docs/roadmap.md",
        "docs/adrs/",
    ], "documentation_paths should preserve first-seen order and drop duplicates"


def test_ensure_repository_updates_documentation_paths(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Check ensuring an existing repository updates its documentation paths."""
    importer = CatalogueImporter(session_factory)

    async def _create_and_update_repo() -> tuple[
        CatalogueImportResult, CatalogueImportResult, list[str]
    ]:
        """Ensure a repository, change its paths, then ensure it again."""
        async with session_factory() as session, session.begin():
            repo_index: dict[str, RepositoryRecord] = {}
            component = Component(
                key="alpha-api",
                name="Alpha API",
                repository=Repository(
                    owner="org",
                    name="alpha",
                    documentation_paths=["docs/adrs/"],
                ),
            )
            first_result = CatalogueImportResult("default", None)
            repository = importer._ensure_repository(
                session, repo_index, component, first_result
            )
            assert repository is not None
            await session.flush()

            assert component.repository is not None
            component.repository.documentation_paths = [
                "docs/roadmap.md",
                "docs/adrs/",
            ]
            second_result = CatalogueImportResult("default", None)
            importer._ensure_repository(session, repo_index, component, second_result)
            await session.flush()

            return first_result, second_result, repository.documentation_paths

    first, second, stored_paths = asyncio.run(_create_and_update_repo())

    assert first.repositories_created == 1
    assert second.repositories_updated == 1
    assert stored_paths == [
        "docs/roadmap.md",
        "docs/adrs/",
    ], "documentation_paths should update to the new normalized order"


def _shared_repository_catalogue(directory: Path, key: str) -> Path:
    """Give each estate its own project pointing at the same repository."""
    path = directory / f"estate-{key}.yaml"
    path.write_text(
        f"""version: 1
projects:
  - key: {key}
    name: {key.title()}
    components:
      - key: {key}-api
        name: {key.title()} API
        repository:
          owner: org
          name: shared-repo
          default_branch: main
""",
        encoding="utf-8",
    )
    return path


def test_prune_respects_other_estates(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Check pruning one estate keeps a repository used by another estate."""
    importer_a = CatalogueImporter(session_factory, estate_key="alpha")
    importer_b = CatalogueImporter(session_factory, estate_key="beta")

    catalogue_a = _shared_repository_catalogue(tmp_path, "alpha")
    catalogue_b = _shared_repository_catalogue(tmp_path, "beta")

    asyncio.run(importer_a.import_path(catalogue_a, commit_sha="a1"))
    asyncio.run(importer_b.import_path(catalogue_b, commit_sha="b1"))

    catalogue_a_v2 = tmp_path / "estate-a-v2.yaml"
    catalogue_a_v2.write_text(
        """
version: 1
projects:
  - key: alpha
    name: Alpha
    components:
      - key: alpha-api
        name: Alpha API
        lifecycle: planned
""",
        encoding="utf-8",
    )

    asyncio.run(importer_a.import_path(catalogue_a_v2, commit_sha="a2"))

    async def _repo_usage() -> tuple[int, int]:
        """Count repositories and components linked to a repository."""
        async with session_factory() as session:
            repos = (await session.scalars(select(RepositoryRecord))).all()
            components = (
                await session.scalars(
                    select(ComponentRecord).where(
                        ComponentRecord.repository_id.is_not(None)
                    )
                )
            ).all()
            return len(repos), len(components)

    repo_count, component_with_repo = asyncio.run(_repo_usage())
    assert repo_count == 1
    assert component_with_repo == 1


def test_importer_dry_run_leaves_no_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """D20: a dry run reports counts after flushing, then rolls back."""
    importer = CatalogueImporter(
        session_factory, estate_key="dry", estate_name="Dry Estate"
    )

    result = asyncio.run(
        importer.import_path(
            Path("examples/wildside-catalogue.yaml"),
            commit_sha="dry123",
            dry_run=True,
        )
    )

    assert result.projects_created == EXPECTED_PROJECTS, "dry run should count projects"
    assert result.components_created == EXPECTED_COMPONENTS, (
        "dry run should count components"
    )
    assert result.repositories_created == EXPECTED_REPOS, (
        "dry run should count repositories"
    )
    assert result.edges_created == EXPECTED_EDGES, "dry run should count edges"
    assert _count_rows(session_factory) == (0, 0, 0, 0), "dry run should leave no rows"

    async def _persistence() -> tuple[int, int]:
        """Count the persisted estates and catalogue import records."""
        async with session_factory() as session:
            estates = (await session.scalars(select(Estate))).all()
            imports = (await session.scalars(select(CatalogueImportRecord))).all()
            return len(estates), len(imports)

    assert asyncio.run(_persistence()) == (0, 0), (
        "dry run should not persist the estate or its import record"
    )


def test_importer_keeps_the_estate_description_on_rename(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """D18: catalogues carry no description, so a rename must not clear one."""
    importer = CatalogueImporter(
        session_factory, estate_key="demo", estate_name="First Name"
    )
    asyncio.run(
        importer.import_path(
            Path("examples/wildside-catalogue.yaml"), commit_sha="first"
        )
    )

    async def _set_description() -> None:
        """Set a description the catalogue itself never carries."""
        async with session_factory() as session, session.begin():
            estate = await session.scalar(select(Estate).where(Estate.key == "demo"))
            assert estate is not None, (
                "estate should exist before setting its description"
            )
            estate.description = "Maintained outside the catalogue"

    asyncio.run(_set_description())

    renamed = CatalogueImporter(
        session_factory, estate_key="demo", estate_name="Second Name"
    )
    asyncio.run(
        renamed.import_path(
            Path("examples/wildside-catalogue.yaml"), commit_sha="second"
        )
    )

    async def _read_estate() -> Estate:
        """Reload the estate the test has been importing into."""
        async with session_factory() as session:
            estate = await session.scalar(select(Estate).where(Estate.key == "demo"))
            assert estate is not None, "estate should exist after the rename"
            return estate

    estate = asyncio.run(_read_estate())
    assert estate.name == "Second Name", "rename should update the name"
    assert estate.description == "Maintained outside the catalogue", (
        "rename should keep the description"
    )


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
