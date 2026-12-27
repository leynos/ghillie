"""Run Ghillie's operator-only, rootless image check from the developer guide.

Build the real Dockerfile with a private managed wheel cache. The default
entrypoint must start the packaged runtime. Keep this explicit-path test
separate from ordinary collection, which has no private image cache.
"""

import os
import shutil
import time
import uuid
from pathlib import Path

import pytest
from plumbum import local

_ROOT = Path(__file__).resolve().parents[2]
_PROBE = """
import shutil, sys
import ghillie, femtologging
assert sys.prefix == '/app/.venv'
assert shutil.which('ghillie') == '/app/.venv/bin/ghillie'
assert shutil.which('ghillie-entrypoint') == '/usr/local/bin/ghillie-entrypoint'
for name in ('git', 'cargo', 'rustc', 'rustup', 'gcc', 'clang', 'cc', 'uv'):
    assert shutil.which(name) is None, f'forbidden tool: {name}'
"""
_HEALTH = """
import http.client
connection = http.client.HTTPConnection('127.0.0.1', 8080, timeout=2)
try:
    connection.request('GET', '/health')
    print(connection.getresponse().status)
except (ConnectionRefusedError, ConnectionResetError):
    raise SystemExit(0)
"""


def _podman(*args: str) -> str:
    """Invoke local Podman without exposing command output on failure."""
    with local.cwd(str(_ROOT)):
        status, stdout, _ = local["podman"]["--remote=false", *args].run(retcode=None)
    if status:
        pytest.fail(f"podman {args[0]} exited {status}")
    return stdout.strip()


def _check_server(identity: str) -> None:
    """Start the default command in an isolated network and check loopback."""
    container = _podman(
        "run",
        "--pull=never",
        "--network=none",
        "--detach",
        "--env",
        "GHILLIE_ALLOW_STUB_BROKER=1",
        identity,
    )
    try:
        until = time.monotonic() + 20
        while time.monotonic() < until:
            if _podman("exec", container, "python", "-I", "-c", _HEALTH) == "200":
                return
            time.sleep(0.5)
        pytest.fail("Ghillie did not serve HTTP 200 on /health")
    finally:
        _podman("stop", "--time", "25", container)
        _podman("rm", container)


@pytest.mark.e2e
@pytest.mark.timeout(300)
def test_packaged_image(tmp_path: Path) -> None:
    """Run the image from the reviewed checkout without a registry fallback."""
    if not shutil.which("podman"):
        pytest.fail("This explicit gate requires rootless Podman")
    assert _podman("info", "--format", "{{.Host.Security.Rootless}}") == "true"
    cache = Path(os.environ["GHILLIE_IMAGE_UV_CACHE"]).resolve(strict=True)
    assert (cache / "CACHEDIR.TAG").is_file(), "Expected an isolated uv cache"
    assert cache != (Path.home() / ".cache/uv").resolve(), "Refuse the shared cache"
    config = tmp_path / "offline.toml"
    config.write_text("offline = true\n", encoding="utf-8")
    tag = f"localhost/ghillie:probe-{uuid.uuid4().hex}"
    iid = tmp_path / "iid"
    _podman(
        "build",
        "--pull=never",
        "--network=none",
        "--platform",
        "linux/amd64",
        "--volume",
        f"{cache}:/root/.cache/uv:Z",
        "--volume",
        f"{config}:/etc/uv/uv.toml:ro,Z",
        "--tag",
        tag,
        "--iidfile",
        str(iid),
        ".",
    )
    identity = iid.read_text(encoding="utf-8").strip().removeprefix("sha256:")
    try:
        _podman(
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            identity,
            "python",
            "-I",
            "-c",
            _PROBE,
        )
        _check_server(identity)
    finally:
        assert _podman("image", "inspect", "--format", "{{.Id}}", tag) == identity
        _podman("image", "rm", "--no-prune", tag)


@pytest.mark.e2e
@pytest.mark.parametrize("phase", ["request", "getresponse"])
def test_startup_reset(phase: str) -> None:
    """A reset must ask the caller to retry without emitting a healthy status."""
    reset = f"""
import sys
from unittest.mock import patch
def fail(*args):
    print("reset", file=sys.stderr)
    raise ConnectionResetError
patch('http.client.HTTPConnection.request').start()
patch('http.client.HTTPConnection.{phase}', side_effect=fail).start()
"""
    status, stdout, stderr = local["python"]["-I", "-c", reset + _HEALTH].run(
        retcode=None
    )
    assert stderr == "reset\n"
    assert status == 0
    assert stdout == ""
