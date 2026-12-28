"""Generate worker startup, probe, and shutdown orderings with a fake bridge.

Schema reset stays covered by the real PGlite reuse test. Phlump tests the
socket server's overlapping connection behaviour.
"""

from __future__ import annotations

import asyncio
import contextlib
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

from tests.worker_database import probe_worker, start_worker

pytest.importorskip("py_pglite")


class _WorkerConfig(typ.Protocol):
    """Describe the socket pathname exposed by the bridge."""

    socket_path: str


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
        path = typ.cast("_WorkerConfig", config).socket_path

        def start() -> None:
            """Reject a socket already held by another generation."""
            assert path not in self.active, "socket path has a single owner"
            self.active.add(path)

        manager = mock.MagicMock()
        manager.start.side_effect = start
        manager.stop.side_effect = lambda: self.active.discard(path)
        manager.is_running.side_effect = lambda: path in self.active
        return manager

    def engine(self, url: str) -> AsyncEngine:
        """Create a probe engine for the selected worker."""
        directory = str(make_url(url).query["host"])
        path = str(Path(directory).resolve() / ".s.PGSQL.5432")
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


class _WorkerSocketMachine(RuleBasedStateMachine):
    """Explore worker creation, connection probes, and independent shutdown."""

    def __init__(self) -> None:
        """Initialize independent active and stopped worker collections."""
        super().__init__()
        self.bridge = _Bridge()
        self.workers: list[tuple[contextlib.ExitStack, str, str]] = []

    async def _probe(self, url: str) -> None:
        """Run the real reconnect probe against instrumented connections."""
        await probe_worker(url, engine_factory=self.bridge.engine)

    def _check(self) -> None:
        """Check ownership and cleanup after each transition."""
        paths = [path for _, _, path in self.workers]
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

    def _start(self) -> None:
        """Start a worker with a fresh lifetime."""
        stack = contextlib.ExitStack()
        engine_count = len(self.bridge.engines)
        client_count = len(self.bridge.opened)
        url = start_worker(
            stack, manager_factory=self.bridge.manager, probe=self._probe
        ).url
        assert len(self.bridge.engines) == engine_count + 2, (
            "startup must use the two-connection probe"
        )
        assert len(self.bridge.opened) == client_count + 2, (
            "startup must open two independent connections"
        )
        directory = str(make_url(url).query["host"])
        path = str(Path(directory).resolve() / ".s.PGSQL.5432")
        self.workers.append((stack, url, path))
        self._check()

    def teardown(self) -> None:
        """Release every worker left running by a generated sequence."""
        for stack, _, _ in self.workers:
            stack.close()
        assert not self.bridge.active, "teardown must release every listener"
        self._check()

    @initialize()
    def start_initial_worker(self) -> None:
        """Ensure every example starts with a worker."""
        self._start()

    @rule()
    @precondition(lambda self: len(self.workers) < 3)
    def start_another_worker(self) -> None:
        """Exercise a second listener while peers are active."""
        self._start()

    @rule(index=st.integers(min_value=0, max_value=8))
    @precondition(lambda self: bool(self.bridge.active))
    def probe_worker(self, index: int) -> None:
        """Reconnect to an existing worker."""
        active = [worker for worker in self.workers if worker[2] in self.bridge.active]
        _, url, _ = active[index % len(active)]
        engine_count = len(self.bridge.engines)
        client_count = len(self.bridge.opened)
        asyncio.run(self._probe(url))
        assert len(self.bridge.engines) == engine_count + 2, (
            "the probe must create two engines"
        )
        assert len(self.bridge.opened) == client_count + 2, (
            "each engine must open its own connection"
        )
        self._check()

    @rule(index=st.integers(min_value=0, max_value=8))
    @precondition(lambda self: bool(self.bridge.active))
    def shutdown_worker(self, index: int) -> None:
        """Stop one worker and check the surviving peers."""
        active = [worker for worker in self.workers if worker[2] in self.bridge.active]
        stack, _, _ = active[index % len(active)]
        stack.close()
        for _, url, path in self.workers:
            if path in self.bridge.active:
                asyncio.run(self._probe(url))
        self._check()

    @rule(index=st.integers(min_value=0, max_value=8))
    @precondition(
        lambda self: any(path not in self.bridge.active for _, _, path in self.workers)
    )
    def reject_stopped_worker_probe(self, index: int) -> None:
        """Reject a connection to a closed listener."""
        stopped = [
            worker for worker in self.workers if worker[2] not in self.bridge.active
        ]
        with pytest.raises(ConnectionError):
            asyncio.run(self._probe(stopped[index % len(stopped)][1]))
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
            start_worker(stack, manager_factory=self.bridge.manager, probe=fail_probe)
        stack.close()
        assert self.bridge.active == active_before, (
            "failed startup must release its listener"
        )
        self._check()


def test_worker_socket_lifecycle_state_machine() -> None:
    """Search bounded startup, probe, failure, and shutdown orderings."""
    run_state_machine_as_test(
        _WorkerSocketMachine,
        settings=settings(
            max_examples=20,
            stateful_step_count=18,
            deadline=None,
            suppress_health_check=[HealthCheck.too_slow],
        ),
    )
