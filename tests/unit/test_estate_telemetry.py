"""Check the exported estate signals without contacting an OTLP collector."""

import asyncio
import typing as typ
from unittest import mock

import httpx
import pytest
from opentelemetry.exporter.otlp.proto.http import metric_exporter, trace_exporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ghillie import telemetry
from ghillie.api.app import AppDependencies, create_app
from ghillie.api.factory import build_estate_service
from ghillie.estate.errors import StorageUnavailableError
from ghillie.estate.ports import EstateManagement
from ghillie.registry import sync as sync_module
from ghillie.registry.errors import RegistrySyncError
from ghillie.registry.sync import SyncOptions, sync_from_catalogue
from tests.helpers.femtologging_capture import capture_femto_logs
from tests.unit.estate_test_helpers import catalogue_document, import_catalogue

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from ghillie.registry.models import SyncResult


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
    _assert_estate_series(
        reader,
        "http",
        [
            {"operation": op, "outcome": "succeeded", "status_class": "2xx"}
            for op in (
                "list_estates",
                "import_catalogue",
                "sync_registry",
                "list_repositories",
                "set_ingestion",
            )
        ],
    )
    _assert_estate_series(
        reader,
        "mutation",
        [
            {"operation": op, "outcome": "succeeded"}
            for op in ("estate.import", "estate.registry-sync", "estate.set-ingestion")
        ],
    )
    for series in points.values():
        for point in series:
            assert "private-" not in str(point.attributes)
    assert {
        (point.attributes or {})["transition"]
        for point in points["ghillie.registry.repositories"]
    } == {"created", "updated", "deactivated", "conflicted", "left_disabled"}


def _assert_estate_series(
    reader: InMemoryMetricReader, scope: str, expected: list[dict[str, str]]
) -> None:
    """Match each count and duration to exactly one expected request."""
    prefix = f"ghillie.estate.{scope}"
    counts = _points(reader, f"{prefix}.count")
    timings = _points(reader, f"{prefix}.duration")
    assert len(counts) == len(timings) == len(expected)
    for labels in expected:
        [counter] = [point for point in counts if point.attributes == labels]
        [duration] = [point for point in timings if point.attributes == labels]
        assert counter.value == duration.count == 1
        assert duration.sum >= 0


@pytest.mark.asyncio
async def test_estate_metrics_distinguish_rejection_and_storage_failure(
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
) -> None:
    """A rejected upload fails the mutation before the service is invoked."""
    reader, _ = signals
    service = mock.create_autospec(EstateManagement, instance=True)
    service.list_estates.side_effect = StorageUnavailableError("private-reason")
    app = create_app(AppDependencies(estate_service=service))
    transport = httpx.ASGITransport(app=typ.cast("typ.Any", app))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        rejected = await client.post(
            "/estates/private-key/catalogue-import",
            json={"catalogue_yaml": "projects: [", "commit_sha": "private-revision"},
        )
        assert rejected.status_code == 422
        service.import_catalogue.assert_not_awaited()
        failed = await client.get("/estates")
        assert failed.status_code == 503
    _assert_estate_series(
        reader,
        "http",
        [
            {
                "operation": "import_catalogue",
                "outcome": "rejected",
                "status_class": "4xx",
            },
            {"operation": "list_estates", "outcome": "failed", "status_class": "5xx"},
        ],
    )
    _assert_estate_series(
        reader, "mutation", [{"operation": "estate.import", "outcome": "failed"}]
    )


def _points(reader: InMemoryMetricReader, name: str) -> list[typ.Any]:
    """Return points for one in-memory metric."""
    data = reader.get_metrics_data()
    assert data is not None
    return [
        point
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == name
        for point in metric.data.data_points
    ]


@pytest.mark.asyncio
async def test_sync_totals_distinguish_preview_from_committed_changes(
    session_factory: async_sessionmaker[AsyncSession],
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
) -> None:
    """Dry-run projections and writes have separate numeric series."""
    reader, _ = signals
    await import_catalogue(build_estate_service(session_factory), estate_key="demo")
    preview = await sync_from_catalogue(
        session_factory, session_factory, "demo", options=SyncOptions(dry_run=True)
    )
    committed = await sync_from_catalogue(session_factory, session_factory, "demo")
    assert preview.repositories_created == committed.repositories_created == 1
    counts = {
        (point.attributes["transition"], point.attributes["dry_run"]): point.value
        for point in _points(reader, "ghillie.registry.repositories")
    }
    assert counts[("created", "true")] == 1
    assert counts[("created", "false")] == 1
    assert counts[("updated", "true")] == 0
    assert counts[("updated", "false")] == 0
    outcomes = {
        (point.attributes["outcome"], point.attributes["dry_run"]): point.value
        for point in _points(reader, "ghillie.registry.sync.count")
    }
    assert outcomes == {("success", "true"): 1, ("success", "false"): 1}


@pytest.mark.asyncio
async def test_failed_silver_sync_discards_totals_after_a_write(
    session_factory: async_sessionmaker[AsyncSession],
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flushed but rolled-back Silver write never contributes totals."""
    reader, _ = signals
    await import_catalogue(build_estate_service(session_factory), estate_key="demo")
    original = sync_module._sync_repositories

    async def fail_after_write(
        session: AsyncSession,
        plan: sync_module._SyncPlan,
        result: SyncResult,
        *,
        options: SyncOptions,
    ) -> typ.NoReturn:
        """Force rollback after the repository totals have changed."""
        await original(session, plan, result, options=options)
        raise ValueError("private")

    monkeypatch.setattr(sync_module, "_sync_repositories", fail_after_write)
    with pytest.raises(ValueError, match="private"):
        await sync_from_catalogue(session_factory, session_factory, "demo")
    assert _points(reader, "ghillie.registry.repositories") == []
    [failed] = _points(reader, "ghillie.registry.sync.count")
    assert failed.value == 1
    assert failed.attributes == {"outcome": "failure", "dry_run": "false"}
    assert len(_points(reader, "ghillie.registry.sync.duration")) == 1


@pytest.mark.asyncio
async def test_unexpected_sync_failure_is_counted(
    session_factory: async_sessionmaker[AsyncSession],
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
) -> None:
    """An unexpected clock error has one bounded outcome and duration."""
    reader, _ = signals
    await import_catalogue(build_estate_service(session_factory), estate_key="demo")

    def fail_clock() -> typ.NoReturn:
        """Raise an unexpected error containing private details."""
        raise ValueError("private")

    with capture_femto_logs("ghillie.registry.observability") as logs:
        with pytest.raises(ValueError, match="private"):
            await sync_from_catalogue(
                session_factory,
                session_factory,
                "demo",
                options=SyncOptions(now=fail_clock),
            )
        logs.wait_for_count(1)
    assert len(logs.records) == 1
    assert "private" not in logs.records[0].message

    [failed] = _points(reader, "ghillie.registry.sync.count")
    assert failed.value == 1
    assert failed.attributes == {"outcome": "failure", "dry_run": "false"}
    assert len(_points(reader, "ghillie.registry.sync.duration")) == 1


@pytest.mark.asyncio
async def test_cancelled_sync_is_counted(
    session_factory: async_sessionmaker[AsyncSession],
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancellation has one bounded outcome and duration."""
    reader, _ = signals

    async def cancel_load(
        _session_factory: async_sessionmaker[AsyncSession], _estate_key: str
    ) -> typ.NoReturn:
        """Interrupt catalogue loading before any Silver writes."""
        raise asyncio.CancelledError

    monkeypatch.setattr(
        sync_module, "_load_catalogue_repositories_or_raise", cancel_load
    )
    with capture_femto_logs("ghillie.registry.observability") as logs:
        with pytest.raises(asyncio.CancelledError):
            await sync_from_catalogue(session_factory, session_factory, "demo")
        logs.wait_for_count(1)
    assert len(logs.records) == 1
    assert "reason=Sync cancelled" in logs.records[0].message
    outcomes = {
        point.attributes["outcome"]: point.value
        for point in _points(reader, "ghillie.registry.sync.count")
    }
    assert outcomes == {"cancelled": 1}
    assert len(_points(reader, "ghillie.registry.sync.duration")) == 1


@pytest.mark.asyncio
async def test_invalid_export_interval_keeps_import_and_d21_log(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A broken optional exporter cannot stop an import or its terminal line."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1")
    monkeypatch.setenv("OTEL_METRIC_EXPORT_INTERVAL", "0")
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    telemetry.instruments.cache_clear()
    try:
        with capture_femto_logs("ghillie.estate.observability") as logs:
            await import_catalogue(build_estate_service(session_factory))
            logs.wait_for_timeout()
        lines = [r.message for r in logs.records if "estate.import" in r.message]
        assert len(lines) == 1
        assert "outcome=succeeded" in lines[0]
    finally:
        telemetry.instruments.cache_clear()


def test_disabled_sdk_does_not_construct_exporters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An endpoint alone does not enable export when the SDK is disabled."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")

    def forbidden_exporter() -> typ.NoReturn:
        """Reject any attempt to start a disabled exporter."""
        raise AssertionError

    monkeypatch.setattr(metric_exporter, "OTLPMetricExporter", forbidden_exporter)
    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", forbidden_exporter)
    telemetry.instruments.cache_clear()
    try:
        telemetry.observe("registry.sync", 0.1, {"outcome": "success"})
        with telemetry.span("registry.silver"):
            pass
    finally:
        telemetry.instruments.cache_clear()


def test_configured_exporters_receive_environment_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both OTLP exporters take the collector address from the environment."""
    endpoint = "http://127.0.0.1:4318"
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", endpoint)
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    monkeypatch.delenv("OTEL_METRIC_EXPORT_INTERVAL", raising=False)
    observed: list[str] = []
    original_metrics = metric_exporter.OTLPMetricExporter
    original_traces = trace_exporter.OTLPSpanExporter

    def metric_factory() -> object:
        """Capture the endpoint resolved by the metrics exporter."""
        exporter = original_metrics()
        observed.append(exporter._endpoint)
        return exporter

    def trace_factory() -> object:
        """Capture the endpoint resolved by the traces exporter."""
        exporter = original_traces()
        observed.append(exporter._endpoint)
        return exporter

    def stop_before_provider(_exporter: object) -> typ.NoReturn:
        """Avoid starting background exporters during inspection."""
        raise ValueError

    monkeypatch.setattr(metric_exporter, "OTLPMetricExporter", metric_factory)
    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", trace_factory)
    monkeypatch.setattr(
        "opentelemetry.sdk.metrics.export.PeriodicExportingMetricReader",
        stop_before_provider,
    )
    telemetry.instruments.cache_clear()
    try:
        telemetry.instruments()
    finally:
        telemetry.instruments.cache_clear()
    assert observed == [f"{endpoint}/v1/metrics", f"{endpoint}/v1/traces"]


def test_failed_sdk_setup_closes_started_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later constructor failure does not leave exporter threads alive."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    reader = mock.Mock()
    processor = mock.Mock()
    monkeypatch.setattr(
        "opentelemetry.sdk.metrics.export.PeriodicExportingMetricReader",
        mock.Mock(return_value=reader),
    )
    monkeypatch.setattr(
        "opentelemetry.sdk.trace.export.BatchSpanProcessor",
        mock.Mock(return_value=processor),
    )
    monkeypatch.setattr(
        "opentelemetry.sdk.metrics.MeterProvider",
        mock.Mock(side_effect=ValueError),
    )
    telemetry.instruments.cache_clear()
    try:
        telemetry.instruments()
    finally:
        telemetry.instruments.cache_clear()
    reader.shutdown.assert_called_once_with()
    processor.shutdown.assert_called_once_with()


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
