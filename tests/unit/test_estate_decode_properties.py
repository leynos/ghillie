"""Properties of pre-dispatch outcomes and cross-clock import timing."""

import asyncio
import typing as typ
from unittest import mock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ghillie.api.estate.decode import DecodeDependencies, decode_import
from ghillie.api.estate.schemas import ImportCatalogueRequest
from ghillie.catalogue.import_result import CatalogueImportResult
from ghillie.catalogue.loader import parse_catalogue_text
from ghillie.catalogue.validation import CatalogueValidationError
from ghillie.estate.collaborators import EstateCatalogue, EstateRegistry
from ghillie.estate.errors import CatalogueRejectedError, InvalidEstateKeyError
from ghillie.estate.models import EstateRow
from ghillie.estate.observability import MutationOutcome, MutationRecorder
from ghillie.estate.service import EstateManagementService
from tests.unit.estate_test_helpers import catalogue_document


class _StepClock:
    """Return two readings from one independently based clock."""

    def __init__(self, origin: float, interval: float) -> None:
        """Keep the origin and step independent of the other clock."""
        self.origin = origin
        self.interval = interval
        self.calls = 0

    def __call__(self) -> float:
        """Return the next reading."""
        value = self.origin + self.calls * self.interval
        self.calls += 1
        return value


@pytest.mark.asyncio
@settings(max_examples=12, deadline=None)
@given(
    failure=st.sampled_from(("key", "validation", "exception", "cancelled")),
    marker=st.text(alphabet="abcdef012345", min_size=1, max_size=12),
)
async def test_decode_failure_records_one_terminal_outcome(
    failure: str, marker: str
) -> None:
    """Every pre-dispatch exception leaves exactly one D21 outcome."""
    recorder = MutationRecorder()
    body = ImportCatalogueRequest(commit_sha="c1", catalogue_yaml=marker)
    estate_key = "" if failure == "key" else "demo"
    parser_calls: list[str] = []

    def reject(document: str) -> typ.NoReturn:
        """Raise the generated pre-dispatch failure."""
        parser_calls.append(document)
        match failure:
            case "validation":
                raise CatalogueValidationError([marker])
            case "cancelled":
                raise asyncio.CancelledError
            case _:
                raise ValueError(marker)

    service = mock.AsyncMock()
    expected_error = {
        "key": InvalidEstateKeyError,
        "validation": CatalogueRejectedError,
        "exception": ValueError,
        "cancelled": asyncio.CancelledError,
    }[failure]

    async def decode_then_dispatch() -> None:
        """Reach the service only when decoding returns successfully."""
        request = await decode_import(
            estate_key,
            body,
            dry_run=False,
            dependencies=DecodeDependencies(recorder, reject),
        )
        await service.import_catalogue(estate_key, request)

    with (
        mock.patch.object(recorder, "record_mutation") as recorded,
        pytest.raises(expected_error),
    ):
        await decode_then_dispatch()
    service.import_catalogue.assert_not_awaited()
    assert recorded.call_count == 1, "one failed decode needs one terminal record"
    assert recorded.call_args.args[0].operation == "estate.import", (
        "the D21 record should name catalogue import"
    )
    outcome = recorded.call_args.kwargs["outcome"]
    expected = (
        MutationOutcome.CANCELLED if failure == "cancelled" else MutationOutcome.FAILED
    )
    assert outcome is expected, "the terminal outcome should describe the exit"
    assert len(parser_calls) == (0 if failure == "key" else 1), (
        "invalid keys must fail before parser dispatch"
    )


@pytest.mark.asyncio
@settings(max_examples=12, deadline=None)
@given(
    decode_origin=st.integers(min_value=1, max_value=1000),
    service_origin=st.integers(min_value=1, max_value=1000),
    decode_steps=st.integers(min_value=1, max_value=100),
    service_steps=st.integers(min_value=1, max_value=100),
)
async def test_import_duration_adds_independent_clock_intervals(
    decode_origin: int,
    service_origin: int,
    decode_steps: int,
    service_steps: int,
) -> None:
    """The service record combines intervals without comparing clock origins."""
    decode_interval = decode_steps / 4
    service_interval = service_steps / 4
    decode_recorder = MutationRecorder(
        clock=_StepClock(float(decode_origin), decode_interval)
    )
    service_recorder = MutationRecorder(
        clock=_StepClock(float(service_origin), service_interval)
    )
    catalogue = mock.create_autospec(EstateCatalogue, instance=True)
    catalogue.get_estate_by_key.return_value = EstateRow(
        "1", "demo", "Demo", None, None, None
    )
    catalogue.apply_import.return_value = CatalogueImportResult("demo", "c1")
    registry = mock.create_autospec(EstateRegistry, instance=True)
    service = EstateManagementService(
        catalogue, registry=registry, recorder=service_recorder
    )
    body = ImportCatalogueRequest(commit_sha="c1", catalogue_yaml="unused")
    request = await decode_import(
        "demo",
        body,
        dry_run=False,
        dependencies=DecodeDependencies(
            decode_recorder,
            lambda _: parse_catalogue_text(catalogue_document()),
        ),
    )
    with mock.patch.object(service_recorder, "record_mutation") as recorded:
        await service.import_catalogue("demo", request)
    assert recorded.call_count == 1, "one import needs one terminal record"
    record = recorded.call_args.args[0]
    elapsed = service_recorder.elapsed_seconds(record)
    assert elapsed == pytest.approx(decode_interval + service_interval), (
        "decode and service intervals should add across independent clocks"
    )
