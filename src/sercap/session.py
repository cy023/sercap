"""SerialSession: background reader, UTF-8/CRLF/partial-line decoder, reconnect, and wait_for."""

from __future__ import annotations

import codecs
import logging
import re
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from serial import SerialException

from sercap.buffer import (
    EntryKind,
    LogEntry,
    NoMarkError,
    ReadResult,
    RingBuffer,
    SearchMatch,
    SearchResult,
    _truncate_text,
    strip_ansi,
)
from sercap.log_writer import LogFileWriter
from sercap.transport import SerialParams, SerialTransport, TransportFactory

logger = logging.getLogger("sercap.session")

SessionState = Literal["open", "reconnecting", "disconnected", "closed"]
WaitStatus = Literal["matched", "idle", "window_complete", "timeout", "disconnected"]

_LOG_LINE_RE = re.compile(
    r"^\[(?P<ts>[^\]]+)\] \[(?P<tag>RX~|RX|TX|MARK|EVENT)\] (?P<text>.*)$"
)


@dataclass
class WaitResult:
    """Result returned by SerialSession.wait_for()."""

    status: WaitStatus
    entries: list[LogEntry]
    matched_entry: LogEntry | None
    next_seq: int
    omitted_leading_lines: int
    baseline_monotonic_ms: float | None
    elapsed_ms: float
    last_error: str | None = None


@dataclass(frozen=True)
class SessionSnapshot:
    """Immutable status snapshot of a SerialSession."""

    session_id: str
    port: str
    baudrate: int
    state: SessionState
    auto_reconnect: bool
    log_file: Path
    latest_seq: int
    last_mark_seq: int | None
    total_lines: int
    bytes_rx: int
    last_error: str | None


class SerialSession:
    """Owns a single serial port, background capture thread, ring buffer, and live log file."""

    def __init__(
        self,
        session_id: str,
        params: SerialParams,
        transport_factory: TransportFactory,
        log_writer: LogFileWriter,
        *,
        max_buffer_lines: int = 10_000,
        partial_flush_ms: int = 100,
        auto_reconnect: bool = False,
        reconnect_interval_s: float = 0.2,
        allow_write: bool = False,
    ) -> None:
        self.session_id = session_id
        self.params = params
        self._transport_factory = transport_factory
        self._log_writer = log_writer
        self._buffer = RingBuffer(max_lines=max_buffer_lines)
        self._partial_flush_ms = partial_flush_ms
        self._auto_reconnect = auto_reconnect
        self._reconnect_interval_s = reconnect_interval_s
        self._allow_write = allow_write

        self._state_lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._transport: SerialTransport | None = None
        self._state: SessionState = "closed"
        self._last_error: str | None = None
        self._bytes_rx = 0

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def log_file(self) -> Path:
        return self._log_writer.path

    def start(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            transport = self._transport_factory(self.params)
            self._transport = transport
            self._state = "open"
            self._last_error = None
            self._record("event", f"opened {self.params.port} @ {self.params.baudrate} baud")
            self._thread = threading.Thread(
                target=self._reader_loop,
                name=f"sercap-reader-{self.session_id}",
                daemon=True,
            )
            self._thread.start()

    def close(self) -> SessionSnapshot:
        self._stop_event.set()
        with self._state_lock:
            transport = self._transport
        if transport is not None:
            try:
                transport.close()
            except Exception:
                logger.debug("Ignoring transport close error on %s", self.session_id, exc_info=True)

        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

        with self._state_lock:
            if self._state != "closed":
                self._state = "closed"
                self._record("event", f"closed {self.params.port}")
            self._transport = None
            with self._buffer.condition:
                self._buffer.condition.notify_all()
            self._log_writer.close()
            return self.snapshot()

    def snapshot(self) -> SessionSnapshot:
        with self._state_lock:
            return SessionSnapshot(
                session_id=self.session_id,
                port=self.params.port,
                baudrate=self.params.baudrate,
                state=self._state,
                auto_reconnect=self._auto_reconnect,
                log_file=self._log_writer.path,
                latest_seq=self._buffer.latest_seq,
                last_mark_seq=self._buffer.last_mark_seq,
                total_lines=self._buffer.total_appended,
                bytes_rx=self._bytes_rx,
                last_error=self._last_error,
            )

    def mark(self, label: str = "mark") -> LogEntry:
        entry = self._buffer.mark(label)
        self._log_writer.write_entry(entry)
        return entry

    def read(
        self,
        *,
        since_seq: int | None = None,
        since_mark: bool = False,
        tail: int | None = None,
        limit: int = 100,
        max_chars: int = 16_000,
        include_events: bool = True,
    ) -> ReadResult:
        return self._buffer.read(
            since_seq=since_seq,
            since_mark=since_mark,
            tail=tail,
            limit=limit,
            max_chars=max_chars,
            include_events=include_events,
        )

    def write(
        self,
        data: str,
        *,
        append_newline: bool = True,
        newline: Literal["\r\n", "\n", "\r"] = "\n",
    ) -> LogEntry:
        if not self._allow_write:
            raise PermissionError(
                "Write operations are disabled (sercap is running in read-only mode). "
                "Restart sercap with --allow-write or SERCAP_ALLOW_WRITE=1 to enable writing."
            )
        payload = f"{data}{newline}" if append_newline else data
        encoded = payload.encode("utf-8")
        with self._write_lock:
            with self._state_lock:
                transport = self._transport
                state = self._state
            if transport is None or state != "open":
                raise OSError(f"Session '{self.session_id}' is not open (state={state})")
            transport.write(encoded)
        return self._record("tx", data)

    def wait_for(
        self,
        *,
        pattern: str | None = None,
        idle_ms: int | None = None,
        timeout_s: float = 10.0,
        since_seq: int | None = None,
        since_mark: bool = False,
        strip_ansi_codes: bool = True,
        max_return_lines: int = 100,
        max_chars: int = 16_000,
    ) -> WaitResult:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be > 0")
        if idle_ms is not None and idle_ms < 1:
            raise ValueError("idle_ms must be >= 1")
        if max_return_lines < 1:
            raise ValueError("max_return_lines must be >= 1")
        if max_chars < 1:
            raise ValueError("max_chars must be >= 1")

        compiled: re.Pattern[str] | None = None
        if pattern is not None:
            try:
                compiled = re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"Invalid regex pattern {pattern!r}: {exc}") from exc

        start_mono = time.monotonic()
        deadline = start_mono + timeout_s
        start_seq, baseline_mono = self._buffer.resolve_since_seq(
            since_seq=since_seq, since_mark=since_mark
        )

        scan_seq = start_seq
        seen_rx_count = 0
        last_rx_mono_s: float | None = None

        with self._buffer.condition:
            while True:
                new_entries = self._buffer.entries_after(scan_seq)
                for entry in new_entries:
                    scan_seq = entry.seq
                    if entry.kind == "rx":
                        seen_rx_count += 1
                        entry_mono_s = entry.monotonic_ms / 1000.0
                        if last_rx_mono_s is None or entry_mono_s > last_rx_mono_s:
                            last_rx_mono_s = entry_mono_s
                        if compiled is not None:
                            haystack = strip_ansi(entry.text) if strip_ansi_codes else entry.text
                            if compiled.search(haystack) is not None:
                                collected = [
                                    e
                                    for e in self._buffer.entries_after(start_seq)
                                    if e.seq <= entry.seq
                                ]
                                return self._build_wait_result(
                                    status="matched",
                                    collected=collected,
                                    matched_entry=entry,
                                    end_seq=entry.seq,
                                    baseline_mono=baseline_mono,
                                    start_mono=start_mono,
                                    max_return_lines=max_return_lines,
                                    max_chars=max_chars,
                                )

                with self._state_lock:
                    cur_state = self._state
                    cur_error = self._last_error
                if cur_state in ("disconnected", "closed"):
                    collected = [
                        e for e in self._buffer.entries_after(start_seq) if e.seq <= scan_seq
                    ]
                    return self._build_wait_result(
                        status="disconnected",
                        collected=collected,
                        matched_entry=None,
                        end_seq=scan_seq,
                        baseline_mono=baseline_mono,
                        start_mono=start_mono,
                        max_return_lines=max_return_lines,
                        max_chars=max_chars,
                        last_error=cur_error,
                    )

                now = time.monotonic()
                if idle_ms is not None and seen_rx_count > 0 and last_rx_mono_s is not None:
                    idle_deadline = last_rx_mono_s + (idle_ms / 1000.0)
                    if now >= idle_deadline:
                        collected = [
                            e for e in self._buffer.entries_after(start_seq) if e.seq <= scan_seq
                        ]
                        return self._build_wait_result(
                            status="idle",
                            collected=collected,
                            matched_entry=None,
                            end_seq=scan_seq,
                            baseline_mono=baseline_mono,
                            start_mono=start_mono,
                            max_return_lines=max_return_lines,
                            max_chars=max_chars,
                        )
                    wait_timeout = min(deadline - now, max(0.001, idle_deadline - now))
                else:
                    wait_timeout = deadline - now

                if now >= deadline or wait_timeout <= 0:
                    collected = [
                        e for e in self._buffer.entries_after(start_seq) if e.seq <= scan_seq
                    ]
                    final_status: WaitStatus = (
                        "window_complete" if (compiled is None and idle_ms is None) else "timeout"
                    )
                    return self._build_wait_result(
                        status=final_status,
                        collected=collected,
                        matched_entry=None,
                        end_seq=scan_seq,
                        baseline_mono=baseline_mono,
                        start_mono=start_mono,
                        max_return_lines=max_return_lines,
                        max_chars=max_chars,
                    )

                self._buffer.condition.wait(timeout=wait_timeout)

    def _build_wait_result(
        self,
        *,
        status: WaitStatus,
        collected: list[LogEntry],
        matched_entry: LogEntry | None,
        end_seq: int,
        baseline_mono: float | None,
        start_mono: float,
        max_return_lines: int,
        max_chars: int,
        last_error: str | None = None,
    ) -> WaitResult:
        # Keep trailing slice ending at the matched/final line
        tail_candidates = collected[-max_return_lines:] if collected else []
        selected: list[LogEntry] = []
        used_chars = 0
        for entry in reversed(tail_candidates):
            entry_len = len(entry.text)
            if selected and used_chars + entry_len > max_chars:
                break
            if not selected and entry_len > max_chars:
                selected.append(replace(entry, text=_truncate_text(entry.text, max_chars)))
                used_chars = max_chars
                break
            selected.append(entry)
            used_chars += entry_len
        selected.reverse()

        omitted = max(0, len(collected) - len(selected))
        elapsed_ms = (time.monotonic() - start_mono) * 1000.0
        return WaitResult(
            status=status,
            entries=selected,
            matched_entry=matched_entry,
            next_seq=end_seq,
            omitted_leading_lines=omitted,
            baseline_monotonic_ms=baseline_mono,
            elapsed_ms=elapsed_ms,
            last_error=last_error,
        )

    def search(
        self,
        query: str,
        *,
        regex: bool = False,
        ignore_case: bool = True,
        context_lines: int = 2,
        scope: Literal["buffer", "file"] = "buffer",
        since_mark: bool = False,
        limit: int = 50,
        strip_ansi_codes: bool = True,
    ) -> SearchResult:
        if scope == "buffer":
            try:
                return self._buffer.search(
                    query,
                    regex=regex,
                    ignore_case=ignore_case,
                    context_lines=context_lines,
                    since_mark=since_mark,
                    limit=limit,
                    strip_ansi_codes=strip_ansi_codes,
                )
            except re.error as exc:
                raise ValueError(f"Invalid regex pattern {query!r}: {exc}") from exc

        return self._search_file(
            query,
            regex=regex,
            ignore_case=ignore_case,
            context_lines=context_lines,
            since_mark=since_mark,
            limit=limit,
            strip_ansi_codes=strip_ansi_codes,
        )

    def _search_file(
        self,
        query: str,
        *,
        regex: bool,
        ignore_case: bool,
        context_lines: int,
        since_mark: bool,
        limit: int,
        strip_ansi_codes: bool,
    ) -> SearchResult:
        if not query:
            raise ValueError("query must not be empty")
        if since_mark and self._buffer.last_mark_seq is None:
            raise NoMarkError("No mark has been set on this session")

        compiled: re.Pattern[str] | None = None
        if regex:
            try:
                flags = re.IGNORECASE if ignore_case else 0
                compiled = re.compile(query, flags)
            except re.error as exc:
                raise ValueError(f"Invalid regex pattern {query!r}: {exc}") from exc
        needle = query.lower() if ignore_case else query

        entries = self._parse_log_file()
        if since_mark:
            last_mark_idx = -1
            for idx, entry in enumerate(entries):
                if entry.kind == "marker":
                    last_mark_idx = idx
            entries = entries[last_mark_idx + 1 :] if last_mark_idx >= 0 else []

        matches: list[SearchMatch] = []
        total_matches = 0
        for idx, entry in enumerate(entries):
            haystack = strip_ansi(entry.text) if strip_ansi_codes else entry.text
            if compiled is not None:
                matched = compiled.search(haystack) is not None
            else:
                matched = needle in (haystack.lower() if ignore_case else haystack)
            if not matched:
                continue
            total_matches += 1
            if len(matches) < limit:
                before_start = max(0, idx - context_lines)
                after_end = min(len(entries), idx + 1 + context_lines)
                matches.append(
                    SearchMatch(
                        entry=entry,
                        before=entries[before_start:idx],
                        after=entries[idx + 1 : after_end],
                    )
                )

        return SearchResult(
            matches=matches,
            total_matches=total_matches,
            has_more=total_matches > limit,
            truncated=False,
        )

    def _parse_log_file(self) -> list[LogEntry]:
        if not self._log_writer.path.exists():
            return []
        entries: list[LogEntry] = []
        with open(self._log_writer.path, encoding="utf-8", errors="replace") as fh:
            for line_no, raw in enumerate(fh, start=1):
                line = raw.rstrip("\r\n")
                m = _LOG_LINE_RE.match(line)
                if m:
                    ts_str = m.group("ts")
                    tag = m.group("tag")
                    text = m.group("text")
                    try:
                        parsed_ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                    except ValueError:
                        parsed_ts = datetime.now(timezone.utc)
                    partial = tag == "RX~"
                    kind_map: dict[str, EntryKind] = {
                        "RX": "rx",
                        "RX~": "rx",
                        "TX": "tx",
                        "MARK": "marker",
                        "EVENT": "event",
                    }
                    kind = kind_map[tag]
                    if kind == "marker" and text.startswith("--- ") and text.endswith(" ---"):
                        text = text[4:-4]
                    entries.append(
                        LogEntry(
                            seq=line_no,
                            ts=parsed_ts,
                            monotonic_ms=0.0,
                            kind=kind,
                            text=text,
                            partial=partial,
                        )
                    )
                else:
                    entries.append(
                        LogEntry(
                            seq=line_no,
                            ts=datetime.now(timezone.utc),
                            monotonic_ms=0.0,
                            kind="rx",
                            text=line,
                            partial=False,
                        )
                    )
        return entries

    def _record(self, kind: EntryKind, text: str, *, partial: bool = False) -> LogEntry:
        entry = self._buffer.append(kind, text, partial=partial)
        self._log_writer.write_entry(entry)
        return entry

    def _reader_loop(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        line_buf: list[str] = []
        pending_cr = False
        last_rx_mono: float | None = None

        def flush_partial() -> None:
            nonlocal last_rx_mono
            if line_buf:
                text = "".join(line_buf)
                line_buf.clear()
                last_rx_mono = None
                self._record("rx", text, partial=True)

        while not self._stop_event.is_set():
            with self._state_lock:
                transport = self._transport
            if transport is None:
                break

            try:
                chunk = transport.read(4096)
            except (SerialException, OSError) as exc:
                flush_partial()
                try:
                    transport.close()
                except Exception:
                    pass
                if self._stop_event.is_set():
                    break
                if not self._auto_reconnect:
                    with self._state_lock:
                        self._transport = None
                        self._state = "disconnected"
                        self._last_error = str(exc)
                    self._record("event", f"disconnected: {exc}")
                    break

                # Auto-reconnect loop for USB-CDC resets
                with self._state_lock:
                    self._transport = None
                    self._state = "reconnecting"
                    self._last_error = str(exc)
                self._record("event", f"reconnecting: {exc}")

                reconnected = False
                while not self._stop_event.is_set():
                    if self._stop_event.wait(self._reconnect_interval_s):
                        break
                    try:
                        new_transport = self._transport_factory(self.params)
                    except (SerialException, OSError) as rc_exc:
                        with self._state_lock:
                            self._last_error = str(rc_exc)
                        continue
                    with self._state_lock:
                        self._transport = new_transport
                        self._state = "open"
                        self._last_error = None
                    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                    pending_cr = False
                    last_rx_mono = None
                    self._record("event", f"reconnected {self.params.port}")
                    reconnected = True
                    break

                if not reconnected:
                    break
                continue

            if chunk:
                with self._state_lock:
                    self._bytes_rx += len(chunk)
                decoded = decoder.decode(chunk).replace("\x00", "")
                if decoded:
                    last_rx_mono = time.monotonic()
                for ch in decoded:
                    if pending_cr:
                        pending_cr = False
                        if ch == "\n":
                            continue
                    if ch == "\r":
                        text = "".join(line_buf)
                        line_buf.clear()
                        pending_cr = True
                        last_rx_mono = None
                        self._record("rx", text, partial=False)
                    elif ch == "\n":
                        text = "".join(line_buf)
                        line_buf.clear()
                        last_rx_mono = None
                        self._record("rx", text, partial=False)
                    else:
                        line_buf.append(ch)
                # Remainder after the last newline must still be eligible for partial flush
                last_rx_mono = time.monotonic() if line_buf else None
            else:
                if line_buf and last_rx_mono is not None:
                    idle_elapsed_ms = (time.monotonic() - last_rx_mono) * 1000.0
                    if idle_elapsed_ms >= self._partial_flush_ms:
                        flush_partial()

        # Final drain on exit
        tail_decoded = decoder.decode(b"", final=True).replace("\x00", "")
        if tail_decoded:
            line_buf.append(tail_decoded)
        flush_partial()
