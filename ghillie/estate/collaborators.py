"""Driven ports for catalogue storage and registry operations."""

from __future__ import annotations

import typing as typ

if typ.TYPE_CHECKING:
    from ghillie.catalogue.import_result import CatalogueImportResult
    from ghillie.estate.models import CatalogueImportRequest, EstateRow, RepositoryQuery
    from ghillie.registry.models import RepositoryInfo, SyncResult


class EstateCatalogue(typ.Protocol):
    """Catalogue operations required by estate management."""

    async def list_estates(self, *, limit: int, offset: int) -> list[EstateRow]:
        """Read an ordered slice including latest imports."""
        ...

    async def get_estate_by_key(self, estate_key: str) -> EstateRow | None:
        """Look up an estate before import or sync."""
        ...

    async def apply_import(
        self,
        estate_key: str,
        request: CatalogueImportRequest,
        *,
        estate_name: str | None,
    ) -> CatalogueImportResult:
        """Apply a validated revision with the resolved display name."""
        ...


class EstateRegistry(typ.Protocol):
    """Registry operations required by estate management."""

    async def sync_registry(self, estate_key: str, *, dry_run: bool) -> SyncResult:
        """Project an estate into the registry."""
        ...

    async def list_repositories(
        self, estate_id: str, query: RepositoryQuery
    ) -> list[RepositoryInfo]:
        """Read matching registered repositories."""
        ...

    async def set_ingestion(self, owner: str, name: str, *, enabled: bool) -> bool:
        """Return whether the requested toggle changed state."""
        ...
