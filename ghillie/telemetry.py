"""Bounded estate and registry signals with opt-in OTLP/HTTP export.

Keep providers private so importing Ghillie never replaces an embedding
application's global providers. SDK providers flush at process exit.
"""

from __future__ import annotations

import contextlib
import functools
import os
import typing as typ

from opentelemetry import metrics, trace

from ghillie.logging import get_logger, log_warning

logger = get_logger(__name__)

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class Instruments:
    """Bind one set of instruments to a process-local meter and tracer."""

    def __init__(self, meter: metrics.Meter, tracer: trace.Tracer) -> None:
        """Create instruments once, with durations measured in seconds."""
        self.tracer = tracer
        self.repositories = meter.create_counter("ghillie.registry.repositories")
        self.operations = {
            scope: (
                meter.create_counter(f"ghillie.{scope}.count"),
                meter.create_histogram(f"ghillie.{scope}.duration", unit="s"),
            )
            for scope in ("estate.http", "estate.mutation", "registry.sync")
        }


class _Shutdownable(typ.Protocol):
    """The SDK providers and workers share this cleanup method."""

    def shutdown(self) -> None:
        """Release background export work."""


def _noop_instruments() -> Instruments:
    """Keep application work observable through logs when export is unavailable."""
    return Instruments(
        metrics.NoOpMeterProvider().get_meter("ghillie"),
        trace.NoOpTracerProvider().get_tracer("ghillie"),
    )


def _shutdown_started(*resources: _Shutdownable | None) -> None:
    """Clean up a partially constructed SDK without hiding its failure."""
    for resource in resources:
        if resource is not None:
            with contextlib.suppress(Exception):
                resource.shutdown()


@functools.cache
def instruments() -> Instruments:
    """Start background exporters only when a collector is configured."""
    if (
        not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
        or os.getenv("OTEL_SDK_DISABLED", "").lower() == "true"
    ):
        return _noop_instruments()

    metric_reader = None
    span_processor = None
    meters = None
    traces = None
    try:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter,
        )
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        resource = Resource.create(
            {"service.name": os.getenv("OTEL_SERVICE_NAME", "ghillie")}
        )
        metric_exporter = OTLPMetricExporter()
        span_exporter = OTLPSpanExporter()
        metric_reader = PeriodicExportingMetricReader(metric_exporter)
        span_processor = BatchSpanProcessor(span_exporter)
        meters = MeterProvider(resource=resource, metric_readers=[metric_reader])
        traces = TracerProvider(resource=resource)
        traces.add_span_processor(span_processor)
        return Instruments(meters.get_meter("ghillie"), traces.get_tracer("ghillie"))
    except Exception as error:  # noqa: BLE001
        # Export is optional. SDK and exporter constructors can reject an
        # environment value. Close any workers started before a later failure.
        # Neither problem may stop persistence or the D21 terminal log.
        _shutdown_started(traces, meters, span_processor, metric_reader)
        log_warning(
            logger,
            "OTLP setup failed (%s). Telemetry export disabled.",
            type(error).__name__,
        )
        return _noop_instruments()


def observe(scope: str, duration: float, labels: dict[str, str]) -> None:
    """Record the count and latency together with identical dimensions."""
    count, latency = instruments().operations[scope]
    count.add(1, labels)
    latency.record(duration, labels)


@contextlib.contextmanager
def span(name: str) -> cabc.Iterator[None]:
    """Mark errors without allowing exception text or SQL into traces."""
    with instruments().tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as current:
        try:
            yield
        except BaseException:
            current.set_status(trace.StatusCode.ERROR)
            raise


def transitions(totals: dict[str, int], mode: str) -> None:
    """Emit repository totals after the registry transaction succeeds."""
    counter = instruments().repositories
    for transition, total in totals.items():
        counter.add(total, {"transition": transition, "dry_run": mode})


class OtlpSink:
    """Adapt terminal measurements, transitions and spans to the OTLP SDK."""

    __slots__ = ()

    observe = staticmethod(observe)
    transitions = staticmethod(transitions)
    span = staticmethod(span)
