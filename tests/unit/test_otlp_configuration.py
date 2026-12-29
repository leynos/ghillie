"""Verify exporter configuration against the guide and a loopback receiver.

Intercept SDK construction to check disabled, configured and failing collectors
and the ownership of partially started resources.
"""

from __future__ import annotations

import os
import queue
import shlex
import threading
import typing as typ
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from opentelemetry.exporter.otlp.proto.http import metric_exporter, trace_exporter
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.sdk import metrics as metric_sdk
from opentelemetry.sdk import trace as trace_sdk

from ghillie import telemetry
from tests.helpers.femtologging_capture import capture_femto_logs
from tests.helpers.guide_examples import examples

if typ.TYPE_CHECKING:
    import pytest
    from opentelemetry.sdk.metrics.export import MetricReader
    from opentelemetry.sdk.resources import Resource


def test_disabled_sdk_does_not_construct_exporters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An endpoint alone does not enable export when the SDK is disabled."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")

    metric_factory = mock.Mock()
    span_factory = mock.Mock()
    monkeypatch.setattr(metric_exporter, "OTLPMetricExporter", metric_factory)
    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", span_factory)
    telemetry.instruments.cache_clear()
    try:
        telemetry.observe("registry.sync", 0.1, {"outcome": "success"})
        with telemetry.span("registry.silver"):
            pass
        metric_factory.assert_not_called()
        span_factory.assert_not_called()
    finally:
        telemetry.instruments.cache_clear()


def test_configured_exporters_receive_environment_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both OTLP exporters take the collector address from the environment."""
    sample = examples("Export estate and registry telemetry")["otlp-http"]
    for line in sample.splitlines():
        command, assignment = shlex.split(line)
        assert command == "export", "the guide should set environment variables"
        name, value = assignment.split("=", 1)
        monkeypatch.setenv(name, value)
    endpoint = os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"]
    assert endpoint == "http://127.0.0.1:4318", (
        "the example uses a local HTTP collector"
    )
    assert os.environ["OTEL_SERVICE_NAME"] == "ghillie", "the guide names the service"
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
    assert observed == [f"{endpoint}/v1/metrics", f"{endpoint}/v1/traces"], (
        "both exporters should honour the documented collector"
    )


def test_configured_exporters_send_metrics_and_traces_to_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real provider sends both protobuf payloads to the configured host."""
    received: queue.Queue[tuple[str, bytes]] = queue.Queue()

    class Receiver(BaseHTTPRequestHandler):
        """Collect real OTLP HTTP posts without an external service."""

        def do_POST(self) -> None:
            """Acknowledge an OTLP export after reading its full body."""
            size = int(self.headers["Content-Length"])
            received.put((self.path, self.rfile.read(size)))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            """Keep the test output free of HTTP server access logs."""

    meters: list[metric_sdk.MeterProvider] = []
    traces: list[trace_sdk.TracerProvider] = []

    class CapturedMeterProvider(metric_sdk.MeterProvider):
        """Own the real metric reader while exposing flush for this test."""

        def __init__(
            self, metric_readers: typ.Sequence[MetricReader], resource: Resource
        ) -> None:
            """Retain the provider after normal SDK construction."""
            super().__init__(metric_readers=metric_readers, resource=resource)
            meters.append(self)

    class CapturedTracerProvider(trace_sdk.TracerProvider):
        """Own the real span processor while exposing flush for this test."""

        def __init__(self, resource: Resource) -> None:
            """Retain the provider after normal SDK construction."""
            super().__init__(resource=resource)
            traces.append(self)

    monkeypatch.setattr(metric_sdk, "MeterProvider", CapturedMeterProvider)
    monkeypatch.setattr(trace_sdk, "TracerProvider", CapturedTracerProvider)
    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv(
            "OTEL_EXPORTER_OTLP_ENDPOINT", f"http://127.0.0.1:{server.server_port}"
        )
        monkeypatch.setenv("OTEL_SERVICE_NAME", "ghillie")
        monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
        telemetry.instruments.cache_clear()
        try:
            with capture_femto_logs("ghillie.telemetry") as setup_logs:
                telemetry.observe("registry.sync", 0.25, {"outcome": "success"})
                with telemetry.span("registry.silver"):
                    pass
                if not traces:
                    setup_logs.wait_for_count(1)
            assert len(meters) == len(traces) == 1, (
                "one private provider should own each exporter; "
                f"setup logs: {[r.message for r in setup_logs.records]}"
            )
            assert meters[0].force_flush(), "metrics should flush to loopback"
            assert traces[0].force_flush(), "traces should flush to loopback"
            payloads = dict(received.get(timeout=5) for _ in range(2))
        finally:
            telemetry.instruments.cache_clear()
            for worker in (*traces, *meters):
                worker.shutdown()
            server.shutdown()
            thread.join(timeout=5)
    assert set(payloads) == {"/v1/metrics", "/v1/traces"}, (
        "both OTLP routes should receive one export"
    )
    metrics = ExportMetricsServiceRequest.FromString(payloads["/v1/metrics"])
    traces = ExportTraceServiceRequest.FromString(payloads["/v1/traces"])
    assert metrics.resource_metrics, "the collector should receive a metric"
    assert traces.resource_spans, "the collector should receive a trace"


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
        mock.Mock(side_effect=ValueError("private collector address")),
    )
    telemetry.instruments.cache_clear()
    try:
        with capture_femto_logs("ghillie.telemetry") as logs:
            telemetry.instruments()
            telemetry.instruments()
            logs.wait_for_count(1)
        assert [record.message for record in logs.records] == [
            "OTLP setup failed (ValueError). Telemetry export disabled."
        ], "report setup failure once without configuration values"
    finally:
        telemetry.instruments.cache_clear()
    reader.shutdown.assert_called_once_with()
    processor.shutdown.assert_called_once_with()
