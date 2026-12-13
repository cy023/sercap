"""Cross-platform flushed log file writer with latest.path pointer."""

from __future__ import annotations

import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from sercap.buffer import LogEntry

_UNSAFE_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_port_name(port: str) -> str:
    """Turn an OS serial device path into a safe filename token."""
    cleaned = port.strip()
    if cleaned.startswith("\\\\.\\"):
        cleaned = cleaned[4:]
    cleaned = cleaned.replace("\\", "/")
    base = cleaned.rsplit("/", 1)[-1] or "serial"
    sanitized = _UNSAFE_CHARS_RE.sub("_", base).strip("._")
    return sanitized or "serial"


def format_timestamp_utc(ts: datetime) -> str:
    """Format a UTC datetime with millisecond precision."""
    utc_ts = ts.astimezone(timezone.utc)
    ms = utc_ts.microsecond // 1000
    return f"{utc_ts.strftime('%Y-%m-%dT%H:%M:%S')}.{ms:03d}Z"


def format_log_line(entry: LogEntry) -> str:
    """Format a LogEntry into the canonical on-disk log line format."""
    stamp = format_timestamp_utc(entry.ts)
    if entry.kind == "rx":
        tag = "RX~" if entry.partial else "RX"
        return f"[{stamp}] [{tag}] {entry.text}"
    if entry.kind == "marker":
        return f"[{stamp}] [MARK] --- {entry.text} ---"
    if entry.kind == "tx":
        return f"[{stamp}] [TX] {entry.text}"
    return f"[{stamp}] [EVENT] {entry.text}"


class LogFileWriter:
    """Line-flushed UTF-8 log writer safe for concurrent tail/Get-Content reading."""

    def __init__(self, log_dir: Path, port: str, *, log_path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._log_dir = Path(log_dir).expanduser().resolve()
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self.latest_pointer_path = self._log_dir / "latest.path"

        if log_path is not None:
            target = Path(log_path).expanduser().resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            target = self._allocate_log_path(port)

        self.path = target
        self._fh = open(self.path, mode="a", encoding="utf-8", newline="\n")
        self._closed = False
        self._update_latest_pointers()

    def _allocate_log_path(self, port: str) -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        token = sanitize_port_name(port)
        candidate = self._log_dir / f"{stamp}_{token}.log"
        suffix = 1
        while candidate.exists():
            candidate = self._log_dir / f"{stamp}_{token}_{suffix}.log"
            suffix += 1
        return candidate

    def _update_latest_pointers(self) -> None:
        self.latest_pointer_path.write_text(f"{self.path}\n", encoding="utf-8")
        symlink_path = self._log_dir / "latest.log"
        try:
            if symlink_path.is_symlink() or symlink_path.exists():
                symlink_path.unlink()
            symlink_path.symlink_to(self.path)
        except OSError:
            # Windows without Developer Mode / admin raises WinError 1314; ignore silently.
            pass

    def write_entry(self, entry: LogEntry) -> None:
        line = format_log_line(entry) + "\n"
        with self._lock:
            if self._closed:
                return
            self._fh.write(line)
            self._fh.flush()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._fh.flush()
            finally:
                self._fh.close()
