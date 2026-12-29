"""Engine-free orchestration checks for the estate application service."""

from unittest import mock

import pytest

from ghillie.catalogue.import_result import CatalogueImportResult
from ghillie.catalogue.loader import parse_catalogue_text
from ghillie.estate.collaborators import EstateCatalogue, EstateRegistry
from ghillie.estate.models import CatalogueImportRequest, EstateRow, PageRequest
from ghillie.estate.service import EstateManagementService
from ghillie.registry.models import SyncResult
from tests.unit.estate_test_helpers import catalogue_document


class _MemoryCatalogue:
    """Hold one estate and its import history without an engine."""

    def __init__(self) -> None:
        """Seed a known estate and empty call histories."""
        self.row = EstateRow("1", "alpha", "Alpha", None, None, None)
        self.imports: list[tuple[str, str, str | None]] = []
        self.lookups: list[str] = []

    async def list_estates(self, *, limit: int, offset: int) -> list[EstateRow]:
        """Apply the requested page to the single stored estate."""
        return [self.row][offset : offset + limit]

    async def get_estate_by_key(self, estate_key: str) -> EstateRow | None:
        """Record every lookup, including unsuccessful ones."""
        self.lookups.append(estate_key)
        return self.row if estate_key == self.row.key else None

    async def apply_import(
        self,
        estate_key: str,
        request: CatalogueImportRequest,
        *,
        estate_name: str | None,
    ) -> CatalogueImportResult:
        """Record the resolved name and report one project update."""
        self.imports.append((estate_key, request.commit_sha, estate_name))
        return CatalogueImportResult(
            estate_key=estate_key, commit_sha=request.commit_sha, projects_updated=1
        )


@pytest.mark.asyncio
async def test_import_and_sync_use_engine_free_driven_ports() -> None:
    """Exercise estate lookup and both orchestration paths with pure doubles."""
    catalogue = _MemoryCatalogue()
    registry = mock.create_autospec(EstateRegistry, instance=True)
    registry.sync_registry.return_value = SyncResult(
        estate_key="alpha", repositories_updated=2
    )
    service = EstateManagementService(catalogue, registry=registry)
    request = CatalogueImportRequest(
        parse_catalogue_text(catalogue_document()), "commit-1"
    )

    imported = await service.import_catalogue("alpha", request)
    synchronized = await service.sync_registry("alpha", dry_run=False)

    assert catalogue.imports == [("alpha", "commit-1", "Alpha")], (
        "resolve the existing estate name before importing"
    )
    assert catalogue.lookups == ["alpha", "alpha"], (
        "look up the estate once per operation"
    )
    assert imported.projects.updated == 1, "return the catalogue update count"
    assert synchronized.repositories_updated == 2, "return the registry update count"
    registry.sync_registry.assert_awaited_once_with("alpha", dry_run=False)


@pytest.mark.asyncio
async def test_estate_reads_and_toggles_use_injected_ports() -> None:
    """Exercise pagination and a registry mutation without opening a database."""
    catalogue = mock.create_autospec(EstateCatalogue, instance=True)
    catalogue.list_estates.return_value = [
        EstateRow("1", "alpha", "Alpha", None, None, None),
        EstateRow("2", "beta", "Beta", None, None, None),
    ]
    registry = mock.create_autospec(EstateRegistry, instance=True)
    registry.set_ingestion.return_value = True
    service = EstateManagementService(catalogue, registry=registry)

    page = await service.list_estates(PageRequest(limit=1))
    assert [row.key for row in page.items] == ["alpha"], (
        "exclude the lookahead row from the page"
    )
    assert page.next_offset == 1, "resume after the returned estate"
    catalogue.list_estates.assert_awaited_once_with(limit=2, offset=0)
    await service.set_ingestion("org", "alpha", enabled=True)
    registry.set_ingestion.assert_awaited_once_with("org", "alpha", enabled=True)
