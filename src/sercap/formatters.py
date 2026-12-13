"""Shared Markdown/JSON response formatters and cross-platform error guidance."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Literal

from serial import SerialException

from sercap.buffer import LogEntry, NoMarkError, ReadResult, SearchResult
from sercap.log_writer import format_timestamp_utc
from sercap.session import SessionSnapshot, WaitResult
from sercap.transport import PortInfo

ResponseFormat = Literal["markdown", "json"]


def tail_command_hint(log_file: Path, platform_name: str | None = None) -> str:
    """Return an OS-appropriate command for live human log viewing."""
    plat = platform_name if platform_name is not None else sys.platform
    if plat == "win32":
        return f'Get-Content -Path "{log_file}" -Wait'
    return f'tail -f "{log_file}"'


def format_actionable_error(
    exc: Exception,
    *,
    port: str | None = None,
    platform_name: str | None = None,
) -> str:
    """Convert exceptions into concise, actionable error messages for MCP agents."""
    plat = platform_name if platform_name is not None else sys.platform

    if isinstance(exc, NoMarkError):
        return (
            f"Error: {exc}. Call sercap_mark first to establish a checkpoint, "
            "or omit since_mark / pass since_seq=0 to read from the beginning."
        )

    if isinstance(exc, PermissionError):
        msg = str(exc)
        if "read-only mode" in msg.lower() or "write operations are disabled" in msg.lower():
            return f"Error: {msg}"
        target = port or "the serial port"
        if plat == "win32":
            return (
                f"Error: Access denied opening {target} ({msg}). "
                "Close any other program holding this COM port (PuTTY, Tera Term, "
                "VS Code Serial Monitor, Arduino IDE) and try again."
            )
        return (
            f"Error: Permission denied opening {target} ({msg}). "
            "Add your user to the 'dialout' (or 'uucp' on Arch) group and re-login "
            "(e.g., `sudo usermod -aG dialout $USER`), and ensure tio/minicom/picocom "
            "is not holding the port."
        )

    if isinstance(exc, (FileNotFoundError, SerialException)):
        msg = str(exc)
        lower = msg.lower()
        if "permission denied" in lower or "access is denied" in lower:
            return format_actionable_error(
                PermissionError(msg), port=port, platform_name=plat
            )
        target = port or "requested port"
        return (
            f"Error: Could not access {target}: {msg}. "
            "Call sercap_list_ports to verify the current port name "
            "(USB ports can renumber after replug)."
        )

    if isinstance(exc, re.error):
        return f"Error: Invalid regex pattern: {exc}. Escape special characters or set regex=False."

    if isinstance(exc, (ValueError, KeyError)):
        detail = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        return f"Error: {detail}"

    if isinstance(exc, OSError):
        return f"Error: I/O error: {exc}."

    return f"Error: Unexpected {type(exc).__name__}: {exc}"


def _entry_delta_ms(entry: LogEntry, baseline_mono: float | None) -> int | None:
    if baseline_mono is None or entry.monotonic_ms <= 0.0:
        return None
    return int(round(entry.monotonic_ms - baseline_mono))


def _entry_to_dict(entry: LogEntry, baseline_mono: float | None) -> dict[str, Any]:
    return {
        "seq": entry.seq,
        "ts": format_timestamp_utc(entry.ts),
        "delta_ms": _entry_delta_ms(entry, baseline_mono),
        "kind": entry.kind,
        "partial": entry.partial,
        "text": entry.text,
    }


def _format_entry_md(entry: LogEntry, baseline_mono: float | None) -> str:
    utc_ts = format_timestamp_utc(entry.ts)
    short_time = utc_ts[11:23]  # HH:MM:SS.mmm
    delta = _entry_delta_ms(entry, baseline_mono)
    delta_str = f" {delta:+d}ms" if delta is not None else ""
    tag = "RX~" if (entry.kind == "rx" and entry.partial) else entry.kind.upper()
    if entry.kind == "marker":
        tag = "MARK"
    return f"#{entry.seq} [{short_time}{delta_str}] [{tag}] {entry.text}"


def _dump_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def format_ports(
    ports: list[tuple[PortInfo, str | None]],
    fmt: ResponseFormat = "markdown",
) -> str:
    if fmt == "json":
        return _dump_json(
            {
                "count": len(ports),
                "ports": [
                    {
                        "device": p.device,
                        "description": p.description,
                        "hwid": p.hwid,
                        "vid": f"0x{p.vid:04X}" if p.vid is not None else None,
                        "pid": f"0x{p.pid:04X}" if p.pid is not None else None,
                        "serial_number": p.serial_number,
                        "manufacturer": p.manufacturer,
                        "active_session_id": sid,
                    }
                    for p, sid in ports
                ],
            }
        )

    if not ports:
        return "No serial ports detected."

    lines = [f"Available serial ports ({len(ports)}):"]
    for p, sid in ports:
        vid_pid = f" ({p.vid:04X}:{p.pid:04X})" if (p.vid is not None and p.pid is not None) else ""
        status = f" [OPEN as `{sid}`]" if sid else ""
        desc = p.description or "Unknown device"
        sn = f" SN={p.serial_number}" if p.serial_number else ""
        lines.append(f"- `{p.device}` — {desc}{vid_pid}{sn}{status}")
    return "\n".join(lines)


def format_open_result(
    snap: SessionSnapshot,
    fmt: ResponseFormat = "markdown",
    *,
    platform_name: str | None = None,
) -> str:
    tail_hint = tail_command_hint(snap.log_file, platform_name=platform_name)
    if fmt == "json":
        return _dump_json(
            {
                "session_id": snap.session_id,
                "port": snap.port,
                "baudrate": snap.baudrate,
                "state": snap.state,
                "auto_reconnect": snap.auto_reconnect,
                "current_seq": snap.latest_seq,
                "log_file": str(snap.log_file),
                "tail_hint": tail_hint,
            }
        )

    return "\n".join(
        [
            f"Opened `{snap.port}` as session `{snap.session_id}` @ {snap.baudrate} baud "
            f"(auto_reconnect={snap.auto_reconnect}).",
            f"- Log file: `{snap.log_file}`",
            f"- Live view: `{tail_hint}`",
            f"- Current seq: `{snap.latest_seq}`",
        ]
    )


def format_close_result(snap: SessionSnapshot, fmt: ResponseFormat = "markdown") -> str:
    if fmt == "json":
        return _dump_json(
            {
                "session_id": snap.session_id,
                "port": snap.port,
                "state": snap.state,
                "total_lines": snap.total_lines,
                "bytes_rx": snap.bytes_rx,
                "log_file": str(snap.log_file),
            }
        )

    return "\n".join(
        [
            f"Closed session `{snap.session_id}` (`{snap.port}`).",
            f"- Captured: {snap.total_lines} entries ({snap.bytes_rx} bytes RX)",
            f"- Saved log: `{snap.log_file}`",
        ]
    )


def format_status(
    snaps: list[SessionSnapshot],
    *,
    allow_write: bool,
    fmt: ResponseFormat = "markdown",
    platform_name: str | None = None,
) -> str:
    if fmt == "json":
        return _dump_json(
            {
                "allow_write": allow_write,
                "count": len(snaps),
                "sessions": [
                    {
                        "session_id": s.session_id,
                        "port": s.port,
                        "baudrate": s.baudrate,
                        "state": s.state,
                        "auto_reconnect": s.auto_reconnect,
                        "latest_seq": s.latest_seq,
                        "last_mark_seq": s.last_mark_seq,
                        "total_lines": s.total_lines,
                        "bytes_rx": s.bytes_rx,
                        "log_file": str(s.log_file),
                        "tail_hint": tail_command_hint(s.log_file, platform_name=platform_name),
                        "last_error": s.last_error,
                    }
                    for s in snaps
                ],
            }
        )

    mode = "read-write (--allow-write)" if allow_write else "read-only"
    if not snaps:
        return f"sercap mode: {mode}. No active serial sessions."

    lines = [f"sercap mode: {mode} | Active sessions ({len(snaps)}):"]
    for s in snaps:
        err = f" | last_error={s.last_error}" if s.last_error else ""
        lines.append(
            f"- `{s.session_id}` (`{s.port}` @ {s.baudrate}): state={s.state}, "
            f"seq={s.latest_seq}, mark={s.last_mark_seq}, bytes_rx={s.bytes_rx}, "
            f"auto_reconnect={s.auto_reconnect}{err}"
        )
        lines.append(f"  log: `{s.log_file}`")
    return "\n".join(lines)


def format_mark(session_id: str, entry: LogEntry, fmt: ResponseFormat = "markdown") -> str:
    if fmt == "json":
        return _dump_json(
            {
                "session_id": session_id,
                "mark_seq": entry.seq,
                "label": entry.text,
                "ts": format_timestamp_utc(entry.ts),
            }
        )
    return (
        f"Marked session `{session_id}` at seq `{entry.seq}` "
        f"(label=`{entry.text}`, ts={format_timestamp_utc(entry.ts)})."
    )


def format_read(
    session_id: str,
    state: str,
    log_file: Path,
    res: ReadResult,
    fmt: ResponseFormat = "markdown",
) -> str:
    if fmt == "json":
        return _dump_json(
            {
                "session_id": session_id,
                "session_state": state,
                "count": len(res.entries),
                "next_seq": res.next_seq,
                "has_more": res.has_more,
                "truncated": res.truncated,
                "dropped_count": res.dropped_count,
                "log_file": str(log_file),
                "entries": [_entry_to_dict(e, res.baseline_monotonic_ms) for e in res.entries],
            }
        )

    header = (
        f"Session `{session_id}` (state={state}) — {len(res.entries)} entries "
        f"(next_seq={res.next_seq}, has_more={res.has_more})"
    )
    lines = [header]
    if res.truncated:
        lines.append(
            f"Warning: {res.dropped_count} earlier entries were evicted from ring buffer; "
            f"use sercap_search(scope='file') or inspect `{log_file}` for full history."
        )
    if not res.entries:
        lines.append("(no entries)")
    else:
        lines.append("```text")
        lines.extend(_format_entry_md(e, res.baseline_monotonic_ms) for e in res.entries)
        lines.append("```")
    return "\n".join(lines)


def format_wait(session_id: str, res: WaitResult, fmt: ResponseFormat = "markdown") -> str:
    if fmt == "json":
        return _dump_json(
            {
                "session_id": session_id,
                "status": res.status,
                "elapsed_ms": round(res.elapsed_ms, 1),
                "next_seq": res.next_seq,
                "omitted_leading_lines": res.omitted_leading_lines,
                "last_error": res.last_error,
                "matched_entry": (
                    _entry_to_dict(res.matched_entry, res.baseline_monotonic_ms)
                    if res.matched_entry is not None
                    else None
                ),
                "entries": [_entry_to_dict(e, res.baseline_monotonic_ms) for e in res.entries],
            }
        )

    header = (
        f"Wait on `{session_id}` finished: status=`{res.status}` "
        f"({res.elapsed_ms:.0f}ms, next_seq={res.next_seq}, returned={len(res.entries)})"
    )
    lines = [header]
    if res.last_error:
        lines.append(f"Error detail: {res.last_error}")
    if res.omitted_leading_lines > 0:
        lines.append(
            f"(omitted {res.omitted_leading_lines} earlier lines; kept trailing context)"
        )
    if not res.entries:
        lines.append("(no entries captured)")
    else:
        lines.append("```text")
        lines.extend(_format_entry_md(e, res.baseline_monotonic_ms) for e in res.entries)
        lines.append("```")
    return "\n".join(lines)


def format_search(
    session_id: str,
    scope: str,
    res: SearchResult,
    fmt: ResponseFormat = "markdown",
) -> str:
    if fmt == "json":
        return _dump_json(
            {
                "session_id": session_id,
                "scope": scope,
                "total_matches": res.total_matches,
                "returned_matches": len(res.matches),
                "has_more": res.has_more,
                "truncated": res.truncated,
                "matches": [
                    {
                        "entry": _entry_to_dict(m.entry, None),
                        "before": [_entry_to_dict(b, None) for b in m.before],
                        "after": [_entry_to_dict(a, None) for a in m.after],
                    }
                    for m in res.matches
                ],
            }
        )

    lines = [
        f"Search `{session_id}` (scope={scope}): {res.total_matches} match(es) "
        f"(showing {len(res.matches)}, has_more={res.has_more})"
    ]
    if res.truncated:
        lines.append(
            "Note: Earlier entries were evicted from ring buffer; "
            "use scope='file' for full log."
        )
    if not res.matches:
        lines.append("No matches found.")
        return "\n".join(lines)

    for idx, match in enumerate(res.matches, start=1):
        lines.append(f"\n### Match {idx} (seq #{match.entry.seq})")
        lines.append("```text")
        for b in match.before:
            lines.append("  " + _format_entry_md(b, None))
        lines.append("> " + _format_entry_md(match.entry, None))
        for a in match.after:
            lines.append("  " + _format_entry_md(a, None))
        lines.append("```")
    return "\n".join(lines)


def format_write(session_id: str, entry: LogEntry, fmt: ResponseFormat = "markdown") -> str:
    if fmt == "json":
        return _dump_json(
            {
                "session_id": session_id,
                "seq": entry.seq,
                "ts": format_timestamp_utc(entry.ts),
                "sent": entry.text,
            }
        )
    return f"Sent to `{session_id}` (seq #{entry.seq}): `{entry.text}`"
