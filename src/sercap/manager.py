"""SessionManager: multi-port registry, default session resolution, and lifecycle cleanup."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from pathlib import Path

from sercap.config import SercapConfig
from sercap.log_writer import LogFileWriter, sanitize_port_name
from sercap.session import SerialSession, SessionSnapshot
from sercap.transport import (
    PortInfo,
    SerialParams,
    TransportFactory,
    list_serial_ports,
    open_pyserial,
)

logger = logging.getLogger("sercap.manager")

_WIN_COM_RE = re.compile(r"^com\d+$", re.IGNORECASE)


def normalize_port_key(port: str) -> str:
    """Normalize a serial port identifier for duplicate-open detection."""
    cleaned = port.strip()
    if cleaned.startswith("\\\\.\\"):
        cleaned = cleaned[4:]
    if _WIN_COM_RE.match(cleaned):
        return cleaned.lower()
    return cleaned


class SessionManager:
    """Manages active SerialSession instances and enforces configuration boundaries."""

    def __init__(
        self,
        config: SercapConfig,
        *,
        transport_factory: TransportFactory = open_pyserial,
        port_lister: Callable[[], list[PortInfo]] = list_serial_ports,
    ) -> None:
        self.config = config
        self._transport_factory = transport_factory
        self._port_lister = port_lister
        self._lock = threading.RLock()
        self._sessions: dict[str, SerialSession] = {}

    def list_ports(self) -> list[tuple[PortInfo, str | None]]:
        ports = self._port_lister()
        with self._lock:
            by_port_key = {
                normalize_port_key(s.params.port): sid for sid, s in self._sessions.items()
            }
        return [(p, by_port_key.get(normalize_port_key(p.device))) for p in ports]

    def open_session(
        self,
        params: SerialParams,
        *,
        name: str | None = None,
        auto_reconnect: bool = False,
        log_path: Path | None = None,
    ) -> SessionSnapshot:
        port_key = normalize_port_key(params.port)
        with self._lock:
            for sid, existing in self._sessions.items():
                if normalize_port_key(existing.params.port) == port_key:
                    raise ValueError(
                        f"Port '{params.port}' is already open as session '{sid}'. "
                        f"Call sercap_close(session_id='{sid}') first if you want to reopen it."
                    )

            session_id = self._allocate_session_id(params.port, name)
            log_writer = LogFileWriter(self.config.log_dir, params.port, log_path=log_path)
            session = SerialSession(
                session_id=session_id,
                params=params,
                transport_factory=self._transport_factory,
                log_writer=log_writer,
                max_buffer_lines=self.config.max_buffer_lines,
                partial_flush_ms=self.config.partial_flush_ms,
                auto_reconnect=auto_reconnect,
                allow_write=self.config.allow_write,
            )
            try:
                session.start()
            except Exception:
                log_writer.close()
                raise

            self._sessions[session_id] = session
            return session.snapshot()

    def _allocate_session_id(self, port: str, name: str | None) -> str:
        base = name.strip() if name and name.strip() else sanitize_port_name(port)
        if base not in self._sessions:
            return base
        if name and name.strip():
            raise ValueError(
                f"Session name '{base}' is already in use. "
                "Choose a different name or close it first."
            )
        suffix = 2
        while f"{base}_{suffix}" in self._sessions:
            suffix += 1
        return f"{base}_{suffix}"

    def get_session(self, session_id: str | None = None) -> SerialSession:
        with self._lock:
            if session_id is not None:
                session = self._sessions.get(session_id)
                if session is None:
                    available = ", ".join(sorted(self._sessions)) or "(none)"
                    raise KeyError(
                        f"Session '{session_id}' not found. Active sessions: {available}. "
                        "Use sercap_status or sercap_open."
                    )
                return session

            if len(self._sessions) == 1:
                return next(iter(self._sessions.values()))
            if not self._sessions:
                raise KeyError(
                    "No open serial sessions. Call sercap_list_ports and sercap_open first."
                )
            available = ", ".join(sorted(self._sessions))
            raise ValueError(
                f"Multiple sessions are open ({available}). Specify session_id explicitly."
            )

    def close_session(self, session_id: str | None = None) -> SessionSnapshot:
        with self._lock:
            session = self.get_session(session_id)
            del self._sessions[session.session_id]
        return session.close()

    def status(self, session_id: str | None = None) -> list[SessionSnapshot]:
        with self._lock:
            if session_id is not None:
                return [self.get_session(session_id).snapshot()]
            return [s.snapshot() for s in self._sessions.values()]

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            try:
                session.close()
            except Exception:
                logger.warning(
                    "Failed to close session %s cleanly", session.session_id, exc_info=True
                )
