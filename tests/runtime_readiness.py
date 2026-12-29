"""Wait for the packaged Ghillie health endpoint with a bounded retry window.

This file runs verbatim under the container's isolated Python interpreter.
Keep imports in the standard library and exercise the same loop in pytest.
"""

import contextlib
import time
import typing as typ
from http import HTTPMethod, HTTPStatus
from http.client import HTTPConnection

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _loopback(timeout: float) -> contextlib.closing[HTTPConnection]:
    """Open the container-local health connection."""
    return contextlib.closing(HTTPConnection("127.0.0.1", 8080, timeout=timeout))


def wait_ready(
    connect: cabc.Callable[
        [float], contextlib.AbstractContextManager[HTTPConnection]
    ] = _loopback,
    *,
    window: float = 20,
    timeout: float = 2,
    pause: float = 0.5,
) -> None:
    """Retry transient startup failures until the server answers HTTP 200."""
    deadline = time.monotonic() + window
    while (remaining := deadline - time.monotonic()) > 0:
        with (
            contextlib.suppress(
                ConnectionRefusedError, ConnectionResetError, TimeoutError
            ),
            connect(min(timeout, remaining)) as connection,
        ):
            connection.request(HTTPMethod.GET, "/health")
            with connection.getresponse() as response:
                if response.status == HTTPStatus.OK:
                    return
        time.sleep(max(0, min(pause, deadline - time.monotonic())))
    message = f"Ghillie did not serve HTTP {HTTPStatus.OK.value} on /health"
    raise TimeoutError(message)


if __name__ == "__main__":
    wait_ready()
