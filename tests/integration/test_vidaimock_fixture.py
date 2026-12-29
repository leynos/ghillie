"""Check the report simulator fixture without installing VidaiMock.

These controls exercise the integration fixture in conftest.py even when the
optional simulator tests skip. A generic JSON reply must fail the provider
probe. A real sleeping child stands in for the server so that startup failure,
a rejected probe and normal teardown all have to reap the owned process.
"""

from __future__ import annotations

import subprocess
import sys
import typing as typ
from unittest import mock

import httpx
import pytest

from tests.integration import conftest as simulator

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_reject_generic_json() -> None:
    """A parseable assistant message alone cannot prove provider selection."""
    response = httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    with mock.patch.object(httpx, "post", return_value=response):
        assert not simulator._verify_vidaimock_config("http://127.0.0.1")


@pytest.mark.parametrize("stage", ["ready", "startup", "probe"])
def test_owned_child_exit(tmp_path: Path, stage: str) -> None:
    """Reap a real sleeping child even when fixture setup fails."""
    startup = TimeoutError if stage == "startup" else None
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", "import time; time.sleep(30)"]
    )
    try:
        with (
            mock.patch.object(subprocess, "Popen", return_value=child),
            mock.patch.object(simulator, "_wait_for_server", side_effect=startup),
            mock.patch.object(
                simulator, "_verify_vidaimock_config", return_value=stage != "probe"
            ),
        ):
            server = simulator._serve(sys.executable, tmp_path)
            if stage == "ready":
                with server as url:
                    assert url.startswith("http://127.0.0.1:")
                    assert child.poll() is None
            else:
                expected = TimeoutError if startup else RuntimeError
                with pytest.raises(expected), server:
                    pytest.fail("Failed simulator reached the test")
        assert child.poll() is not None, "Fixture leaked its subprocess"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
