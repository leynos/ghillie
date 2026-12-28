"""Verify exporter configuration against the guide without network traffic.

Intercept SDK construction to check disabled, configured and failing collectors
and the ownership of partially started resources.
"""

import os
import shlex
import typing as typ
from unittest import mock

from opentelemetry.exporter.otlp.proto.http import metric_exporter, trace_exporter

from ghillie import telemetry
from tests.helpers.femtologging_capture import capture_femto_logs
from tests.helpers.guide_examples import examples

if typ.TYPE_CHECKING:
    import pytest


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
