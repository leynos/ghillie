"""Check the exported estate signals without contacting an OTLP collector."""

import asyncio
import types
import typing as typ
from http import HTTPStatus
from unittest import mock

import httpx
import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ghillie import telemetry
from ghillie.api.app import AppDependencies, create_app
from ghillie.api.estate.observability import EstateOutcomeMiddleware
from ghillie.api.factory import build_estate_service
from ghillie.estate.errors import StorageUnavailableError
from ghillie.estate.observability import MutationOutcome, MutationRecorder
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
        assert response.status_code == HTTPStatus.OK, response.text
        response = await client.post("/estates/private-key/registry-sync")
        assert response.status_code == HTTPStatus.OK, response.text
        for path in ("/estates", "/estates/private-key/repositories"):
            response = await client.get(path)
            assert response.status_code == HTTPStatus.OK, response.text
        response = await client.patch(
            "/repositories/org/alpha/ingestion", json={"ingestion_enabled": False}
        )
        assert response.status_code == HTTPStatus.OK, response.text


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
    }, "parsing, storage and registry phases should all be traced"


def _assert_bounded_metrics(reader: InMemoryMetricReader) -> None:
    """Check labels and counts for the five requests and three mutations."""
    data = reader.get_metrics_data()
    assert data is not None, "the meter should publish the recorded signals"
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
    }, "the exporter must expose exactly the expected bounded series"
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
            assert "private-" not in str(point.attributes), (
                "metric labels must exclude private identifiers"
            )
    assert {
        (point.attributes or {})["transition"]
        for point in points["ghillie.registry.repositories"]
    } == {"created", "updated", "deactivated", "conflicted", "left_disabled"}, (
        "every repository transition should have its own counter"
    )


def _assert_estate_series(
    reader: InMemoryMetricReader, scope: str, expected: list[dict[str, str]]
) -> None:
    """Match each count and duration to exactly one expected request."""
    prefix = f"ghillie.estate.{scope}"
    counts = _points(reader, f"{prefix}.count")
    timings = _points(reader, f"{prefix}.duration")
    assert len(counts) == len(timings) == len(expected), (
        "each operation should have one count and one duration"
    )
    for labels in expected:
        [counter] = [point for point in counts if point.attributes == labels]
        [duration] = [point for point in timings if point.attributes == labels]
        assert counter.value == duration.count == 1, (
            "the operation should contribute exactly one observation"
        )
        assert duration.sum > 0, "measured work should have positive elapsed time"


@pytest.mark.asyncio
async def test_http_duration_reaches_sdk_histogram(
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
) -> None:
    """The production HTTP middleware exports its measured interval."""
    reader, _ = signals
    middleware = EstateOutcomeMiddleware(clock=iter((10.0, 10.375)).__next__)
    request = typ.cast(
        "typ.Any",
        types.SimpleNamespace(
            uri_template="/estates", path="/estates", context=types.SimpleNamespace()
        ),
    )
    response = typ.cast("typ.Any", types.SimpleNamespace(status_code=200))

    await middleware.process_request(request, response)
    await middleware.process_response(request, response, None, req_succeeded=True)

    [point] = _points(reader, "ghillie.estate.http.duration")
    assert point.attributes == {
        "operation": "list_estates",
        "outcome": "succeeded",
        "status_class": "2xx",
    }
    assert point.count == 1
    assert point.sum == pytest.approx(0.375)


def test_mutation_duration_reaches_sdk_histogram(
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
) -> None:
    """The production mutation recorder exports its measured interval."""
    reader, _ = signals
    recorder = MutationRecorder(clock=iter((20.0, 20.5)).__next__)
    record = recorder.begin_mutation(
        operation="estate.import",
        estate_key="private-key",
        commit_sha="private-revision",
        dry_run=False,
    )

    recorder.record_mutation(record, outcome=MutationOutcome.SUCCEEDED, details="ok")

    [point] = _points(reader, "ghillie.estate.mutation.duration")
    assert point.attributes == {"operation": "estate.import", "outcome": "succeeded"}
    assert point.count == 1
    assert point.sum == pytest.approx(0.5)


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
        assert rejected.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, (
            "invalid catalogue input should be rejected"
        )
        service.import_catalogue.assert_not_awaited()
        failed = await client.get("/estates")
        assert failed.status_code == HTTPStatus.SERVICE_UNAVAILABLE, (
            "storage failures should return service unavailable"
        )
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
    assert data is not None, "the requested metric should have data"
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
    assert preview.repositories_created == committed.repositories_created == 1, (
        "both runs should report one created repository"
    )
    counts = {
        (point.attributes["transition"], point.attributes["dry_run"]): point.value
        for point in _points(reader, "ghillie.registry.repositories")
    }
    assert counts[("created", "true")] == 1, "preview creations should count separately"
    assert counts[("created", "false")] == 1, (
        "committed creations should count separately"
    )
    assert counts[("updated", "true")] == 0, "preview updates should remain zero"
    assert counts[("updated", "false")] == 0, "committed updates should remain zero"
    outcomes = {
        (point.attributes["outcome"], point.attributes["dry_run"]): point.value
        for point in _points(reader, "ghillie.registry.sync.count")
    }
    assert outcomes == {("success", "true"): 1, ("success", "false"): 1}, (
        "preview and committed outcomes should both be successful"
    )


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
    assert _points(reader, "ghillie.registry.repositories") == [], (
        "rolled-back writes must not increment any transition"
    )
    [failed] = _points(reader, "ghillie.registry.sync.count")
    assert failed.value == 1, "one failed sync should be counted"
    assert failed.attributes == {"outcome": "failure", "dry_run": "false"}, (
        "failure labels should identify a committed-mode attempt"
    )
    assert len(_points(reader, "ghillie.registry.sync.duration")) == 1, (
        "a failed sync should publish exactly one duration"
    )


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
                options=SyncOptions(
                    now=fail_clock,
                    monotonic=iter((10.0, 10.25)).__next__,
                ),
            )
        logs.wait_for_count(1)
    assert len(logs.records) == 1, "unexpected failure needs one terminal log"
    assert "private" not in logs.records[0].message, (
        "private exception text should stay out of logs"
    )
    assert "Unexpected sync failure (ValueError)" in logs.records[0].message, (
        "unexpected failures should identify their class without private details"
    )

    [failed] = _points(reader, "ghillie.registry.sync.count")
    assert failed.value == 1, "unexpected failure should count once"
    assert failed.attributes == {"outcome": "failure", "dry_run": "false"}, (
        "unexpected failure should retain the sync mode"
    )
    [duration] = _points(reader, "ghillie.registry.sync.duration")
    assert duration.sum == pytest.approx(0.25), "failure latency should be measured"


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
            await sync_from_catalogue(
                session_factory,
                session_factory,
                "demo",
                options=SyncOptions(monotonic=iter((10.0, 10.5)).__next__),
            )
        logs.wait_for_count(1)
    assert len(logs.records) == 1, "cancellation should produce one terminal log"
    assert "reason=Sync cancelled" in logs.records[0].message, (
        "the log should identify cancellation"
    )
    outcomes = {
        point.attributes["outcome"]: point.value
        for point in _points(reader, "ghillie.registry.sync.count")
    }
    assert outcomes == {"cancelled": 1}, "one cancellation should be counted"
    [duration] = _points(reader, "ghillie.registry.sync.duration")
    assert duration.sum == pytest.approx(0.5), "cancelled latency should be measured"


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
        with capture_femto_logs("ghillie.telemetry") as setup_logs:
            with capture_femto_logs("ghillie.estate.observability") as logs:
                await import_catalogue(build_estate_service(session_factory))
                logs.wait_for_timeout()
            setup_logs.wait_for_count(1)
        assert [record.message for record in setup_logs.records] == [
            "OTLP setup failed (ValueError). Telemetry export disabled."
        ], "invalid interval must fail setup and warn once"
        lines = [r.message for r in logs.records if "estate.import" in r.message]
        assert len(lines) == 1, "a disabled exporter must preserve one terminal line"
        assert "outcome=succeeded" in lines[0], (
            "the successful import must still be logged"
        )
    finally:
        telemetry.instruments.cache_clear()


def test_failure_span_redacts_exception(
    signals: tuple[InMemoryMetricReader, InMemorySpanExporter],
) -> None:
    """Mark a failed operation without exporting SQL or exception details."""
    _, exporter = signals
    with pytest.raises(ValueError, match="private"), telemetry.span("registry.silver"):
        raise ValueError("private")
    [span] = exporter.get_finished_spans()
    assert not span.status.is_ok, "failed work should mark the span as an error"
    assert not span.events, "span events must exclude exception details"
    assert span.status.description is None, "span status must not disclose the error"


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
    assert span.name == "registry.catalogue", (
        "catalogue lookup should have its own span"
    )
    assert not span.status.is_ok, "the failed lookup should mark its span"
    data = reader.get_metrics_data()
    assert data is not None, "the failed sync should emit metrics"
    [resource] = data.resource_metrics
    [scope] = resource.scope_metrics
    assert {metric.name for metric in scope.metrics} == {
        "ghillie.registry.sync.count",
        "ghillie.registry.sync.duration",
    }, "a failed sync must emit only count and duration"
    for metric in scope.metrics:
        [point] = metric.data.data_points
        assert point.attributes == {"outcome": "failure", "dry_run": "false"}, (
            "both metrics should identify the failed sync"
        )


@pytest.mark.asyncio
async def test_sync_uses_the_task_local_signal_port(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Store calls and request handlers must honour a scoped signal sink."""
    from ghillie.signals import sink

    original = sink.get()
    recorder = mock.MagicMock()
    with sink.set(recorder), pytest.raises(RegistrySyncError):
        await sync_from_catalogue(
            session_factory, session_factory, estate_key="missing"
        )
    recorder.span.assert_called_once_with("registry.catalogue")
    recorder.observe.assert_called_once_with(
        "registry.sync", mock.ANY, {"outcome": "failure", "dry_run": "false"}
    )
    recorder.transitions.assert_not_called()
    assert sink.get() is original, "a scoped observer must not leak into later work"
