"""Route bounded application signals to a task-local observer.

The OTLP adapter is the default. Callers can bind a different sink around
a request or job without changing providers in other tasks. Storage and HTTP
code never handle OpenTelemetry meters, labels derived from IDs, or exporters.
"""

from __future__ import annotations

import contextvars
import typing as typ

from ghillie import telemetry

if typ.TYPE_CHECKING:
    import contextlib


class SignalSink(typ.Protocol):
    """Receive phase boundaries and terminal observations from application code."""

    def observe(self, scope: str, duration: float, labels: dict[str, str]) -> None:
        """Record a count and elapsed seconds under identical bounded labels."""
        ...

    def transitions(self, totals: dict[str, int], mode: str) -> None:
        """Record the completed registry changes for a preview or committed run."""
        ...

    def span(self, name: str) -> contextlib.AbstractContextManager[None]:
        """Open a fixed-name phase without including exception payloads."""
        ...


_DEFAULT = telemetry.OtlpSink()
sink = contextvars.ContextVar[SignalSink]("ghillie_signals", default=_DEFAULT)
