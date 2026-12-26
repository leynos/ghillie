"""Inject a slow real PGlite start only in the dedicated CI probe."""

from __future__ import annotations

import time
import typing as typ

import pytest

from tests import conftest

if typ.TYPE_CHECKING:
    import contextlib


def pytest_configure(config: pytest.Config) -> None:
    """Delay startup beyond the probe's timeout without delaying test setup."""
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    original = conftest._start_worker

    def delayed_start(stack: contextlib.ExitStack) -> str:
        """Model a slow dependency install before probing the real server."""
        time.sleep(1.5)
        return original(stack)

    patch.setattr(conftest, "_start_worker", delayed_start)
