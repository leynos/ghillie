"""Delay PGlite startup for the dedicated CI timeout probe.

Only the CI step for test_conftest_external_postgres.py -k slow_worker_start
loads this plugin with pytest -p tests.slow_worker. It injects a wrapper around
tests.conftest.start_configured_worker that waits 1.5 seconds. Pytest removes the
wrapper on configuration cleanup. The regular suite does not load this plugin.
"""

from __future__ import annotations

import time
import typing as typ

from tests import conftest, worker_database

if typ.TYPE_CHECKING:
    import contextlib

    import pytest


def pytest_configure(config: pytest.Config) -> None:
    """Delay startup beyond the probe's timeout without delaying test setup."""

    def delayed_start(stack: contextlib.ExitStack) -> worker_database.Worker:
        """Model a slow dependency install before probing the real server."""
        time.sleep(1.5)
        return conftest.start_configured_worker(stack)

    config.stash[conftest.WORKER_START] = delayed_start

    def restore_start() -> None:
        """Release the override before another pytest invocation."""
        del config.stash[conftest.WORKER_START]

    config.add_cleanup(restore_start)
