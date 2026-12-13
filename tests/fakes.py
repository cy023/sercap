"""Cross-platform in-memory fake serial transports for testing without hardware."""

from __future__ import annotations

import queue
import threading
from collections import deque

from sercap.transport import SerialParams, SerialTransport


class FakeSerialTransport:
    """Queue-backed fake SerialTransport supporting fault injection and write recording."""

    def __init__(self, read_timeout_s: float = 0.01) -> None:
        self._timeout = read_timeout_s
        self._queue: queue.Queue[bytes | Exception | None] = queue.Queue()
        self._open = True
        self._lock = threading.Lock()
        self.written: list[bytes] = []

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._open

    def feed(self, data: bytes) -> None:
        self._queue.put(data)

    def inject_disconnect(self, exc: Exception) -> None:
        self._queue.put(exc)

    def read(self, size: int) -> bytes:
        if not self.is_open:
            return b""
        try:
            item = self._queue.get(timeout=self._timeout)
        except queue.Empty:
            return b""
        if item is None:
            return b""
        if isinstance(item, Exception):
            with self._lock:
                self._open = False
            raise item
        return item[:size]

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise OSError("Transport is closed")
        with self._lock:
            self.written.append(data)
        return len(data)

    def close(self) -> None:
        with self._lock:
            self._open = False
        self._queue.put(None)


class FakeTransportFactory:
    """Configurable TransportFactory for simulating open, disconnect, and reconnect flows."""

    def __init__(self, *, fail_next_opens: int = 0) -> None:
        self._lock = threading.Lock()
        self._fail_remaining = fail_next_opens
        self._open_count = 0
        self._transports: list[FakeSerialTransport] = []
        self._next_feeds: deque[bytes] = deque()

    @property
    def current(self) -> FakeSerialTransport:
        with self._lock:
            if not self._transports:
                raise RuntimeError("No FakeSerialTransport has been opened yet")
            return self._transports[-1]

    @property
    def open_count(self) -> int:
        with self._lock:
            return self._open_count

    def on_next_open_feed(self, data: bytes) -> None:
        with self._lock:
            self._next_feeds.append(data)

    def __call__(self, params: SerialParams) -> SerialTransport:
        with self._lock:
            self._open_count += 1
            # Fail reconnect attempts (after the initial open succeeded) when fail_next_opens > 0
            if self._open_count > 1 and self._fail_remaining > 0:
                self._fail_remaining -= 1
                raise OSError(f"Port {params.port} temporarily unavailable")
            transport = FakeSerialTransport(read_timeout_s=params.read_timeout_s)
            while self._next_feeds:
                transport.feed(self._next_feeds.popleft())
            self._transports.append(transport)
            return transport
