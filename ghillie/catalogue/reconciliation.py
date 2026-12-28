"""Reconcile catalogue records within the caller's open transaction.

The import service calls these helpers in project, component and edge order.
They update a shared CatalogueImportResult and return indexes for the next
stage. The caller owns commit and rollback, including dry runs.

reconcile_projects matches project rows. ComponentReconciler.reconcile
uses catalogue_components to iterate the desired records and
ensure_repository to resolve their repositories. reconcile_edges applies
the links once both endpoint IDs are known.

Keep a repository if another estate still references it, even when the
current catalogue drops the last local component using it.
"""

from __future__ import annotations

import typing as typ

import msgspec
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from .import_changes import CatalogueImportResult, apply_changes, set_if_changed
from .storage import (
    ComponentEdgeRecord,
    ComponentRecord,
    Estate,
    ProjectRecord,
    RepositoryRecord,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import (
        AsyncSession,
    )

    from .models import Catalogue, Component, ComponentLink, Project


def _project_fields(project: Project) -> dict[str, object]:
    """Share the storage representation between inserts and updates."""
    return {
        "name": project.name,
        "description": project.description,
        "programme": project.programme,
        "noise": msgspec.to_builtins(project.noise),
        "status_preferences": msgspec.structs.asdict(project.status),
        "documentation_paths": project.documentation_paths,
    }


async def reconcile_projects(
    session: AsyncSession,
    estate: Estate,
    catalogue: Catalogue,
    result: CatalogueImportResult,
) -> dict[str, ProjectRecord]:
    """Upsert project rows without fetching their component collections.

    Parameters
    ----------
    session:
        Open session whose transaction the caller completes.
    estate:
        Estate whose projects may be removed.
    catalogue:
        Validated catalogue with unique component keys.
    result:
        Accumulates project creation, update and deletion counts in place.

    Returns
    -------
    Surviving project rows keyed by catalogue key.

    """
    rows = await session.scalars(
        select(ProjectRecord).where(ProjectRecord.estate_id == estate.id)
    )
    projects = {row.key: row for row in rows}
    for project in catalogue.projects:
        fields = _project_fields(project)
        record = projects.get(project.key)
        if record is None:
            record = ProjectRecord(estate_id=estate.id, key=project.key, **fields)
            session.add(record)
            projects[project.key] = record
            result.projects_created += 1
        elif apply_changes(record, fields):
            result.projects_updated += 1

    desired = {project.key for project in catalogue.projects}
    for key in projects.keys() - desired:
        await session.delete(projects.pop(key))
        result.projects_deleted += 1
    return projects


class ComponentReconciler:
    """Share one repository index across all projects in a single import.

    Parameters
    ----------
    session:
        Open session whose transaction the caller completes.
    result:
        Accumulates component and repository changes counts in place.

    """

    def __init__(self, session: AsyncSession, result: CatalogueImportResult) -> None:
        """Keep all mutations inside the importer transaction."""
        self.session = session
        self.result = result
        self.repositories: dict[str, RepositoryRecord] = {}

    async def reconcile(
        self,
        project_index: dict[str, ProjectRecord],
        estate_id: str,
        catalogue: Catalogue,
    ) -> dict[str, ComponentRecord]:
        """Prune repositories only after every project's references are known.

        Parameters
        ----------
        project_index:
            Flushed project rows by key.
        estate_id:
            Scope for checking other estates before deletion.
        catalogue:
            Validated catalogue with unique component keys.

        Returns
        -------
        Component rows by key. Updates the supplied counters without committing.

        """
        rows = await self.session.scalars(select(RepositoryRecord))
        self.repositories = {row.slug: row for row in rows}
        original = tuple(self.repositories.values())
        components: dict[str, ComponentRecord] = {}
        for project in catalogue.projects:
            record = project_index[project.key]
            components.update(await self._project(record.id, project))
        desired = {row.repository for row in components.values()}
        for repository in original:
            if repository not in desired:
                await self._prune_repository(repository, estate_id)
        return components

    async def _project(
        self, project_id: str, project: Project
    ) -> dict[str, ComponentRecord]:
        """Load component relationships only for the project being reconciled."""
        rows = await self.session.scalars(
            select(ComponentRecord)
            .where(ComponentRecord.project_id == project_id)
            .options(
                selectinload(ComponentRecord.repository),
                selectinload(ComponentRecord.outgoing_edges),
            )
        )
        existing = {row.key: row for row in rows}
        for component in project.components:
            self._upsert(existing, project_id, component)
        desired = {component.key for component in project.components}
        for key in existing.keys() - desired:
            await self.session.delete(existing.pop(key))
            self.result.components_deleted += 1
        return existing

    def _upsert(
        self,
        existing: dict[str, ComponentRecord],
        project_id: str,
        component: Component,
    ) -> None:
        """Count changed components once, regardless of how many fields differ."""
        fields: dict[str, object] = {
            "name": component.name,
            "type": component.type,
            "lifecycle": component.lifecycle,
            "description": component.description,
            "notes": list(component.notes),
            "repository": ensure_repository(
                self.session, self.repositories, component, self.result
            ),
        }
        record = existing.get(component.key)
        if record is None:
            record = ComponentRecord(project_id=project_id, key=component.key, **fields)
            self.session.add(record)
            existing[component.key] = record
            self.result.components_created += 1
        elif apply_changes(record, fields):
            self.result.components_updated += 1

    async def _prune_repository(
        self, repository: RepositoryRecord, estate_id: str
    ) -> None:
        """Preserve a repository still referenced by another estate."""
        other_usage = await self.session.scalar(
            select(func.count())
            .select_from(ComponentRecord)
            .join(ProjectRecord, ComponentRecord.project_id == ProjectRecord.id)
            .where(
                ComponentRecord.repository_id == repository.id,
                ProjectRecord.estate_id != estate_id,
            )
        )
        if not other_usage:
            await self.session.delete(repository)
            self.result.repositories_deleted += 1


def ensure_repository(
    session: AsyncSession,
    repo_index: dict[str, RepositoryRecord],
    component: Component,
    result: CatalogueImportResult,
) -> RepositoryRecord | None:
    """Upsert a repository for the component; return None when absent.

    Parameters
    ----------
    session:
        Open session whose transaction the caller completes.
    repo_index:
        Mutable mapping from slug to repository row.
    component:
        Source of repository metadata.
    result:
        Accumulates repository creation and update counts in place.

    Returns
    -------
    The shared row, or None for a component without a repository.

    """
    if component.repository is None:
        return None

    slug = component.repository.slug
    documentation_paths = list(dict.fromkeys(component.repository.documentation_paths))
    repository = repo_index.get(slug)
    if repository is None:
        repository = RepositoryRecord(
            owner=component.repository.owner,
            name=component.repository.name,
            default_branch=component.repository.default_branch,
            documentation_paths=documentation_paths,
        )
        session.add(repository)
        repo_index[slug] = repository
        result.repositories_created += 1
        return repository

    changed = False
    changed |= set_if_changed(
        repository, "default_branch", component.repository.default_branch
    )
    changed |= set_if_changed(repository, "documentation_paths", documentation_paths)
    if changed:
        result.repositories_updated += 1
    return repository


async def _load_existing_edges(
    session: AsyncSession,
    component_ids: set[str],
) -> dict[tuple[str, str, str], ComponentEdgeRecord]:
    """Load existing edges originating from the provided component IDs."""
    edges = await session.scalars(
        select(ComponentEdgeRecord).where(
            ComponentEdgeRecord.from_component_id.in_(component_ids)
        )
    )
    return {
        (
            edge.from_component_id,
            edge.to_component_id,
            edge.relationship_type,
        ): edge
        for edge in edges.all()
    }


def catalogue_components(catalogue: Catalogue) -> cabc.Iterator[Component]:
    """Visit components in catalogue order across projects.

    Parameters
    ----------
    catalogue:
        Validated catalogue with unique component keys.

    Yields
    ------
    Each component in declared project and component order.

    """
    for project in catalogue.projects:
        yield from project.components


def _links(component: Component) -> cabc.Iterator[tuple[str, ComponentLink]]:
    """Pair each outgoing edge with its persisted relationship type."""
    for name, links in (
        ("depends_on", component.depends_on),
        ("blocked_by", component.blocked_by),
        ("emits_events_to", component.emits_events_to),
    ):
        for link in links:
            yield name, link


def _build_desired_edges(
    component_index: dict[str, ComponentRecord],
    catalogue: Catalogue,
) -> dict[tuple[str, str, str], ComponentLink]:
    """Build desired edge set from the catalogue, raising on unknown targets."""
    # Edge resolution assumes component keys are globally unique within an
    # estate and present in ``component_index``.
    from .validation import CatalogueValidationError

    desired_edges: dict[tuple[str, str, str], ComponentLink] = {}
    for comp in catalogue_components(catalogue):
        source = component_index[comp.key]
        for edge_name, edge in _links(comp):
            target = component_index.get(edge.component)
            if target is None:
                message = (
                    f"edge from {comp.key} references unknown component "
                    f"{edge.component}; catalogue must maintain globally "
                    "unique component keys"
                )
                raise CatalogueValidationError([message])
            desired_edges[(source.id, target.id, edge_name)] = edge

    return desired_edges


async def reconcile_edges(
    session: AsyncSession,
    component_index: dict[str, ComponentRecord],
    catalogue: Catalogue,
    result: CatalogueImportResult,
) -> None:
    """Upsert and prune component edges for the current estate.

    Parameters
    ----------
    session:
        Open session whose transaction the caller completes.
    component_index:
        Component rows whose IDs are flushed before lookup.
    catalogue:
        Validated catalogue with unique component keys.
    result:
        Accumulates edge creation, update and deletion counts in place.

    """
    await session.flush()
    component_ids = {component.id for component in component_index.values()}
    if not component_ids:
        return

    existing_edges = await _load_existing_edges(session, component_ids)
    desired_edges = _build_desired_edges(component_index, catalogue)

    for key, edge in desired_edges.items():
        record = existing_edges.pop(key, None)
        if record is not None:
            fields = {"kind": edge.kind, "rationale": edge.rationale}
            result.edges_updated += int(apply_changes(record, fields))
            continue
        source_id, target_id, relationship = key
        session.add(
            ComponentEdgeRecord(
                from_component_id=source_id,
                to_component_id=target_id,
                relationship_type=relationship,
                kind=edge.kind,
                rationale=edge.rationale,
            )
        )
        result.edges_created += 1

    for obsolete in existing_edges.values():
        await session.delete(obsolete)
        result.edges_deleted += 1
