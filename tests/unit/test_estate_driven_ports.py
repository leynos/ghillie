"""Engine-free orchestration checks for the estate application service."""

from unittest import mock

import pytest

from ghillie.estate.collaborators import EstateCatalogue, EstateRegistry
from ghillie.estate.models import EstateRow, PageRequest
from ghillie.estate.service import EstateManagementService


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
    assert [row.key for row in page.items] == ["alpha"]
    assert page.next_offset == 1
    catalogue.list_estates.assert_awaited_once_with(limit=2, offset=0)
    await service.set_ingestion("org", "alpha", enabled=True)
    registry.set_ingestion.assert_awaited_once_with("org", "alpha", enabled=True)
