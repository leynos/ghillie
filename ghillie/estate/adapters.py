"""Bind the estate ports to the storage operations and failure translators."""

from __future__ import annotations

import dataclasses
import typing as typ

from ghillie.catalogue.import_service import CatalogueImporter
from ghillie.estate import persistence

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from ghillie.catalogue.import_result import CatalogueImportResult
    from ghillie.estate.models import CatalogueImportRequest, EstateRow, RepositoryQuery
    from ghillie.registry.models import RepositoryInfo, SyncResult
    from ghillie.registry.service import RepositoryRegistryService


@dataclasses.dataclass(frozen=True, slots=True)
class CatalogueAdapter:
    """Bind translated catalogue operations to one session factory.

    Parameters
    ----------
    sessions
        Factory for catalogue reads and import transactions.
    importer_factory
        Construct an importer for the estate named by each request.

    """

    sessions: async_sessionmaker[AsyncSession]
    importer_factory: cabc.Callable[..., CatalogueImporter] = CatalogueImporter

    async def list_estates(self, *, limit: int, offset: int) -> list[EstateRow]:
        """Read a page from the catalogue.

        Parameters
        ----------
        limit
            Maximum number of rows to return.
        offset
            Number of ordered rows to skip.

        Returns
        -------
        list[EstateRow]
            Estates in key order.

        Raises
        ------
        StorageUnavailableError
            If the catalogue database cannot be read.

        """
        return await persistence.list_estates(self.sessions, limit=limit, offset=offset)

    async def get_estate_by_key(self, estate_key: str) -> EstateRow | None:
        """Read one catalogue entry.

        Parameters
        ----------
        estate_key
            Estate key to look up.

        Returns
        -------
        EstateRow or None
            The matching estate, or ``None`` when no estate has that key.

        Raises
        ------
        StorageUnavailableError
            If the catalogue database cannot be read.

        """
        return await persistence.get_estate_by_key(self.sessions, estate_key)

    async def apply_import(
        self,
        estate_key: str,
        request: CatalogueImportRequest,
        *,
        estate_name: str | None,
    ) -> CatalogueImportResult:
        """Build an importer scoped to the resolved estate.

        Parameters
        ----------
        estate_key
            Estate whose catalogue to reconcile.
        request
            Parsed catalogue, source revision and dry-run flag.
        estate_name
            Resolved display name, or None to use the importer's default.

        Returns
        -------
        CatalogueImportResult
            The counts and skip state the importer produced.

        Raises
        ------
        EstateConflictError
            If a uniqueness constraint rejects the write.
        StorageUnavailableError
            If the catalogue database cannot be written.

        """
        importer = self.importer_factory(
            self.sessions, estate_key=estate_key, estate_name=estate_name
        )
        return await persistence.import_catalogue(
            importer,
            request.catalogue,
            commit_sha=request.commit_sha,
            dry_run=request.dry_run,
        )


@dataclasses.dataclass(frozen=True, slots=True)
class RegistryAdapter:
    """Bind translated registry operations to the configured service.

    Parameters
    ----------
    registry
        Service that projects catalogue repositories into Silver and
        manages their ingestion state.

    """

    registry: RepositoryRegistryService

    async def sync_registry(self, estate_key: str, *, dry_run: bool) -> SyncResult:
        """Synchronize one estate.

        Parameters
        ----------
        estate_key
            Key of the estate whose repositories should be synchronized.
        dry_run
            When true, report the counts without persisting them.

        Returns
        -------
        SyncResult
            Counts, conflicts, and repositories left disabled by the sync.

        Raises
        ------
        EstateNotFoundError
            If the registry reports that the estate does not exist.
        EstateConflictError
            If a uniqueness constraint rejects the projection.
        RegistrySyncFailedError
            If the registry reports another sync error, or if an unwrapped
            SQLAlchemy error other than an integrity error reaches the
            adapter. Unrecognized exceptions propagate unchanged.
        StorageUnavailableError
            If the registry wraps a connection-level outage.

        """
        return await persistence.sync_registry(
            self.registry, estate_key, dry_run=dry_run
        )

    async def list_repositories(
        self, estate_id: str, query: RepositoryQuery
    ) -> list[RepositoryInfo]:
        """Read a page from the registry.

        Parameters
        ----------
        estate_id
            Database identifier of the estate.
        query
            Ingestion filter and the page size and offset to read.

        Returns
        -------
        list[RepositoryInfo]
            Repositories in the registry's order.

        Raises
        ------
        StorageUnavailableError
            If the registry database cannot be read.

        """
        return await persistence.list_repositories(self.registry, estate_id, query)

    async def set_ingestion(self, owner: str, name: str, *, enabled: bool) -> bool:
        """Apply an operator toggle.

        Parameters
        ----------
        owner
            Repository owner.
        name
            Repository name.
        enabled
            Desired ingestion state.

        Returns
        -------
        bool
            Whether the stored state changed.

        Raises
        ------
        RepositoryNotFoundError
            If no repository has that owner and name.
        StorageUnavailableError
            If the registry database cannot be written.

        """
        return await persistence.set_ingestion(
            self.registry, owner, name, enabled=enabled
        )
