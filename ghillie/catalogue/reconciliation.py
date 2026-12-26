"""Reconcile catalogue records within the caller's open transaction."""

from __future__ import annotations

import dataclasses
import typing as typ

import msgspec
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from .storage import (
    ComponentEdgeRecord,
    ComponentRecord,
    Estate,
    ProjectRecord,
    RepositoryRecord,
)

if typ.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
    )

    from .models import Catalogue, Component, ComponentLink


@dataclasses.dataclass(slots=True)
class CatalogueImportResult:
    """Summary of a catalogue reconciliation run.

    Parameters
    ----------
    estate_key:
        Slug of the estate processed.
    commit_sha:
        Commit SHA used to identify this import attempt.
    projects_created/updated/deleted, components_created/updated/deleted,
    repositories_created/updated/deleted, edges_created/updated/deleted:
        Counters describing reconciliation effects.
    skipped:
        True when the commit was already processed for this estate and work was
        short-circuited.

    """

    estate_key: str
    commit_sha: str | None
    projects_created: int = 0
    projects_updated: int = 0
    projects_deleted: int = 0
    components_created: int = 0
    components_updated: int = 0
    components_deleted: int = 0
    repositories_created: int = 0
    repositories_updated: int = 0
    repositories_deleted: int = 0
    edges_created: int = 0
    edges_updated: int = 0
    edges_deleted: int = 0
    skipped: bool = False


def set_if_changed(model: object, attr: str, value: object) -> bool:
    """Update an attribute when the incoming value differs."""
    current = getattr(model, attr)
    if current == value:
        return False
    setattr(model, attr, value)
    return True


async def reconcile_projects(
    session: AsyncSession,
    estate: Estate,
    catalogue: Catalogue,
    result: CatalogueImportResult,
) -> dict[str, ProjectRecord]:
    """Upsert and prune project records for the given estate."""
    existing_projects = {
        project.key: project
        for project in (
            await session.scalars(
                select(ProjectRecord).where(ProjectRecord.estate_id == estate.id)
            )
        ).all()
    }

    seen_keys: set[str] = set()
    for project in catalogue.projects:
        seen_keys.add(project.key)
        if project.key in existing_projects:
            record = existing_projects[project.key]
            changed = False
            changed |= set_if_changed(record, "name", project.name)
            changed |= set_if_changed(record, "description", project.description)
            changed |= set_if_changed(record, "programme", project.programme)
            changed |= set_if_changed(
                record, "noise", msgspec.to_builtins(project.noise)
            )
            changed |= set_if_changed(
                record,
                "status_preferences",
                msgspec.structs.asdict(project.status),
            )
            changed |= set_if_changed(
                record, "documentation_paths", project.documentation_paths
            )
            if changed:
                result.projects_updated += 1
        else:
            record = ProjectRecord(
                estate_id=estate.id,
                key=project.key,
                name=project.name,
                description=project.description,
                programme=project.programme,
                noise=msgspec.to_builtins(project.noise),
                status_preferences=msgspec.structs.asdict(project.status),
                documentation_paths=project.documentation_paths,
            )
            session.add(record)
            existing_projects[project.key] = record
            result.projects_created += 1

    for key, record in list(existing_projects.items()):
        if key not in seen_keys:
            await session.delete(record)
            result.projects_deleted += 1
            existing_projects.pop(key, None)

    return existing_projects


async def reconcile_components(  # noqa: PLR0913
    session: AsyncSession,
    project_index: dict[str, ProjectRecord],
    estate_id: str,
    catalogue: Catalogue,
    result: CatalogueImportResult,
) -> dict[str, ComponentRecord]:
    """Upsert components per project and prune missing ones, then prune repos."""
    # Catalogue validation enforces global component key uniqueness across
    # an estate. Component indexing here depends on that invariant.
    repo_index = {
        repo.slug: repo
        for repo in (await session.scalars(select(RepositoryRecord))).all()
    }
    existing_repo_ids = {repo.id for repo in repo_index.values()}

    component_index: dict[str, ComponentRecord] = {}

    for project in catalogue.projects:
        record = project_index[project.key]
        existing_components = {
            component.key: component
            for component in (
                await session.scalars(
                    select(ComponentRecord)
                    .where(ComponentRecord.project_id == record.id)
                    .options(
                        selectinload(ComponentRecord.repository),
                        selectinload(ComponentRecord.outgoing_edges),
                    )
                )
            ).all()
        }

        seen_components: set[str] = set()
        for component in project.components:
            seen_components.add(component.key)
            repository_record = ensure_repository(
                session, repo_index, component, result
            )

            if component.key in existing_components:
                comp_record = existing_components[component.key]
                changed = False
                changed |= set_if_changed(comp_record, "name", component.name)
                changed |= set_if_changed(comp_record, "type", component.type)
                changed |= set_if_changed(comp_record, "lifecycle", component.lifecycle)
                changed |= set_if_changed(
                    comp_record, "description", component.description
                )
                changed |= set_if_changed(comp_record, "notes", list(component.notes))
                changed |= set_if_changed(
                    comp_record,
                    "repository",
                    repository_record,
                )
                if changed:
                    result.components_updated += 1
            else:
                comp_record = ComponentRecord(
                    project_id=record.id,
                    repository=repository_record,
                    key=component.key,
                    name=component.name,
                    type=component.type,
                    lifecycle=component.lifecycle,
                    description=component.description,
                    notes=list(component.notes),
                )
                session.add(comp_record)
                result.components_created += 1
                existing_components[component.key] = comp_record

            component_index[component.key] = comp_record

        for key, comp_record in list(existing_components.items()):
            if key not in seen_components:
                await session.delete(comp_record)
                result.components_deleted += 1
                existing_components.pop(key, None)

    await _prune_unreferenced_repositories(
        session,
        repo_index,
        component_index,
        estate_id,
        existing_repo_ids,
        result,
    )

    return component_index


def ensure_repository(
    session: AsyncSession,
    repo_index: dict[str, RepositoryRecord],
    component: Component,
    result: CatalogueImportResult,
) -> RepositoryRecord | None:
    """Upsert a repository for the component; return None when absent."""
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


async def _prune_unreferenced_repositories(  # noqa: PLR0913
    session: AsyncSession,
    repo_index: dict[str, RepositoryRecord],
    component_index: dict[str, ComponentRecord],
    estate_id: str,
    existing_repo_ids: set[str],
    result: CatalogueImportResult,
) -> None:
    """Delete repositories unreferenced by any component across estates."""
    desired_repo_ids: set[str] = set()
    for comp in component_index.values():
        repo = comp.repository
        repo_id = getattr(repo, "id", None)
        if repo_id is not None:
            desired_repo_ids.add(repo_id)
    for slug, repository in list(repo_index.items()):
        if repository.id in existing_repo_ids and repository.id not in desired_repo_ids:
            other_usage = await session.scalar(
                select(func.count())
                .select_from(ComponentRecord)
                .join(ProjectRecord, ComponentRecord.project_id == ProjectRecord.id)
                .where(
                    ComponentRecord.repository_id == repository.id,
                    ProjectRecord.estate_id != estate_id,
                )
            )
            if other_usage and other_usage > 0:
                continue
            await session.delete(repository)
            result.repositories_deleted += 1
            repo_index.pop(slug, None)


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


def _build_desired_edges(
    component_index: dict[str, ComponentRecord],
    catalogue: Catalogue,
) -> dict[tuple[str, str, str], ComponentLink]:
    """Build desired edge set from the catalogue, raising on unknown targets."""
    # Edge resolution assumes component keys are globally unique within an
    # estate and present in ``component_index``.
    from .validation import CatalogueValidationError

    desired_edges: dict[tuple[str, str, str], ComponentLink] = {}
    for project in catalogue.projects:
        for comp in project.components:
            source = component_index[comp.key]
            for edge_name, edges in (
                ("depends_on", comp.depends_on),
                ("blocked_by", comp.blocked_by),
                ("emits_events_to", comp.emits_events_to),
            ):
                for edge in edges:
                    try:
                        target = component_index[edge.component]
                    except KeyError as exc:
                        message = (
                            f"edge from {comp.key} references unknown component "
                            f"{edge.component}; catalogue must maintain globally "
                            "unique component keys"
                        )
                        raise CatalogueValidationError([message]) from exc
                    desired_edges[(source.id, target.id, edge_name)] = edge

    return desired_edges


async def reconcile_edges(
    session: AsyncSession,
    component_index: dict[str, ComponentRecord],
    catalogue: Catalogue,
    result: CatalogueImportResult,
) -> None:
    """Upsert and prune component edges for the current estate."""
    await session.flush()
    component_ids = {component.id for component in component_index.values()}
    if not component_ids:
        return

    existing_edges = await _load_existing_edges(session, component_ids)
    desired_edges = _build_desired_edges(component_index, catalogue)

    for key, edge in desired_edges.items():
        source_id, target_id, relationship = key
        if key in existing_edges:
            record = existing_edges[key]
            changed = False
            changed |= set_if_changed(record, "kind", edge.kind)
            changed |= set_if_changed(record, "rationale", edge.rationale)
            if changed:
                result.edges_updated += 1
            continue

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

    for key, record in list(existing_edges.items()):
        if key not in desired_edges:
            await session.delete(record)
            result.edges_deleted += 1
