"""Check the report simulator fixture without installing VidaiMock.

These controls exercise the integration fixture in conftest.py even when the
optional simulator tests skip. A generic JSON reply must fail the provider
probe. A real sleeping child stands in for the server so that startup failure,
a rejected probe and normal teardown all have to reap the owned process.
"""

from __future__ import annotations

import inspect
import select
import signal
import subprocess
import sys
import typing as typ
from http import HTTPStatus
from unittest import mock

import httpx
import pytest

from tests.integration import conftest as simulator

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_reject_generic_json() -> None:
    """A parseable assistant message alone cannot prove provider selection."""
    response = httpx.Response(
        HTTPStatus.OK, json={"choices": [{"message": {"content": "{}"}}]}
    )
    with mock.patch.object(httpx, "post", return_value=response):
        assert not simulator._verify_vidaimock_config("http://127.0.0.1"), (
            "The probe must reject a generic response"
        )


@pytest.mark.parametrize(
    ("status", "change", "expected"),
    [
        (HTTPStatus.OK, {}, True),
        (HTTPStatus.BAD_GATEWAY, {}, False),
        (HTTPStatus.OK, {"model": "another-model"}, False),
    ],
)
def test_configured_reply(
    status: HTTPStatus, change: dict[str, str], *, expected: bool
) -> None:
    """Require both the success status and every field of the provider reply."""
    response = httpx.Response(status, json={**simulator._RESPONSE, **change})
    with mock.patch.object(httpx, "post", return_value=response):
        result = simulator._verify_vidaimock_config("http://127.0.0.1")
    assert result is expected, "Unexpected provider selection"


@pytest.mark.parametrize("stage", ["ready", "startup", "probe", "ignore"])
def test_owned_child_exit(tmp_path: Path, stage: str) -> None:
    """Reap a real sleeping child even when fixture setup fails."""
    startup = TimeoutError if stage == "startup" else None
    child = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-c",
            "import signal, sys, time; "
            "m = signal.SIG_IGN if sys.stdin.read() == 'ignore' else signal.SIG_DFL; "
            "signal.signal(signal.SIGTERM, m); "
            "print('ready', flush=True); time.sleep(30)",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdin is not None, "Missing signal selection channel"
        with child.stdin as commands:
            commands.write(stage)
        # Wait until the child has installed its handler before allowing teardown.
        assert child.stdout is not None, "Missing readiness channel"
        with child.stdout as pipe:
            readable, _, _ = select.select([pipe], [], [], 5)
            assert readable, "Child readiness timed out"
            assert pipe.readline() == "ready\n", "Child exited before readiness"
        with (
            mock.patch.object(subprocess, "Popen", return_value=child),
            mock.patch.object(simulator, "_wait_for_server", side_effect=startup),
            mock.patch.object(
                simulator, "_verify_vidaimock_config", return_value=stage != "probe"
            ),
        ):
            server = simulator._serve(sys.executable, tmp_path)
            if stage in {"ready", "ignore"}:
                with server as url:
                    assert url.startswith("http://127.0.0.1:"), "Expected loopback URL"
                    assert child.poll() is None, "Child exited inside the context"
            else:
                expected = TimeoutError if startup else RuntimeError
                with pytest.raises(expected), server:
                    pytest.fail("Failed simulator reached the test")
        sent = signal.SIGKILL if stage == "ignore" else signal.SIGTERM
        assert child.returncode == -sent, "Fixture did not reap the expected signal"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


@pytest.mark.parametrize("required", [False, True])
def test_missing_binary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    *,
    required: bool,
) -> None:
    """Only optional runs may skip when the simulator executable is absent."""
    if required:
        monkeypatch.setenv("VIDAIMOCK_REQUIRED", "1")
    else:
        monkeypatch.delenv("VIDAIMOCK_REQUIRED", raising=False)
    monkeypatch.setattr(simulator.shutil, "which", lambda _: None)
    fixture = inspect.unwrap(simulator.vidaimock_server)
    expected = pytest.fail.Exception if required else pytest.skip.Exception
    message = "required but missing" if required else "binary not found"
    with mock.patch.object(simulator, "_serve") as serve:
        with pytest.raises((pytest.fail.Exception, pytest.skip.Exception)) as caught:
            next(fixture(tmp_path_factory))
        assert type(caught.value) is expected, "Wrong missing-binary policy"
        assert message in str(caught.value), "Missing simulator diagnostic"
        serve.assert_not_called()


def test_exited_child(tmp_path: Path) -> None:
    """Reject an unrelated provider answering after the owned child has exited."""
    with (
        mock.patch.object(subprocess, "Popen") as launch,
        mock.patch.object(simulator, "_wait_for_server"),
        mock.patch.object(simulator, "_verify_vidaimock_config", return_value=True),
    ):
        launch.return_value.poll.return_value = 1
        with (
            pytest.raises(RuntimeError, match="did not serve"),
            simulator._serve(sys.executable, tmp_path),
        ):
            pytest.fail("An exited child yielded an endpoint")
        launch.return_value.wait.assert_called_once_with(timeout=5)


def test_unresponsive_child(tmp_path: Path) -> None:
    """Force termination and reap the child when graceful shutdown times out."""
    child = mock.Mock()
    child.poll.return_value = None
    child.wait.configure_mock(
        side_effect=[subprocess.TimeoutExpired("vidaimock", 5), 0]
    )
    with (
        mock.patch.object(subprocess, "Popen", return_value=child),
        mock.patch.object(simulator, "_wait_for_server"),
        mock.patch.object(simulator, "_verify_vidaimock_config", return_value=True),
        simulator._serve(sys.executable, tmp_path),
    ):
        child.terminate.assert_not_called()
    assert child.method_calls == [
        mock.call.poll(),
        mock.call.terminate(),
        mock.call.wait(timeout=5),
        mock.call.kill(),
        mock.call.wait(timeout=5),
    ], "Expected graceful shutdown, forced termination and bounded reaping"
