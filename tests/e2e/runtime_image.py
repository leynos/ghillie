"""Run Ghillie's operator-only, rootless image check from the developer guide.

Build the real Dockerfile with a private managed wheel cache. The default
entrypoint must start the packaged runtime. Keep this explicit-path test
separate from ordinary collection, which has no private image cache.
"""

import datetime as dt
import json
import os
import shutil
import uuid
from http import HTTPStatus
from pathlib import Path

import msgspec
import pytest
from plumbum import local

from tests.helpers.event_builders import commit_envelope

_ROOT = Path(__file__).resolve().parents[2]
_PROBE = """
import asyncio, shutil, sys
from pathlib import Path
from sqlalchemy.ext.asyncio import create_async_engine
import ghillie, femtologging
assert sys.prefix == '/app/.venv', 'Expected the packaged virtual environment'
assert shutil.which('ghillie') == '/app/.venv/bin/ghillie', 'Wrong ghillie executable'
entrypoint = shutil.which('ghillie-entrypoint')
assert entrypoint == '/usr/local/bin/ghillie-entrypoint', 'Wrong entrypoint path'
try:
    engine = create_async_engine('postgresql+asyncpg://localhost/ghillie')
except ModuleNotFoundError as error:
    if error.name == 'asyncpg':
        raise SystemExit(42) from error
    raise
try:
    assert engine.dialect.name == 'postgresql'
    assert engine.dialect.driver == 'asyncpg' and engine.dialect.is_async
    driver = engine.dialect.dbapi.asyncpg
    assert Path(driver.__file__).resolve().is_relative_to(sys.prefix)
finally:
    asyncio.run(engine.dispose())
for name in ('git', 'cargo', 'rustc', 'rustup', 'gcc', 'clang', 'cc', 'uv'):
    assert shutil.which(name) is None, f'forbidden tool: {name}'
"""
_HEALTH = (_ROOT / "tests/runtime_readiness.py").read_text(encoding="utf-8")


_SEED = """
import asyncio, os, sys
import msgspec
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from ghillie.bronze import RawEventEnvelope, RawEventWriter
from ghillie.silver import RawEventTransformer
import ghillie.gold  # Register the report relationship in this fresh interpreter.

async def seed():
    event = msgspec.json.decode(sys.argv[1], type=RawEventEnvelope)
    engine = create_async_engine(os.environ["GHILLIE_DATABASE_URL"])
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        await RawEventWriter(sessions).ingest(event)
        processed = await RawEventTransformer(sessions).process_pending()
        assert len(processed) == 1
    finally:
        await engine.dispose()

asyncio.run(seed())
"""
_REPORT_ENV = (
    "--env",
    "GHILLIE_DATABASE_URL=sqlite+aiosqlite:////tmp/ghillie.db",
    "--env",
    "GHILLIE_DB_BOOTSTRAP=create-all",
    "--env",
    "GHILLIE_STATUS_MODEL_BACKEND=mock",
)
_REPORT = """
from http.client import HTTPConnection
import json
connection = HTTPConnection("127.0.0.1", 8080, timeout=5)
try:
    connection.request("POST", "/reports/repositories/acme/widgets")
    response = connection.getresponse()
    body = response.read(65537)
    assert len(body) <= 65536
    report = json.loads(body) if response.status == 200 else {}
    print(json.dumps([response.status, report]))
finally:
    connection.close()
"""


def _podman(*args: str) -> str:
    """Invoke local Podman without exposing command output on failure."""
    with local.cwd(str(_ROOT)):
        status, stdout, _ = local["podman"]["--remote=false", *args].run(retcode=None)
    if status:
        pytest.fail(f"podman {args[0]} exited {status}")
    return stdout.strip()


def check_report(status: int, report: dict[str, object]) -> None:
    """Require the seeded feature commit to produce the mock model's report."""
    assert status == HTTPStatus.OK, "Expected a report route with content"
    assert report["repository"] == "acme/widgets"
    assert report["status"] == "on_track"
    assert report["model"] == "mock-v1"
    identifier = report["report_id"]
    assert isinstance(identifier, str)
    assert identifier.strip()


def _seed_commit(container: str) -> None:
    """Reuse the on-demand BDD fixture inside the seven-day report window."""
    recent = dt.datetime.now(dt.UTC) - dt.timedelta(days=2)
    event = commit_envelope("acme/widgets", "abc123", recent, "feat: new feature")
    _podman(
        "exec",
        container,
        "python",
        "-I",
        "-c",
        _SEED,
        msgspec.json.encode(event).decode(),
    )


def _check_server(identity: str, *, reports: bool) -> None:
    """Start the default command in an isolated network and check loopback."""
    container = _podman(
        "run",
        "--pull=never",
        "--network=none",
        "--detach",
        "--env",
        "GHILLIE_ALLOW_STUB_BROKER=1",
        *(_REPORT_ENV if reports else ()),
        identity,
    )
    try:
        _podman("exec", container, "python", "-I", "-c", _HEALTH)
        if reports:
            _seed_commit(container)
        status, report = json.loads(
            _podman("exec", container, "python", "-I", "-c", _REPORT)
        )
        if reports:
            check_report(status, report)
        else:
            assert status == HTTPStatus.NOT_FOUND
    finally:
        _podman("stop", "--time", "25", container)
        _podman("rm", container)


@pytest.mark.e2e
@pytest.mark.timeout(300)
def test_packaged_image(tmp_path: Path) -> None:
    """Verify warm offline build, runtime tools and actual loopback readiness.

    Compare the health-only profile with a seeded report server. The
    ephemeral SQLite database cannot establish PostgreSQL connectivity.
    """
    if not shutil.which("podman"):
        pytest.fail("This explicit gate requires rootless Podman")
    rootless = _podman("info", "--format", "{{.Host.Security.Rootless}}")
    assert rootless == "true", "The packaged image check requires rootless Podman"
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
        _check_server(identity, reports=True)
        _check_server(identity, reports=False)
    finally:
        tagged = _podman("image", "inspect", "--format", "{{.Id}}", tag)
        assert tagged == identity, "Refuse to remove a tag reassigned to another image"
        _podman("image", "rm", "--no-prune", tag)
