"""Generate worker lease, recycling, and shutdown orderings with a fake bridge.

Schema reset stays covered by the real PGlite reuse test. Phlump tests the
socket server's overlapping connection behaviour.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import tempfile
import typing as typ
from pathlib import Path
from unittest import mock

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    precondition,
    rule,
    run_state_machine_as_test,
)
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.worker_database import Worker, WorkerBridge, probe_worker, start_worker

pytest.importorskip("py_pglite")


class _WorkerConfig(typ.Protocol):
    """Describe the socket pathname exposed by the bridge."""

    socket_path: str


def _socket_path(url: str) -> str:
    """Follow the session URL to its current listener."""
    directory = str(make_url(url).query["host"])
    return str(Path(directory).resolve() / ".s.PGSQL.5432")


class _Bridge:
    """Track private listener ownership and instrument Ghillie's probe."""

    def __init__(self) -> None:
        """Track listener and connection ownership across steps."""
        self.active: set[str] = set()
        self.engines: list[mock.MagicMock] = []
        self.opened: list[mock.AsyncMock] = []
        self.closed: list[int] = []

    def manager(self, config: object) -> mock.MagicMock:
        """Return a scoped process double that owns only its configured path."""
        path = str(Path(typ.cast("_WorkerConfig", config).socket_path).resolve())

        def start() -> None:
            """Reject a socket already held by another generation."""
            assert path not in self.active, "socket path has a single owner"
            self.active.add(path)

        manager = mock.MagicMock()
        manager.start.side_effect = start
        manager.stop.side_effect = lambda: self.active.discard(path)
        manager.is_running.side_effect = lambda: path in self.active
        return manager

    async def probe(self, url: str) -> None:
        """Run the real reconnect probe against instrumented connections."""
        await probe_worker(url, engine_factory=self.engine)

    def engine(self, url: str) -> AsyncEngine:
        """Create a probe engine for the selected worker."""
        path = _socket_path(url)
        engine = mock.MagicMock(spec=AsyncEngine)

        @contextlib.asynccontextmanager
        async def connection() -> typ.AsyncIterator[mock.AsyncMock]:
            """Check listener availability and track connection cleanup."""
            if path not in self.active:
                raise ConnectionError
            client = mock.AsyncMock()
            self.opened.append(client)
            try:
                yield client
            finally:
                self.closed.append(id(client))

        engine.connect.side_effect = connection
        engine.dispose = mock.AsyncMock()
        self.engines.append(engine)
        return typ.cast("AsyncEngine", engine)


@dataclasses.dataclass
class _Session:
    """Predict replacements from completed checkouts independently of Phlump."""

    stack: contextlib.ExitStack
    worker: Worker
    budget: int
    path: str
    setups: int = 0

    @contextlib.asynccontextmanager
    async def lease(self) -> typ.AsyncIterator[None]:
        """Check the generation selected for this checkout and its busy guard."""
        recycles, offset = divmod(self.setups, self.budget)
        replacing = self.setups > 0 and offset == 0
        database = self.worker.database
        async with database.lease() as endpoint:
            assert endpoint.generation == recycles + 1
            assert database.recycles == recycles
            assert database.crashes == 0
            path = str(endpoint.socket_path.resolve())
            assert (path != self.path) == replacing
            assert _socket_path(self.worker.url) == path
            self.path = path
            self.setups += 1
            with pytest.raises(RuntimeError, match="worker database is busy"):
                database.close()
            yield


class _WorkerSocketMachine(RuleBasedStateMachine):
    """Explore worker creation, connection probes, and independent shutdown."""

    def __init__(self) -> None:
        """Initialize independent active and stopped worker collections."""
        super().__init__()
        self.bridge = _Bridge()
        self.workers: list[_Session] = []
        self.stopped: list[str] = []

    def _check(self) -> None:
        """Check ownership and cleanup after each transition."""
        paths = [session.path for session in self.workers]
        assert all(
            _socket_path(session.worker.url) == session.path for session in self.workers
        ), "a peer transition must not redirect another worker"
        assert set(paths) == self.bridge.active, "only live generations own sockets"
        assert len(paths) == len(set(paths)), "workers must own distinct sockets"
        assert len({id(client) for client in self.bridge.opened}) == len(
            self.bridge.opened
        ), "each probe must open fresh connections"
        opened = {id(client) for client in self.bridge.opened}
        assert opened == set(self.bridge.closed), (
            "every successful probe connection must close"
        )
        assert all(engine.dispose.await_count == 1 for engine in self.bridge.engines), (
            "every probe engine must be disposed, including after a failed connect"
        )

    def _start(self, budget: int) -> None:
        """Start a worker with a fresh lifetime."""
        stack = contextlib.ExitStack()
        engine_count = len(self.bridge.engines)
        client_count = len(self.bridge.opened)
        worker = start_worker(
            stack,
            bridge=WorkerBridge(self.bridge.manager, self.bridge.probe),
            recycle_after=budget,
        )
        assert len(self.bridge.engines) == engine_count + 2, (
            "startup must use the two-connection probe"
        )
        assert len(self.bridge.opened) == client_count + 2, (
            "startup must open two independent connections"
        )
        self.workers.append(_Session(stack, worker, budget, _socket_path(worker.url)))
        self._check()

    def teardown(self) -> None:
        """Release every worker left running by a generated sequence."""
        while self.workers:
            self.workers.pop().stack.close()
        self._check()

    @initialize(budget=st.integers(1, 3))
    def start_initial_worker(self, budget: int) -> None:
        """Ensure every example starts with a worker."""
        self._start(budget)

    @rule(budget=st.integers(1, 3))
    @precondition(lambda self: len(self.workers) < 3)
    def start_another_worker(self, budget: int) -> None:
        """Exercise a second listener while peers are active."""
        self._start(budget)

    async def _recycle(self, session: _Session) -> None:
        """Advance through the next replacement, including its first checkout."""
        previous = session.path
        for _ in range(session.budget + 1):
            async with session.lease():
                self._check()
                if session.path != previous:
                    await self.bridge.probe(session.worker.url)
                    return
        pytest.fail("the next generation must start within one budget plus one setup")

    @rule(index=st.integers(0, 8), setups=st.integers(1, 4))
    @precondition(lambda self: bool(self.workers))
    def recycle(self, index: int, setups: int) -> None:
        """Draw setup batches that can span several generation boundaries."""
        session = self.workers[index % len(self.workers)]

        async def check_out() -> None:
            """Probe the original URL after every checkout."""
            for _ in range(setups):
                async with session.lease():
                    await self.bridge.probe(session.worker.url)
                    self._check()

        asyncio.run(check_out())

    @rule(index=st.integers(0, 8))
    @precondition(lambda self: len(self.workers) > 1)
    def lease(self, index: int) -> None:
        """Keep a lease alive while another worker replaces its listener."""
        held = self.workers[index % len(self.workers)]
        peer = self.workers[(index + 1) % len(self.workers)]

        async def replace_peer() -> None:
            """Verify both URLs while the original lease is still active."""
            async with held.lease():
                await self._recycle(peer)
                await self.bridge.probe(held.worker.url)
                self._check()

        asyncio.run(replace_peer())

    @rule(index=st.integers(min_value=0, max_value=8))
    @precondition(lambda self: bool(self.workers))
    def probe_worker(self, index: int) -> None:
        """Reconnect to an existing worker."""
        url = self.workers[index % len(self.workers)].worker.url
        engine_count = len(self.bridge.engines)
        client_count = len(self.bridge.opened)
        asyncio.run(self.bridge.probe(url))
        assert len(self.bridge.engines) == engine_count + 2, (
            "the probe must create two engines"
        )
        assert len(self.bridge.opened) == client_count + 2, (
            "each engine must open its own connection"
        )
        self._check()

    @rule(index=st.integers(min_value=0, max_value=8))
    @precondition(lambda self: bool(self.workers))
    def shutdown_worker(self, index: int) -> None:
        """Stop one worker and check the surviving peers."""
        session = self.workers.pop(index % len(self.workers))
        session.stack.close()
        self.stopped.append(session.worker.url)
        for peer in self.workers:
            asyncio.run(self.bridge.probe(peer.worker.url))
        self._check()

    @rule(index=st.integers(min_value=0, max_value=8))
    @precondition(lambda self: bool(self.stopped))
    def reject_stopped_worker_probe(self, index: int) -> None:
        """Reject a connection to a closed listener."""
        with pytest.raises(ConnectionError):
            asyncio.run(self.bridge.probe(self.stopped[index % len(self.stopped)]))
        self._check()

    @rule()
    def failed_start_releases_listener(self) -> None:
        """Roll back a partially provisioned worker."""
        stack = contextlib.ExitStack()
        active_before = set(self.bridge.active)

        async def fail_probe(_url: str) -> None:
            """Fail after the listener starts."""
            raise RuntimeError

        with pytest.raises(RuntimeError):
            start_worker(stack, bridge=WorkerBridge(self.bridge.manager, fail_probe))
        stack.close()
        assert self.bridge.active == active_before, (
            "failed startup must release its listener"
        )
        self._check()


def test_worker_socket_lifecycle_state_machine() -> None:
    """Search bounded startup, lease, recycling, and shutdown orderings."""
    run_state_machine_as_test(
        _WorkerSocketMachine,
        settings=settings(
            max_examples=20,
            stateful_step_count=18,
            deadline=None,
            suppress_health_check=[HealthCheck.too_slow],
        ),
    )


def test_worker_reconnects_through_symlinked_tempdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Match listeners even when the platform aliases its temporary directory."""
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(alias))
    bridge = _Bridge()

    with contextlib.ExitStack() as stack:
        worker = start_worker(stack, bridge=WorkerBridge(bridge.manager, bridge.probe))
        asyncio.run(bridge.probe(worker.url))
    assert not bridge.active
