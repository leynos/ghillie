"""VidaiMock fixture for LLM integration testing.

The session-scoped vidaimock_server fixture serves test_openai_vidaimock.py
and the LLM steps in test_llm_integration_steps.py. A missing executable
skips optional tests but fails runs with VIDAIMOCK_REQUIRED=1. The fixture
writes an isolated provider configuration and requires HTTP 200 with the
complete configured JSON body before yielding the loopback URL.

On setup failure or session teardown it terminates and reaps the child,
using SIGKILL if SIGTERM times out. The controls in test_vidaimock_fixture.py
exercise provider selection, required mode and process cleanup.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import typing as typ
from contextlib import closing, contextmanager
from http import HTTPStatus

import httpx
import pytest

if typ.TYPE_CHECKING:
    from pathlib import Path

    from ghillie.status.config import OpenAIStatusModelConfig

# VidaiMock configuration following ADR-002 structure.
# The response body content is a JSON string that will be returned as the
# assistant message content.
_STATUS_RESPONSE_CONTENT = json.dumps(
    {
        "status": "on_track",
        "summary": "Repository octo/reef shows healthy development activity with "
        "feature delivery on track.",
        "highlights": [
            "Feature PRs merged successfully",
            "Documentation updated",
        ],
        "risks": [],
        "next_steps": [
            "Continue current development velocity",
            "Review open PRs",
        ],
    }
)

_RESPONSE = {
    "id": "chatcmpl-mock-ghillie",
    "object": "chat.completion",
    "created": 1700000000,
    "model": "gpt-5.1-thinking",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": _STATUS_RESPONSE_CONTENT},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
}

# JSON is valid YAML and preserves the nested assistant content verbatim.
VIDAIMOCK_CONFIG = json.dumps(
    {
        "name": "ghillie",
        "matcher": "^/v1/chat/completions$",
        "response_body": json.dumps(_RESPONSE),
    }
)


def _bind_ephemeral_port() -> int:
    """Bind to port 0 and return the assigned port.

    This reduces TOCTOU race likelihood by briefly binding to get a free port.

    Returns
    -------
    int
        An available port number.

    """
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_server(url: str, *, timeout: float = 10.0) -> None:
    """Poll a health endpoint until it responds or timeout is exceeded.

    Parameters
    ----------
    url
        Health endpoint URL to poll.
    timeout
        Maximum seconds to wait for the server.

    Raises
    ------
    TimeoutError
        If the server does not become ready within the timeout.

    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, timeout=1.0, trust_env=False)
            if response.status_code == HTTPStatus.OK:
                return
        except httpx.RequestError:
            pass
        time.sleep(0.1)
    msg = f"Server at {url} did not become ready within {timeout}s"
    raise TimeoutError(msg)


def _verify_vidaimock_config(base_url: str) -> bool:
    """Verify VidaiMock is returning configured responses, not defaults.

    Parameters
    ----------
    base_url
        Base URL of the VidaiMock server.

    Returns
    -------
    bool
        True only for a successful reply with the complete configured body.

    """
    try:
        response = httpx.post(
            f"{base_url}/v1/chat/completions",
            json={"model": "test", "messages": []},
            timeout=5.0,
            trust_env=False,
        )
    except httpx.RequestError:
        return False
    try:
        return response.status_code == HTTPStatus.OK and response.json() == _RESPONSE
    except ValueError:
        return False


@contextmanager
def _serve(executable: str, config_dir: Path) -> typ.Iterator[str]:
    """Own the loopback child through readiness, provider checks and teardown."""
    providers = config_dir / "providers"
    providers.mkdir(mode=0o700)
    (providers / "ghillie.yaml").write_text(VIDAIMOCK_CONFIG, encoding="utf-8")
    port = _bind_ephemeral_port()
    command = [
        executable,
        "--isolated",
        "--config-dir",
        str(config_dir),
        "--host",
        "127.0.0.1",
        "--workers",
        "1",
        "--port",
        str(port),
    ]
    # The fixture resolves VidaiMock on PATH and supplies fixed options only.
    proc = subprocess.Popen(  # noqa: S603
        command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        base_url = f"http://127.0.0.1:{port}"
        _wait_for_server(f"{base_url}/health", timeout=10)
        if not _verify_vidaimock_config(base_url) or proc.poll() is not None:
            msg = "VidaiMock did not serve the configured Ghillie response"
            raise RuntimeError(msg)
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.fixture(scope="session")
def vidaimock_server(
    tmp_path_factory: pytest.TempPathFactory,
) -> typ.Iterator[str]:
    """Start VidaiMock server and yield its base URL.

    This fixture starts VidaiMock as a subprocess, waits for it to become
    healthy, and yields its base URL for tests to use. The subprocess is
    terminated when the test session ends.

    Yields
    ------
    str
        Base URL of the VidaiMock server (e.g., "http://127.0.0.1:12345").

    Raises
    ------
    pytest.skip
        If the optional binary is absent. Required runs fail instead.
    RuntimeError
        If the installed server does not return the configured response.
    TimeoutError
        If VidaiMock does not become healthy within 10 seconds.

    """
    executable = shutil.which("vidaimock")
    if executable is None:
        if os.getenv("VIDAIMOCK_REQUIRED") == "1":
            pytest.fail("VidaiMock is required but missing from PATH")
        pytest.skip("VidaiMock binary not found in PATH")
    with _serve(executable, tmp_path_factory.mktemp("vidaimock")) as base_url:
        yield base_url


@pytest.fixture
def openai_config_for_vidaimock(vidaimock_server: str) -> OpenAIStatusModelConfig:
    """Create OpenAI config pointing to VidaiMock server.

    Parameters
    ----------
    vidaimock_server
        Base URL of the running VidaiMock server.

    Returns
    -------
    OpenAIStatusModelConfig
        Configuration suitable for testing with VidaiMock.

    """
    from ghillie.status.config import OpenAIStatusModelConfig

    return OpenAIStatusModelConfig(
        api_key="test-api-key-for-vidaimock",
        endpoint=f"{vidaimock_server}/v1/chat/completions",
        model="gpt-5.1-thinking",
        timeout_s=30.0,
    )
