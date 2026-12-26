"""Coordinate a single catalogue transaction and its synchronous entry points.

CatalogueImporter.import_path parses a file before calling import_catalogue.
The latter owns commit, dry-run rollback and import history. It delegates row
changes to reconciliation. Synchronous callers such as import_actor use
run_sync. The importer facade preserves the public imports for applications.

build_importer_from_url constructs an importer for a database URL. A supplied
commit SHA identifies a revision within one estate, so a second estate can
import the same commit independently. Repeating a recorded SHA for that
estate skips reconciliation and returns a skipped result.
"""

from __future__ import annotations

import asyncio
import typing as typ
from pathlib import (
    Path,  # noqa: TC003 - Runtime annotations are part of the public API.
)

from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from .import_result import CatalogueImportResult
from .loader import load_catalogue
from .storage import (
    CatalogueImportRecord,
    Estate,
    init_catalogue_storage,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncSessionTransaction

    from .models import Catalogue

from .import_changes import set_if_changed
from .reconciliation import (
    ComponentReconciler,
    reconcile_edges,
    reconcile_projects,
)

SessionFactory = async_sessionmaker[AsyncSession]


class CatalogueImporter:
    """Import catalogue files into the persistence layer.

    Parameters
    ----------
    session_factory:
        Async session factory (or zero-arg callable returning one) bound to the
        target database.
    estate_key:
        Slug for the estate being reconciled.
    estate_name:
        Optional display name for the estate.

    Notes
    -----
    Each call to :meth:`import_catalogue` or :meth:`import_path` runs inside a
    single transaction, is idempotent per estate+commit, and prunes only records
    no longer referenced within the same estate.

    """

    def __init__(
        self,
        session_factory: SessionFactory | cabc.Callable[[], AsyncSession],
        *,
        estate_key: str = "default",
        estate_name: str | None = None,
    ) -> None:
        """Configure importer with the session factory and estate identity."""
        self._session_factory = session_factory
        self.estate_key = estate_key
        self.estate_name = estate_name or estate_key

    async def import_path(
        self,
        catalogue_path: Path,
        *,
        commit_sha: str | None = None,
        dry_run: bool = False,
    ) -> CatalogueImportResult:
        """Load and import a catalogue file from disk.

        Parameters
        ----------
        catalogue_path:
            Path to the YAML catalogue.
        commit_sha:
            Optional commit SHA for idempotency tracking.
        dry_run:
            When true, run the reconciliation and roll it back, returning the
            counts it would have produced.

        Returns
        -------
        CatalogueImportResult
            Summary of the reconciliation run.

        """
        catalogue = load_catalogue(catalogue_path)
        return await self.import_catalogue(
            catalogue, commit_sha=commit_sha, dry_run=dry_run
        )

    async def import_catalogue(
        self,
        catalogue: Catalogue,
        *,
        commit_sha: str | None = None,
        dry_run: bool = False,
    ) -> CatalogueImportResult:
        """Validate and reconcile an in-memory catalogue instance.

        Parameters
        ----------
        catalogue:
            Parsed catalogue instance.
        commit_sha:
            Optional commit SHA for idempotency tracking.
        dry_run:
            When true, run the reconciliation and roll it back, returning the
            counts it would have produced.

        Returns
        -------
        CatalogueImportResult
            Summary of reconciliation effects.

        Raises
        ------
        CatalogueValidationError
            If the catalogue is structurally invalid.

        """
        result = CatalogueImportResult(self.estate_key, commit_sha)

        # Defensive: callers passing in-memory catalogues may bypass loader
        # validation; enforce structural checks here to guarantee global
        # component-key uniqueness across the estate and valid edges.
        from .validation import validate_catalogue  # local import to avoid cycles

        validate_catalogue(catalogue)

        async with self._session_factory() as session:
            transaction = await session.begin()
            estate = await self._ensure_estate(session)
            existing_import = None
            if commit_sha:
                existing_import = await session.scalar(
                    select(CatalogueImportRecord).where(
                        CatalogueImportRecord.commit_sha == commit_sha,
                        CatalogueImportRecord.estate_id == estate.id,
                    )
                )
                if existing_import:
                    result.skipped = True
                    await self._finish(transaction, session, dry_run=dry_run)
                    return result

            project_index = await reconcile_projects(session, estate, catalogue, result)
            component_index = await ComponentReconciler(session, result).reconcile(
                project_index, estate.id, catalogue
            )
            await reconcile_edges(session, component_index, catalogue, result)

            if commit_sha and existing_import is None:
                session.add(
                    CatalogueImportRecord(
                        estate_id=estate.id,
                        commit_sha=commit_sha,
                    )
                )

            await self._finish(transaction, session, dry_run=dry_run)

        return result

    async def _finish(
        self,
        transaction: AsyncSessionTransaction,
        session: AsyncSession,
        *,
        dry_run: bool,
    ) -> None:
        """Commit the reconciliation, or flush and roll it back for a dry run.

        A dry run flushes first so constraints (for example the unique
        owner/name pair) are evaluated before the rollback. Without it a dry run
        could report counts for an import that would fail.
        """
        if not dry_run:
            await transaction.commit()
            return
        await session.flush()
        await transaction.rollback()

    def run_sync(
        self, catalogue_path: Path, *, commit_sha: str | None = None
    ) -> CatalogueImportResult:
        """Run the importer synchronously for blocking contexts.

        Parameters
        ----------
        catalogue_path:
            Path to the YAML catalogue to import.
        commit_sha:
            Optional commit SHA to record for idempotency tracking.

        Returns
        -------
        CatalogueImportResult
            Summary of reconciliation effects.

        Notes
        -----
        This helper wraps :meth:`import_path` with ``asyncio.run`` and must be
        called only from synchronous code paths where no event loop is running
        (for example, CLI entrypoints or Dramatiq actors).

        """
        return asyncio.run(self.import_path(catalogue_path, commit_sha=commit_sha))

    async def _ensure_estate(self, session: AsyncSession) -> Estate:
        """Upsert the estate record and return the managed instance."""
        estate = await session.scalar(
            select(Estate).where(Estate.key == self.estate_key)
        )
        if estate:
            # Catalogues carry no estate description, so a rename must not clear
            # one maintained outside the catalogue.
            set_if_changed(estate, "name", self.estate_name)
            return estate

        estate = Estate(key=self.estate_key, name=self.estate_name)
        session.add(estate)
        await session.flush()
        return estate


def _session_factory_from_engine(engine: AsyncEngine) -> SessionFactory:
    """Create an async session factory with expire_on_commit disabled."""
    return async_sessionmaker(engine, expire_on_commit=False)


def build_importer_from_url(
    database_url: str,
    *,
    estate_key: str = "default",
    estate_name: str | None = None,
) -> CatalogueImporter:
    """Construct an importer from a database URL in synchronous contexts.

    Parameters
    ----------
    database_url:
        SQLAlchemy URL for the catalogue database.
    estate_key:
        Slug identifying the estate to reconcile.
    estate_name:
        Human-friendly estate name; defaults to ``estate_key`` when omitted.

    Returns
    -------
    CatalogueImporter
        An importer bound to a session factory for the given database.

    Notes
    -----
    This helper calls ``asyncio.run`` to initialise the schema and should only
    be used from synchronous startup or worker bootstrap code where no event
    loop is running. In asynchronous contexts, construct an ``AsyncEngine``,
    ``await init_catalogue_storage(engine)``, and pass an ``async_sessionmaker``
    into :class:`CatalogueImporter` directly.

    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:  # pragma: no cover - sanity guard
        message = (
            "build_importer_from_url must be called from sync code; use an "
            "AsyncEngine + init_catalogue_storage + CatalogueImporter in async contexts"
        )
        raise RuntimeError(message)

    engine = create_async_engine(database_url, future=True)
    asyncio.run(init_catalogue_storage(engine))
    return CatalogueImporter(
        _session_factory_from_engine(engine),
        estate_key=estate_key,
        estate_name=estate_name,
    )
