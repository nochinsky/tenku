"""HTTP for everything Tenku sends over the network: model APIs (HTTP and WebSocket), MCP servers, sign-in.

One library, httpx2 (the one the Anthropic SDK uses too), set up in one place:

  client(url, timeout)      an httpx2.Client (WebSockets too); a loopback address (a local gateway, a test double) never goes through
                            a proxy. `timeout` is how long any single connect or read may wait.
  SocketTracker(agent)      collects the sockets of one model call, so Agent.cancel() can cut it at once, even while
                            it waits for the first byte; hook(client, tracker) registers a client's new connections.
  translate(exc)            an httpx2 transport error as the built-in exception the agent's retry logic knows
                            (ConnectionRefusedError, socket.gaierror, TimeoutError, ssl.SSLError, ConnectionError).
"""
from __future__ import annotations

import socket
import ssl
import threading
import urllib.parse
from typing import Any, Callable

import httpx2

LOOPBACK = ("127.0.0.1", "localhost", "::1")
NO_PROXY_LOOPBACK = {"all://127.0.0.1": None, "all://localhost": None, "all://[::1]": None}


def loopback(url: str) -> bool:
    return urllib.parse.urlsplit(str(url)).hostname in LOOPBACK


def client(url: str, timeout: float, tracker: SocketTracker | None = None, websocket: bool = False) -> httpx2.Client:
    """A client for requests to *url*'s host. The system proxy settings apply (trust_env), except for loopback
    addresses: httpx mounts the proxy for every host and ignores the macOS exception list, so 127.0.0.1 would be sent
    to the proxy. With *websocket*, a refused upgrade keeps its body (the service's error message), which httpx2
    would otherwise close unread before raising WebSocketUpgradeError."""
    hooks = {"response": [_read_refusal]} if websocket else None
    c = httpx2.Client(timeout=timeout, mounts=NO_PROXY_LOOPBACK if loopback(url) else None, event_hooks=hooks)
    if tracker is not None:
        hook(c, tracker)
    return c


def _read_refusal(resp: httpx2.Response) -> None:
    if resp.status_code != 101:
        resp.read()


def translate(exc: BaseException) -> BaseException:
    """The built-in exception behind an httpx2 transport error, so callers need not know the library."""
    if isinstance(exc, httpx2.TimeoutException):
        return TimeoutError(str(exc) or "timed out")
    seen: set[int] = set()
    cause: BaseException | None = exc
    while cause is not None and id(cause) not in seen:   # httpx2 → httpcore2 → the OSError of the socket
        seen.add(id(cause))
        if isinstance(cause, (ConnectionRefusedError, socket.gaierror, ssl.SSLError)):
            return cause
        cause = cause.__cause__ or cause.__context__
    text = str(exc)
    if "refused" in text.lower() or "errno 111" in text.lower() or "errno 61" in text.lower():
        return ConnectionRefusedError(text)
    return ConnectionError(text or type(exc).__name__)


# ---- cancelling a call that is waiting on the network ---------------------------------------------------------- #
def abort_socket(sock: Any) -> None:
    """Wake a thread blocked in connect/handshake/recv without waiting for a socket timeout."""
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        try:
            sock.close()
        except OSError:
            pass


class SocketTracker:
    """Tracks live sockets of one in-flight call so cancel() cuts it even before response headers arrive."""

    def __init__(self, agent: Any) -> None:
        self.agent = agent
        self._lock = threading.Lock()
        self._socks: list[Any] = []
        self._aborted = False

    def track(self, sock: Any) -> Any:
        if sock is None:
            return sock
        with self._lock:
            if self._aborted or (hasattr(self.agent, "_cancel") and self.agent._cancel.is_set()):
                abort_socket(sock)
                raise OSError("cancelled")
            self._socks.append(sock)
        return sock

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            live = list(self._socks)
        for sock in live:
            abort_socket(sock)

    def __enter__(self) -> SocketTracker:
        setter = getattr(self.agent, "_set_abort", None)
        if setter is not None:
            setter(self.abort)
        return self

    def __exit__(self, *_: Any) -> None:
        setter = getattr(self.agent, "_set_abort", None)
        if setter is not None:
            setter(None)


class _TrackedNetStream:
    """Wraps an httpcore NetworkStream so raw and TLS-upgraded sockets are registered for cancel()."""

    def __init__(self, inner: Any, track: Callable[[Any], Any]) -> None:
        self._inner = inner
        self._track = track
        sock = getattr(inner, "_sock", None)
        if sock is None and hasattr(inner, "get_extra_info"):
            sock = inner.get_extra_info("socket")
        track(sock)

    def start_tls(self, *args: Any, **kwargs: Any) -> Any:
        return _TrackedNetStream(self._inner.start_tls(*args, **kwargs), self._track)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def hook(c: Any, tracker: SocketTracker) -> None:
    """Register every connection *c* opens (directly or through a proxy) with *tracker*. *c* is an httpx2.Client or
    an SDK client that wraps one (`._client`). httpx2 has no public hook for this: it reaches into the transports'
    connection pools, which is why it is kept here, in one place."""
    http_client = c if isinstance(c, httpx2.Client) else getattr(c, "_client", None)
    if http_client is None:
        return
    transports = [getattr(http_client, "_transport", None)]
    mounts = getattr(http_client, "_mounts", None)
    if isinstance(mounts, dict):
        transports.extend(mounts.values())
    seen: set[int] = set()
    for transport in transports:
        backend = getattr(getattr(transport, "_pool", None), "_network_backend", None)
        if backend is None or id(backend) in seen or not hasattr(backend, "connect_tcp"):
            continue
        seen.add(id(backend))
        orig = backend.connect_tcp

        def connect_tcp(*args: Any, _orig: Any = orig, **kwargs: Any) -> Any:
            return _TrackedNetStream(_orig(*args, **kwargs), tracker.track)

        backend.connect_tcp = connect_tcp
