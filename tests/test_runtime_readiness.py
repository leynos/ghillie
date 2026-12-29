"""Exercise the packaged readiness loop over real Linux loopback sockets.

No HTTP method is patched. Each attempt owns its listener and client so a
previous reset or incomplete response cannot affect the next connection.
"""

import contextlib
import re
import select
import socket
import struct
import threading
import time
import typing as typ
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.client import HTTPConnection

import pytest

from tests.runtime_readiness import wait_ready

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_LOOPBACK = "127.0.0.1"
_FAILURE = "Ghillie did not serve HTTP 200 on /health"
_FAULTS = (
    "request-reset",
    "request-timeout",
    "read-reset",
    "read-timeout",
    "refused",
    "busy",
)


def _reset(peer: socket.socket) -> None:
    """Close with a TCP reset rather than a graceful end of stream."""
    peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    peer.close()


def _respond(listener: socket.socket, action: str) -> None:
    """Read an actual request before delaying, resetting or responding."""
    peer, _ = listener.accept()
    with peer:
        peer.settimeout(3)
        request = b""
        while b"\r\n\r\n" not in request:
            chunk = peer.recv(4096)
            assert chunk, "Readiness client closed before sending headers"
            request += chunk
        assert request.startswith(b"GET /health HTTP/1.1\r\n"), "Wrong probe request"
        if action == "trickle":
            _trickle(peer)
        elif action == "read-reset":
            _reset(peer)
        elif action == "read-timeout":
            assert not peer.recv(1), "Client sent extra data while awaiting status"
        else:
            status = (
                HTTPStatus.OK if action == "ready" else HTTPStatus.SERVICE_UNAVAILABLE
            )
            line = (
                f"HTTP/1.1 {status.value} {status.phrase}\r\nContent-Length: 0\r\n\r\n"
            )
            peer.sendall(line.encode("ascii"))


class _Server:
    """Apply one fault or repeat it until the readiness deadline."""

    def __init__(self, action: str, *, repeat: bool = False) -> None:
        """Track attempts and errors for one scripted loopback response."""
        self.action = action
        self.repeat = repeat
        self.attempts = 0
        self.errors: list[type[OSError]] = []

    @contextlib.contextmanager
    def connect(self, timeout: float) -> cabc.Generator[HTTPConnection]:
        """Run the production request and observe its actual socket exception."""
        action = self.action if self.repeat or not self.attempts else "ready"
        self.attempts += 1
        assert self.attempts <= 25, "Readiness exceeded the retry bound"
        with socket.socket() as listener, contextlib.ExitStack() as stack:
            listener.bind((_LOOPBACK, 0))
            listener.settimeout(3)
            if action != "refused":
                listener.listen(0)
            client = HTTPConnection(
                _LOOPBACK, listener.getsockname()[1], timeout=timeout
            )
            self._prepare(stack, listener, client, action)
            stack.callback(client.close)
            try:
                yield client
            except OSError as error:
                self.errors.append(type(error))
                raise

    @staticmethod
    def _prepare(
        stack: contextlib.ExitStack,
        listener: socket.socket,
        client: HTTPConnection,
        action: str,
    ) -> None:
        """Force request failures before any server response can be read."""
        if action == "refused":
            return
        if action == "request-reset":
            client.connect()
            peer, _ = listener.accept()
            _reset(peer)
            assert client.sock is not None, "Missing connected client"
            ready, _, _ = select.select([client.sock], [], [], 2)
            assert ready, "Client never received the request-phase reset"
        elif action == "request-timeout":
            # Linux accepts one connection with backlog zero. Leave it queued
            # so the HTTP request's own connect must wait for a free slot.
            stack.enter_context(socket.create_connection(listener.getsockname(), 2))
        else:
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
            stack.callback(pool.submit(_respond, listener, action).result)


@pytest.mark.parametrize("action", _FAULTS)
def test_transient(action: str) -> None:
    """An initial socket fault or HTTP 503 requires a second, healthy response."""
    server = _Server(action)
    wait_ready(server.connect, window=3, timeout=0.25, pause=0.01)
    assert server.attempts == 2, "Readiness failed to require the second HTTP reply"
    if action == "busy":
        assert not server.errors, "HTTP 503 control never reached status handling"
    else:
        expected = _expected_error(action)
        assert server.errors == [expected], "Expected socket fault did not occur"


@pytest.mark.parametrize("action", _FAULTS)
def test_persistent(action: str) -> None:
    """Bound retries for unavailable services and require an explicit diagnostic."""
    server = _Server(action, repeat=True)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match=f"^{re.escape(_FAILURE)}$"):
        wait_ready(server.connect, window=0.45, timeout=0.1, pause=0.03)
    elapsed = time.monotonic() - started
    assert 0.45 <= elapsed < 2, "Probe ignored its monotonic deadline"
    assert 1 < server.attempts <= 16, "Persistent failure escaped the retry bound"
    if action != "busy":
        expected = _expected_error(action)
        assert server.errors == [expected] * server.attempts, "Unexpected socket result"


def _expected_error(action: str) -> type[OSError]:
    """Distinguish a real connection refusal from a reset or timeout."""
    if action == "refused":
        return ConnectionRefusedError
    return TimeoutError if action.endswith("timeout") else ConnectionResetError


def _trickle(peer: socket.socket) -> None:
    """Supply a valid response too slowly for the overall startup window."""
    peer.sendall(b"HTTP/1.1 200 OK\r\n")
    for _ in range(40):
        if select.select([peer], [], [], 0.05)[0]:
            assert not peer.recv(1), "Unexpected second request"
            return
        peer.sendall(b"X-Pulse: 1\r\n")
    peer.sendall(b"Content-Length: 0\r\n\r\n")


def test_late_headers() -> None:
    """Reject late success even while the response makes steady progress."""
    server = _Server("trickle")
    before = set(threading.enumerate())
    started = time.monotonic()
    with pytest.raises(TimeoutError, match=f"^{re.escape(_FAILURE)}$"):
        wait_ready(server.connect, window=0.6, timeout=0.4)
    elapsed = time.monotonic() - started
    assert 0.6 <= elapsed < 1.7, "Header progress defeated the startup deadline"
    assert server.attempts == 1, "Late response caused an extra attempt"
    assert not set(threading.enumerate()) - before, "Probe leaked a thread"
