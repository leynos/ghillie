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
    """Bind translated catalogue operations to one session factory."""

    sessions: async_sessionmaker[AsyncSession]
    importer_factory: cabc.Callable[..., CatalogueImporter] = CatalogueImporter

    async def list_estates(self, *, limit: int, offset: int) -> list[EstateRow]:
        """Read a page from the catalogue."""
        return await persistence.list_estates(self.sessions, limit=limit, offset=offset)

    async def get_estate_by_key(self, estate_key: str) -> EstateRow | None:
        """Read one catalogue entry."""
        return await persistence.get_estate_by_key(self.sessions, estate_key)

    async def apply_import(
        self,
        estate_key: str,
        request: CatalogueImportRequest,
        *,
        estate_name: str | None,
    ) -> CatalogueImportResult:
        """Build an importer scoped to the resolved estate."""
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
    """Bind translated registry operations to the configured service."""

    registry: RepositoryRegistryService

    async def sync_registry(self, estate_key: str, *, dry_run: bool) -> SyncResult:
        """Synchronize one estate."""
        return await persistence.sync_registry(
            self.registry, estate_key, dry_run=dry_run
        )

    async def list_repositories(
        self, estate_id: str, query: RepositoryQuery
    ) -> list[RepositoryInfo]:
        """Read a page from the registry."""
        return await persistence.list_repositories(self.registry, estate_id, query)

    async def set_ingestion(self, owner: str, name: str, *, enabled: bool) -> bool:
        """Apply an operator toggle."""
        return await persistence.set_ingestion(
            self.registry, owner, name, enabled=enabled
        )
