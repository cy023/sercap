"""Thread-safe in-memory ring buffer with monotonic sequence cursors and search."""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Literal

EntryKind = Literal["rx", "tx", "marker", "event"]

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")


class NoMarkError(ValueError):
    """Raised when since_mark=True is requested before any mark has been set."""


def strip_ansi(text: str) -> str:
    """Strip common ANSI CSI/OSC escape sequences from text."""
    return _ANSI_ESCAPE_RE.sub("", text)


def _truncate_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 3] + "..."


@dataclass(frozen=True)
class LogEntry:
    """Immutable log record captured from or about a serial session."""

    seq: int
    ts: datetime
    monotonic_ms: float
    kind: EntryKind
    text: str
    partial: bool = False


@dataclass
class ReadResult:
    """Bounded read slice returned from RingBuffer.read()."""

    entries: list[LogEntry]
    next_seq: int
    has_more: bool
    truncated: bool
    dropped_count: int
    baseline_monotonic_ms: float | None


@dataclass
class SearchMatch:
    """Single search hit with surrounding context entries."""

    entry: LogEntry
    before: list[LogEntry]
    after: list[LogEntry]


@dataclass
class SearchResult:
    """Bounded search results from buffer or log file."""

    matches: list[SearchMatch]
    total_matches: int
    has_more: bool
    truncated: bool = False


class RingBuffer:
    """Fixed-capacity thread-safe buffer with strictly monotonic entry seq IDs."""

    def __init__(self, max_lines: int = 10_000) -> None:
        if max_lines < 1:
            raise ValueError("max_lines must be >= 1")
        self._max_lines = max_lines
        self._lock = threading.RLock()
        self.condition = threading.Condition(self._lock)
        self._entries: deque[LogEntry] = deque(maxlen=max_lines)
        self._next_seq = 1
        self._last_mark_seq: int | None = None
        self._last_mark_monotonic_ms: float | None = None
        self._last_mark_label: str | None = None
        self._total_appended = 0
        self.created_monotonic_ms = time.monotonic() * 1000.0

    @property
    def max_lines(self) -> int:
        return self._max_lines

    @property
    def latest_seq(self) -> int:
        with self._lock:
            return self._next_seq - 1

    @property
    def oldest_seq(self) -> int | None:
        with self._lock:
            return self._entries[0].seq if self._entries else None

    @property
    def last_mark_seq(self) -> int | None:
        with self._lock:
            return self._last_mark_seq

    @property
    def last_mark_monotonic_ms(self) -> float | None:
        with self._lock:
            return self._last_mark_monotonic_ms

    @property
    def last_mark_label(self) -> str | None:
        with self._lock:
            return self._last_mark_label

    @property
    def total_appended(self) -> int:
        with self._lock:
            return self._total_appended

    def append(
        self,
        kind: EntryKind,
        text: str,
        *,
        partial: bool = False,
        ts: datetime | None = None,
        monotonic_ms: float | None = None,
    ) -> LogEntry:
        now_ts = ts if ts is not None else datetime.now(timezone.utc)
        now_mono = monotonic_ms if monotonic_ms is not None else time.monotonic() * 1000.0
        with self.condition:
            entry = LogEntry(
                seq=self._next_seq,
                ts=now_ts,
                monotonic_ms=now_mono,
                kind=kind,
                text=text,
                partial=partial,
            )
            self._next_seq += 1
            self._total_appended += 1
            self._entries.append(entry)
            self.condition.notify_all()
            return entry

    def mark(
        self,
        label: str = "mark",
        *,
        ts: datetime | None = None,
        monotonic_ms: float | None = None,
    ) -> LogEntry:
        clean_label = label.strip() or "mark"
        with self.condition:
            entry = self.append("marker", clean_label, ts=ts, monotonic_ms=monotonic_ms)
            self._last_mark_seq = entry.seq
            self._last_mark_monotonic_ms = entry.monotonic_ms
            self._last_mark_label = clean_label
            return entry

    def resolve_since_seq(
        self, *, since_seq: int | None, since_mark: bool
    ) -> tuple[int, float | None]:
        if since_seq is not None and since_mark:
            raise ValueError("Cannot specify both since_seq and since_mark=True")
        with self._lock:
            if since_mark:
                if self._last_mark_seq is None:
                    raise NoMarkError("No mark has been set on this session")
                return self._last_mark_seq, self._last_mark_monotonic_ms
            if since_seq is not None:
                if since_seq < 0:
                    raise ValueError("since_seq must be >= 0")
                return since_seq, self.created_monotonic_ms
            return self._next_seq - 1, self.created_monotonic_ms

    def entries_after(self, seq: int) -> list[LogEntry]:
        with self._lock:
            return [e for e in self._entries if e.seq > seq]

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
        if since_seq is not None and since_mark:
            raise ValueError("Cannot specify both since_seq and since_mark=True")
        if limit < 1:
            raise ValueError("limit must be >= 1")
        if max_chars < 1:
            raise ValueError("max_chars must be >= 1")
        if tail is not None and tail < 1:
            raise ValueError("tail must be >= 1")

        with self._lock:
            has_start = since_seq is not None or since_mark
            start_seq: int | None = None
            baseline_mono: float | None = self.created_monotonic_ms

            if since_mark:
                if self._last_mark_seq is None:
                    raise NoMarkError("No mark has been set on this session")
                start_seq = self._last_mark_seq
                baseline_mono = self._last_mark_monotonic_ms
            elif since_seq is not None:
                if since_seq < 0:
                    raise ValueError("since_seq must be >= 0")
                start_seq = since_seq

            truncated = False
            dropped_count = 0
            if start_seq is not None and self._entries:
                oldest = self._entries[0].seq
                if oldest > start_seq + 1:
                    truncated = True
                    dropped_count = oldest - (start_seq + 1)

            candidates = [
                e
                for e in self._entries
                if (start_seq is None or e.seq > start_seq)
                and (include_events or e.kind != "event")
            ]

            use_tail = (not has_start) or (tail is not None)
            if use_tail:
                effective_limit = min(tail, limit) if tail is not None else limit
                tail_slice = candidates[-effective_limit:] if candidates else []
                selected: list[LogEntry] = []
                used_chars = 0
                for entry in reversed(tail_slice):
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
                next_seq = (
                    selected[-1].seq
                    if selected
                    else (start_seq if start_seq is not None else self._next_seq - 1)
                )
                return ReadResult(
                    entries=selected,
                    next_seq=next_seq,
                    has_more=False,
                    truncated=truncated,
                    dropped_count=dropped_count,
                    baseline_monotonic_ms=baseline_mono,
                )

            # Forward pagination from start_seq
            selected_fwd: list[LogEntry] = []
            used_chars = 0
            for entry in candidates:
                if len(selected_fwd) >= limit:
                    break
                entry_len = len(entry.text)
                if selected_fwd and used_chars + entry_len > max_chars:
                    break
                if not selected_fwd and entry_len > max_chars:
                    selected_fwd.append(replace(entry, text=_truncate_text(entry.text, max_chars)))
                    used_chars = max_chars
                    break
                selected_fwd.append(entry)
                used_chars += entry_len

            has_more = len(selected_fwd) < len(candidates)
            assert start_seq is not None
            next_seq = selected_fwd[-1].seq if selected_fwd else start_seq
            return ReadResult(
                entries=selected_fwd,
                next_seq=next_seq,
                has_more=has_more,
                truncated=truncated,
                dropped_count=dropped_count,
                baseline_monotonic_ms=baseline_mono,
            )

    def search(
        self,
        query: str,
        *,
        regex: bool = False,
        ignore_case: bool = True,
        context_lines: int = 2,
        since_mark: bool = False,
        limit: int = 50,
        strip_ansi_codes: bool = True,
    ) -> SearchResult:
        if not query:
            raise ValueError("query must not be empty")
        if limit < 1:
            raise ValueError("limit must be >= 1")
        if context_lines < 0:
            raise ValueError("context_lines must be >= 0")

        compiled: re.Pattern[str] | None = None
        if regex:
            flags = re.IGNORECASE if ignore_case else 0
            compiled = re.compile(query, flags)
        needle = query.lower() if ignore_case else query

        with self._lock:
            start_seq: int | None = None
            truncated = False
            if since_mark:
                if self._last_mark_seq is None:
                    raise NoMarkError("No mark has been set on this session")
                start_seq = self._last_mark_seq
                if self._entries and self._entries[0].seq > start_seq + 1:
                    truncated = True

            candidates = [e for e in self._entries if start_seq is None or e.seq > start_seq]

        matches: list[SearchMatch] = []
        total_matches = 0
        for idx, entry in enumerate(candidates):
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
                after_end = min(len(candidates), idx + 1 + context_lines)
                matches.append(
                    SearchMatch(
                        entry=entry,
                        before=candidates[before_start:idx],
                        after=candidates[idx + 1 : after_end],
                    )
                )

        return SearchResult(
            matches=matches,
            total_matches=total_matches,
            has_more=total_matches > limit,
            truncated=truncated,
        )
