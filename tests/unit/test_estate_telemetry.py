"""Check the exported estate signals without contacting an OTLP collector."""

import typing as typ

import httpx
import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ghillie import telemetry
from ghillie.api.app import AppDependencies, create_app
from ghillie.api.factory import build_estate_service
from ghillie.registry.errors import RegistrySyncError
from ghillie.registry.sync import sync_from_catalogue
from tests.unit.estate_test_helpers import catalogue_document

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@pytest.fixture
def signals(
    monkeypatch: pytest.MonkeyPatch,
) -> cabc.Iterator[tuple[InMemoryMetricReader, InMemorySpanExporter]]:
    """Capture SDK output with isolated providers."""
    reader = InMemoryMetricReader()
    exporter = InMemorySpanExporter()
    meters = MeterProvider(metric_readers=[reader])
    traces = TracerProvider()
    traces.add_span_processor(SimpleSpanProcessor(exporter))
    instruments = telemetry.Instruments(
        meters.get_meter("test"), traces.get_tracer("test")
    )
    monkeypatch.setattr(telemetry, "instruments", lambda: instruments)
    try:
        yield reader, exporter
    finally:
        meters.shutdown()
        traces.shutdown()


@pytest.mark.asyncio
async def test_estate_import_and_sync_export_bounded_signals(
    session_factory: async_sessionmaker[AsyncSession],
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
) -> None:
    """Follow an HTTP upload into the catalogue and both sync phases."""
    reader, exporter = signals
    await _exercise_estate_api(session_factory)
    _assert_storage_spans(exporter)
    _assert_bounded_metrics(reader)


async def _exercise_estate_api(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Exercise all five HTTP endpoints with private input values."""
    app = create_app(
        AppDependencies(estate_service=build_estate_service(session_factory))
    )
    transport = httpx.ASGITransport(app=typ.cast("typ.Any", app))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/estates/private-key/catalogue-import",
            json={
                "catalogue_yaml": catalogue_document(),
                "commit_sha": "private-revision",
            },
        )
        assert response.status_code == 200, response.text
        response = await client.post("/estates/private-key/registry-sync")
        assert response.status_code == 200, response.text
        for path in ("/estates", "/estates/private-key/repositories"):
            response = await client.get(path)
            assert response.status_code == 200, response.text
        response = await client.patch(
            "/repositories/org/alpha/ingestion", json={"ingestion_enabled": False}
        )
        assert response.status_code == 200, response.text


def _assert_storage_spans(exporter: InMemorySpanExporter) -> None:
    """Check that parsing, persistence and both sync phases are observable."""
    spans = exporter.get_finished_spans()
    assert {span.name for span in spans} >= {
        "estate.parse_catalogue",
        "estate.list_estates",
        "estate.list_repositories",
        "estate.set_ingestion",
        "estate.get_estate_by_key",
        "estate.import_catalogue",
        "estate.sync_registry",
        "registry.catalogue",
        "registry.silver",
    }


def _assert_bounded_metrics(reader: InMemoryMetricReader) -> None:
    """Check labels and counts for the five requests and three mutations."""
    data = reader.get_metrics_data()
    assert data is not None
    [resource] = data.resource_metrics
    [scope] = resource.scope_metrics
    points = {metric.name: list(metric.data.data_points) for metric in scope.metrics}
    assert set(points) == {
        "ghillie.estate.http.count",
        "ghillie.estate.http.duration",
        "ghillie.estate.mutation.count",
        "ghillie.estate.mutation.duration",
        "ghillie.registry.sync.count",
        "ghillie.registry.sync.duration",
        "ghillie.registry.repositories",
    }
    assert len(points["ghillie.estate.http.count"]) == 5
    assert len(points["ghillie.estate.mutation.count"]) == 3
    for series in points.values():
        for point in series:
            assert "private-" not in str(point.attributes)
    assert {
        (point.attributes or {})["transition"]
        for point in points["ghillie.registry.repositories"]
    } == {"created", "updated", "deactivated", "conflicted", "left_disabled"}


def test_failure_span_redacts_exception(
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
) -> None:
    """Mark a failed operation without exporting SQL or exception details."""
    _, exporter = signals
    with pytest.raises(ValueError, match="private"), telemetry.span("registry.silver"):
        raise ValueError("private")
    [span] = exporter.get_finished_spans()
    assert not span.status.is_ok
    assert not span.events
    assert span.status.description is None


@pytest.mark.asyncio
async def test_failed_sync_records_latency_without_transitions(
    session_factory: async_sessionmaker[AsyncSession],
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
) -> None:
    """A missing estate fails before Silver and has no repository effects."""
    reader, exporter = signals
    with pytest.raises(RegistrySyncError):
        await sync_from_catalogue(session_factory, session_factory, "missing")
    [span] = exporter.get_finished_spans()
    assert span.name == "registry.catalogue"
    assert not span.status.is_ok
    data = reader.get_metrics_data()
    assert data is not None
    [resource] = data.resource_metrics
    [scope] = resource.scope_metrics
    assert {metric.name for metric in scope.metrics} == {
        "ghillie.registry.sync.count",
        "ghillie.registry.sync.duration",
    }
    for metric in scope.metrics:
        [point] = metric.data.data_points
        assert point.attributes == {"outcome": "failure", "dry_run": "false"}
