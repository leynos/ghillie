"""Catalogue-to-Silver synchronization.

This module contains the low-level implementation used by
`RepositoryRegistryService.sync_from_catalogue()` to project repository
definitions from the catalogue database into the Silver `Repository` table.

It creates missing repositories, refreshes catalogue metadata on existing ones,
and disables ingestion for repositories that were removed from the catalogue
(while keeping rows for historical reporting). The ingestion flag itself is
decided by :mod:`ghillie.registry.policy`, so a sync never re-enables a linked
row of the estate and never captures a row owned by another estate.

Example:
-------
Sync an estate and inspect the result::

    result = await sync_from_catalogue(
        catalogue_session_factory,
        silver_session_factory,
        estate_key="my-estate",
    )
    print(result.repositories_created)

"""

from __future__ import annotations

import asyncio
import dataclasses
import time
import typing as typ

from sqlalchemy import select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload

from ghillie import telemetry
from ghillie.catalogue.storage import (
    ComponentRecord,
    Estate,
    ProjectRecord,
    RepositoryRecord,
)
from ghillie.common.slug import parse_repo_slug
from ghillie.common.time import utcnow
from ghillie.registry.errors import ESTATE_NOT_FOUND_REASON, RegistrySyncError
from ghillie.registry.models import SyncResult
from ghillie.registry.observability import (
    SyncEventBuffer,
    log_sync_completed,
    log_sync_failed,
)
from ghillie.registry.policy import (
    IngestionDecision,
    IngestionTransition,
    SilverIngestionState,
    decide_for_catalogue_repository,
    decide_for_removed_repository,
)
from ghillie.registry.storage import (
    DialectUpsertStrategy,
    InsertOutcome,
    UpsertStrategy,
    claim_unowned_repository,
    deactivate_if_still_enabled,
    insert_ignoring_duplicates,
    insert_plainly,
)
from ghillie.silver.storage import Repository

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    type SessionFactory = async_sessionmaker[AsyncSession]


_DEFAULT_UPSERT_STRATEGY: UpsertStrategy = DialectUpsertStrategy()


@dataclasses.dataclass(frozen=True, slots=True)
class SyncOptions:
    """The choices one sync run makes about how it persists its work.

    They travel as one record rather than as separate keyword arguments: the
    sync then names the estate it projects and this record, and a further
    persistence choice widens the record instead of an interface every caller
    must read.

    """

    dry_run: bool = False
    now: cabc.Callable[[], dt.datetime] = utcnow
    upsert_strategy: UpsertStrategy = dataclasses.field(
        default_factory=lambda: _DEFAULT_UPSERT_STRATEGY
    )


def _record_totals(result: SyncResult, elapsed: float, *, dry_run: bool) -> None:
    """Count only settled changes and keep projections distinct from writes."""
    mode = str(dry_run).lower()
    telemetry.observe("registry.sync", elapsed, {"outcome": "success", "dry_run": mode})
    totals = {
        "created": result.repositories_created,
        "updated": result.repositories_updated,
        "deactivated": result.repositories_deactivated,
        "conflicted": len(result.repositories_conflicted),
        "left_disabled": result.repositories_left_disabled_count,
    }
    counter = telemetry.instruments().repositories
    for transition, total in totals.items():
        counter.add(total, {"transition": transition, "dry_run": mode})


def _record_failed_sync(
    estate_key: str,
    *,
    dry_run: bool,
    elapsed: float,
    error: Exception | asyncio.CancelledError,
) -> None:
    """Count one terminal failure without exposing private exception details."""
    outcome = "cancelled" if isinstance(error, asyncio.CancelledError) else "failure"
    if isinstance(error, RegistrySyncError):
        reason = error.reason
    elif isinstance(error, asyncio.CancelledError):
        reason = "Sync cancelled"
    else:
        reason = "Unexpected sync failure"
    telemetry.observe(
        "registry.sync", elapsed, {"outcome": outcome, "dry_run": str(dry_run).lower()}
    )
    log_sync_failed(
        estate_key,
        dry_run=dry_run,
        duration_seconds=elapsed,
        reason=reason,
    )


async def sync_from_catalogue(
    catalogue_session_factory: SessionFactory,
    silver_session_factory: SessionFactory,
    estate_key: str,
    *,
    options: SyncOptions | None = None,
) -> SyncResult:
    """Synchronize catalogue repositories to Silver for an estate.

    Parameters
    ----------
    catalogue_session_factory:
        Async session factory for the catalogue database.
    silver_session_factory:
        Async session factory for the Silver database.
    estate_key:
        The estate whose repositories should be synchronized.
    options:
        How the run persists its work: whether it rolls back after doing it
        (``dry_run``), the clock it stamps ``last_synced_at`` from, and the
        strategy that builds the insert ignoring an owner/name conflict.
        Omitted, a run persists, stamps one reading of ``utcnow``, and lets
        the session's dialect choose the upsert.

    Raises
    ------
    RegistrySyncError
        If the estate cannot be found or sync fails.

    """
    resolved = SyncOptions() if options is None else options
    started = time.perf_counter()
    try:
        with telemetry.span("registry.catalogue"):
            catalogue_repos, estate_id = await _load_catalogue_repositories_or_raise(
                catalogue_session_factory,
                estate_key,
            )
        plan = _SyncPlan(
            estate_key=estate_key,
            estate_id=estate_id,
            catalogue_repos=catalogue_repos,
        )
        with telemetry.span("registry.silver"):
            result = await _sync_catalogue_repositories_or_raise(
                silver_session_factory,
                plan,
                options=resolved,
            )
    except (Exception, asyncio.CancelledError) as exc:
        # A failed transaction publishes no per-repository transitions.
        _record_failed_sync(
            estate_key,
            dry_run=resolved.dry_run,
            elapsed=time.perf_counter() - started,
            error=exc,
        )
        raise
    elapsed = time.perf_counter() - started
    _record_totals(result, elapsed, dry_run=resolved.dry_run)
    log_sync_completed(
        result,
        dry_run=resolved.dry_run,
        duration_seconds=elapsed,
    )
    return result


async def _load_catalogue_repositories_or_raise(
    session_factory: SessionFactory,
    estate_key: str,
) -> tuple[dict[str, RepositoryRecord], str]:
    """Load catalogue repositories for an estate, raising RegistrySyncError."""
    try:
        load_result = await _load_catalogue_repositories(session_factory, estate_key)
    except SQLAlchemyError as exc:
        raise RegistrySyncError(estate_key, "Database error during sync") from exc

    if load_result is None:
        raise RegistrySyncError(estate_key, ESTATE_NOT_FOUND_REASON)

    return load_result


async def _sync_catalogue_repositories_or_raise(
    session_factory: SessionFactory,
    plan: _SyncPlan,
    *,
    options: SyncOptions,
) -> SyncResult:
    """Sync catalogue repositories into Silver, raising RegistrySyncError.

    A dry run rolls the transaction back, so the returned counts describe what
    a real run would have done without persisting any of it.
    """
    result = SyncResult(estate_key=plan.estate_key)
    try:
        async with session_factory() as session:
            transaction = await session.begin()
            events = await _sync_repositories(session, plan, result, options=options)
            if options.dry_run:
                # Flush first so constraints (for example the unique
                # owner/name pair) are evaluated before the rollback. Without
                # it a dry run could report counts for a sync that would fail.
                await session.flush()
                await transaction.rollback()
            else:
                await transaction.commit()
    except SQLAlchemyError as exc:
        # The recorded events describe work this transaction rolled back, so
        # they stay unpublished; the failure event is the whole record.
        raise RegistrySyncError(plan.estate_key, "Database error during sync") from exc
    events.publish(plan.estate_key, dry_run=options.dry_run)
    return result


def _catalogue_repository_map(
    projects: cabc.Iterable[ProjectRecord],
) -> dict[str, RepositoryRecord]:
    """Build a slug-indexed repository map from catalogue projects."""
    repos: dict[str, RepositoryRecord] = {}
    for project in projects:
        for component in project.components:
            if component.repository is not None:
                repos[component.repository.slug] = component.repository
    return repos


async def _load_catalogue_repositories(
    session_factory: SessionFactory, estate_key: str
) -> tuple[dict[str, RepositoryRecord], str] | None:
    """Load all repositories from the catalogue for an estate."""
    async with session_factory() as session:
        estate = await session.scalar(select(Estate).where(Estate.key == estate_key))
        if estate is None:
            return None

        projects = await session.scalars(
            select(ProjectRecord)
            .where(ProjectRecord.estate_id == estate.id)
            .options(
                selectinload(ProjectRecord.components).selectinload(
                    ComponentRecord.repository
                )
            )
        )

        return _catalogue_repository_map(projects), estate.id


async def _load_silver_repositories(
    session: AsyncSession,
    estate_id: str | None,
    catalogue_slugs: cabc.Iterable[str],
) -> dict[str, Repository]:
    """Load Silver rows the sync must see for this estate.

    That means rows the estate owns or that are unowned, plus every row whose
    slug the catalogue names. The second query is what makes a row owned by
    another estate visible as a conflict instead of an attempted insert.
    """
    rows: dict[str, Repository] = {}
    owned = await session.scalars(
        select(Repository).where(
            (Repository.estate_id == estate_id) | (Repository.estate_id.is_(None))
        )
    )
    for row in owned:
        rows[row.slug] = row

    pairs = [parse_repo_slug(slug) for slug in catalogue_slugs]
    if pairs:
        named = await session.scalars(
            select(Repository).where(
                tuple_(Repository.github_owner, Repository.github_name).in_(pairs)
            )
        )
        for row in named:
            rows.setdefault(row.slug, row)
    return rows


@dataclasses.dataclass(frozen=True, slots=True)
class _SyncPlan:
    """The catalogue view a sync applies, resolved before Silver is touched."""

    estate_key: str
    estate_id: str | None
    catalogue_repos: dict[str, RepositoryRecord]


@dataclasses.dataclass(frozen=True, slots=True)
class _SilverSyncContext:
    """Context for a Silver sync transaction."""

    session: AsyncSession
    silver_repos: dict[str, Repository]
    estate_key: str
    estate_id: str | None
    now: dt.datetime
    upsert_strategy: UpsertStrategy
    result: SyncResult
    events: SyncEventBuffer


def _silver_state(
    silver_repo: Repository,
    estate_id: str | None,
) -> SilverIngestionState:
    """Describe a Silver row in the terms the policy understands."""
    return SilverIngestionState(
        is_linked=silver_repo.catalogue_repository_id is not None,
        is_owned_by_estate=(
            silver_repo.estate_id is None or silver_repo.estate_id == estate_id
        ),
        ingestion_enabled=silver_repo.ingestion_enabled,
    )


async def _load_silver_repository(
    session: AsyncSession,
    slug: str,
    *,
    populate_existing: bool = False,
) -> Repository | None:
    """Load one Silver row by slug.

    The lookup runs in the sync's own transaction, so it observes whatever the
    racing sync already committed. ``populate_existing`` is for a re-read after
    a write lost a race: without it the identity map would return the cached
    pre-race instance and its stale attributes.
    """
    owner, name = parse_repo_slug(slug)
    statement = select(Repository).where(
        Repository.github_owner == owner,
        Repository.github_name == name,
    )
    if populate_existing:
        statement = statement.execution_options(populate_existing=True)
    return await session.scalar(statement)


async def _insert_or_reconcile(
    context: _SilverSyncContext,
    slug: str,
    cat_repo: RepositoryRecord,
    decision: IngestionDecision,
) -> None:
    """Insert a new Silver row, reporting a lost insert race as a conflict.

    Two estates can name the same repository and sync at the same time. Both
    then read no row and both try to insert; ``uq_repositories_owner_name``
    lets only one succeed. Ignoring the duplicate lets the losing sync re-read
    the winner and run the ordinary decision path again, so a row owned by
    another estate is reported in ``repositories_conflicted`` instead of
    aborting the whole sync.

    A conflict that leaves no row behind is not an owner/name race, so the
    plain insert runs and its ``IntegrityError`` reaches the caller for the
    409 mapping. A strategy that declines the upsert takes the same path.
    """
    row = _create_silver_repository(cat_repo, context, decision)
    outcome = await insert_ignoring_duplicates(
        context.session, row, context.upsert_strategy
    )
    if outcome is InsertOutcome.INSERTED:
        context.result.repositories_created += 1
        return
    if outcome is InsertOutcome.CONFLICT:
        winner = await _load_silver_repository(context.session, slug)
        if winner is not None:
            context.silver_repos[slug] = winner
            await _sync_one_repository(context, slug, cat_repo)
            return

    await insert_plainly(context.session, row)
    context.result.repositories_created += 1


async def _reconcile_lost_claim(
    context: _SilverSyncContext,
    slug: str,
    cat_repo: RepositoryRecord,
) -> IngestionDecision | None:
    """Reapply the ownership policy after an adoption claim lost a race.

    A lost claim does not prove another estate won the row: a concurrent sync
    of this same estate can have adopted it. Ownership must be judged from the
    committed row, so the reload defeats the identity map with
    ``populate_existing``; a plain select would return the cached pre-claim
    instance and the losing sync would overwrite the winner.

    Returns ``None`` when the row is gone or another estate owns it, which the
    caller reports as a conflict.
    """
    refreshed = await _load_silver_repository(
        context.session, slug, populate_existing=True
    )
    if refreshed is None:
        return None
    context.silver_repos[slug] = refreshed
    current = _silver_state(refreshed, context.estate_id)
    if not current.is_owned_by_estate:
        return None
    return decide_for_catalogue_repository(current, catalogue_active=cat_repo.is_active)


async def _sync_one_repository(
    context: _SilverSyncContext,
    slug: str,
    cat_repo: RepositoryRecord,
) -> None:
    """Sync a single catalogue repository into Silver."""
    silver_repo = context.silver_repos.get(slug)
    current = (
        None if silver_repo is None else _silver_state(silver_repo, context.estate_id)
    )
    decision = decide_for_catalogue_repository(
        current, catalogue_active=cat_repo.is_active
    )

    if decision.transition is IngestionTransition.CONFLICT:
        context.result.repositories_conflicted.append(slug)
        context.events.record_conflict(slug)
        return

    if silver_repo is None:
        await _insert_or_reconcile(context, slug, cat_repo, decision)
        return

    was_unowned = silver_repo.estate_id is None
    if not await claim_unowned_repository(
        context.session, silver_repo, context.estate_id
    ):
        decision = await _reconcile_lost_claim(context, slug, cat_repo)
        if decision is None:
            # The claim lost to another estate, which is a conflict just as
            # much as a row this sync loaded under that estate's ownership.
            context.result.repositories_conflicted.append(slug)
            context.events.record_conflict(slug)
            return
        silver_repo = context.silver_repos[slug]
    elif was_unowned and context.estate_id is not None:
        # The claim statement bypassed the identity map, so mirror it before
        # the metadata update flushes the row.
        silver_repo.estate_id = context.estate_id

    was_enabled = silver_repo.ingestion_enabled
    changed = _update_silver_repository(context, silver_repo, cat_repo, decision)
    if changed:
        context.result.repositories_updated += 1
    if silver_repo.ingestion_enabled != was_enabled:
        context.events.record_transition(
            slug,
            transition=decision.transition,
            enabled=silver_repo.ingestion_enabled,
        )

    if (
        decision.transition is IngestionTransition.PRESERVE
        and not decision.ingestion_enabled
    ):
        context.result.note_left_disabled(slug)


async def _sync_repositories(
    session: AsyncSession,
    plan: _SyncPlan,
    result: SyncResult,
    *,
    options: SyncOptions,
) -> SyncEventBuffer:
    """Project catalogue repositories into Silver, updating or creating.

    Returns the events recorded along the way. The caller publishes them only
    once the transaction settles, so a rolled-back change is never reported as
    one that happened.
    """
    silver_repos = await _load_silver_repositories(
        session, plan.estate_id, plan.catalogue_repos
    )

    context = _SilverSyncContext(
        session=session,
        silver_repos=silver_repos,
        estate_key=plan.estate_key,
        estate_id=plan.estate_id,
        now=options.now(),
        upsert_strategy=options.upsert_strategy,
        result=result,
        events=SyncEventBuffer(),
    )

    # One sorted pass over both phases, flushing each slug before the next.
    # Two estates syncing the same repositories must take their row locks in
    # the same order, or each can hold a row the other is waiting for and
    # Postgres resolves it by aborting one of them. Catalogue order is not
    # guaranteed to agree between estates, and a separate removal pass would
    # give the two phases two different orders, so the union is walked once and
    # every write for a slug is flushed before the next slug is touched.
    for slug in sorted(set(plan.catalogue_repos) | set(silver_repos)):
        if slug in plan.catalogue_repos:
            await _sync_one_repository(context, slug, plan.catalogue_repos[slug])
        else:
            await _deactivate_removed_repository(context, slug)
        await session.flush()

    return context.events


def _create_silver_repository(
    cat_repo: RepositoryRecord,
    context: _SilverSyncContext,
    decision: IngestionDecision,
) -> Repository:
    """Create a new Silver repository from a catalogue record."""
    return Repository(
        github_owner=cat_repo.owner,
        github_name=cat_repo.name,
        default_branch=cat_repo.default_branch,
        estate_id=context.estate_id,
        catalogue_repository_id=cat_repo.id,
        ingestion_enabled=decision.ingestion_enabled,
        documentation_paths=list(cat_repo.documentation_paths),
        last_synced_at=context.now,
    )


async def _deactivate_removed_repository(
    context: _SilverSyncContext,
    slug: str,
) -> None:
    """Deactivate one repository that is no longer in this estate's catalogue.

    The policy decision is made from the loaded view; the write is conditional
    in the database, so a claim or a disable that landed after the load leaves
    nothing to change. See
    :func:`ghillie.registry.storage.deactivate_if_still_enabled` for why those
    conditions travel with the UPDATE rather than being judged here.
    """
    silver_repo = context.silver_repos[slug]
    decision = decide_for_removed_repository(
        _silver_state(silver_repo, context.estate_id)
    )
    if decision.transition is not IngestionTransition.DISABLE_REMOVED:
        return
    if not silver_repo.ingestion_enabled:
        return

    if not await deactivate_if_still_enabled(
        context.session, silver_repo, context.estate_id, context.now
    ):
        # Another writer claimed the row, or disabled it, after this sync
        # loaded its view. Neither is a change this sync made.
        return
    context.result.repositories_deactivated += 1
    context.events.record_transition(
        slug,
        transition=decision.transition,
        enabled=False,
    )


def _update_silver_repository(
    context: _SilverSyncContext,
    silver_repo: Repository,
    cat_repo: RepositoryRecord,
    decision: IngestionDecision,
) -> bool:
    """Update Silver repository fields from catalogue; return True if changed."""
    # Define field mappings: (silver_field, catalogue_value)
    field_updates = [
        ("default_branch", cat_repo.default_branch),
        ("estate_id", context.estate_id),
        ("catalogue_repository_id", cat_repo.id),
    ]

    changed = False

    # Apply scalar field updates
    for field_name, new_value in field_updates:
        if getattr(silver_repo, field_name) != new_value:
            setattr(silver_repo, field_name, new_value)
            changed = True

    # The policy owns ingestion; metadata never implies a toggle change.
    if silver_repo.ingestion_enabled != decision.ingestion_enabled:
        silver_repo.ingestion_enabled = decision.ingestion_enabled
        changed = True

    # Handle documentation_paths separately (list comparison)
    new_paths = list(cat_repo.documentation_paths)
    if silver_repo.documentation_paths != new_paths:
        silver_repo.documentation_paths = new_paths
        changed = True

    if changed:
        silver_repo.last_synced_at = context.now

    return changed
