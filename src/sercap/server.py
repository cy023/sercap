"""MCP server factory, Pydantic v2 tool schemas, and tool registrations for sercap."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, model_validator
from serial import SerialException

from sercap.buffer import NoMarkError
from sercap.config import SercapConfig
from sercap.formatters import (
    ResponseFormat,
    format_actionable_error,
    format_close_result,
    format_mark,
    format_open_result,
    format_ports,
    format_read,
    format_search,
    format_status,
    format_wait,
    format_write,
)
from sercap.manager import SessionManager
from sercap.transport import ByteSizeType, ParityType, SerialParams, StopBitsType

_HANDLED_ERRORS = (
    NoMarkError,
    ValueError,
    KeyError,
    PermissionError,
    FileNotFoundError,
    SerialException,
    OSError,
    re.error,
)


class ListPortsInput(BaseModel):
    """Input model for listing available OS serial ports."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    response_format: ResponseFormat = Field(
        default="markdown",
        description="Output format: 'markdown' (concise) or 'json' (structured).",
    )


class OpenPortInput(BaseModel):
    """Input model for opening a serial port and starting background capture."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    port: str = Field(
        ...,
        min_length=1,
        description="Serial port path (e.g. '/dev/ttyACM0', '/dev/ttyUSB0', 'COM3').",
    )
    baudrate: int = Field(default=115200, ge=300, le=12_000_000, description="UART baud rate.")
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Optional friendly session_id alias (defaults to sanitized port name).",
    )
    bytesize: ByteSizeType = Field(default=8, description="Data bits: 5, 6, 7, or 8.")
    parity: ParityType = Field(default="N", description="Parity: 'N', 'E', 'O', 'M', or 'S'.")
    stopbits: StopBitsType = Field(default=1, description="Stop bits: 1, 1.5, or 2.")
    auto_reconnect: bool = Field(
        default=False,
        description=(
            "Auto-reconnect after transient USB-CDC disconnects across firmware resets. "
            "Keep False when sharing the port with an external serial flasher."
        ),
    )
    log_path: str | None = Field(
        default=None,
        description=(
            "Optional custom log file path "
            "(defaults to OS-idiomatic sercap log directory)."
        ),
    )
    response_format: ResponseFormat = Field(default="markdown", description="Output format.")


class ClosePortInput(BaseModel):
    """Input model for closing an active serial session."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    session_id: str | None = Field(
        default=None,
        description="Session ID to close. Optional when only one session is open.",
    )
    response_format: ResponseFormat = Field(default="markdown", description="Output format.")


class StatusInput(BaseModel):
    """Input model for checking session status and log paths."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    session_id: str | None = Field(
        default=None,
        description="Optional session ID filter; omit to list all active sessions.",
    )
    response_format: ResponseFormat = Field(default="markdown", description="Output format.")


class MarkInput(BaseModel):
    """Input model for inserting a named checkpoint marker."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    label: str = Field(
        default="mark",
        min_length=1,
        max_length=120,
        description="Checkpoint label written to buffer and log file (e.g. 'iter_01_dma_fix').",
    )
    session_id: str | None = Field(
        default=None,
        description="Session ID. Optional when only one session is open.",
    )
    response_format: ResponseFormat = Field(default="markdown", description="Output format.")


class ReadInput(BaseModel):
    """Input model for bounded incremental or tail reading from the ring buffer."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    session_id: str | None = Field(
        default=None,
        description="Session ID. Optional when only one session is open.",
    )
    since_seq: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Read entries with seq > since_seq (forward pagination). "
            "Mutually exclusive with since_mark."
        ),
    )
    since_mark: bool = Field(
        default=False,
        description=(
            "Read entries after the latest sercap_mark checkpoint. "
            "Mutually exclusive with since_seq."
        ),
    )
    tail: int | None = Field(
        default=None,
        ge=1,
        le=500,
        description="Return the last N entries (optionally within the since_seq/since_mark range).",
    )
    limit: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Maximum number of entries to return (1-500).",
    )
    max_chars: int = Field(
        default=16_000,
        ge=100,
        le=64_000,
        description="Maximum total text characters to return (protects LLM context).",
    )
    include_events: bool = Field(
        default=True,
        description="Include lifecycle event entries (open/disconnect/reconnect).",
    )
    response_format: ResponseFormat = Field(default="markdown", description="Output format.")

    @model_validator(mode="after")
    def _check_cursor_exclusivity(self) -> ReadInput:
        if self.since_seq is not None and self.since_mark:
            raise ValueError("Cannot specify both since_seq and since_mark=True.")
        return self


class WaitForInput(BaseModel):
    """Input model for waiting on a regex pattern, idle silence, or fixed capture window."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    pattern: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Optional regex to match against incoming RX lines "
            "(e.g. 'PASS|HardFault|ASSERT')."
        ),
    )
    idle_ms: int | None = Field(
        default=None,
        ge=10,
        le=60_000,
        description=(
            "Optional silence duration in ms after at least one new RX line "
            "to return status='idle'."
        ),
    )
    timeout_s: float = Field(
        default=10.0,
        gt=0.0,
        le=120.0,
        description=(
            "Maximum wait duration in seconds (max 120s). "
            "If pattern & idle_ms are omitted, captures for this fixed window."
        ),
    )
    since_seq: int | None = Field(
        default=None,
        ge=0,
        description="Scan entries with seq > since_seq. Mutually exclusive with since_mark.",
    )
    since_mark: bool = Field(
        default=False,
        description=(
            "Scan entries after the latest sercap_mark checkpoint. "
            "Mutually exclusive with since_seq."
        ),
    )
    strip_ansi: bool = Field(
        default=True,
        description="Strip ANSI color escape codes before matching pattern.",
    )
    max_return_lines: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Maximum trailing lines to return (1-500).",
    )
    max_chars: int = Field(
        default=16_000,
        ge=100,
        le=64_000,
        description="Maximum total text characters to return.",
    )
    session_id: str | None = Field(
        default=None,
        description="Session ID. Optional when only one session is open.",
    )
    response_format: ResponseFormat = Field(default="markdown", description="Output format.")

    @model_validator(mode="after")
    def _check_cursor_exclusivity(self) -> WaitForInput:
        if self.since_seq is not None and self.since_mark:
            raise ValueError("Cannot specify both since_seq and since_mark=True.")
        return self


class SearchInput(BaseModel):
    """Input model for searching captured logs in memory or on disk."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    query: str = Field(..., min_length=1, description="Substring or regex pattern to search for.")
    regex: bool = Field(default=False, description="Interpret query as a regular expression.")
    ignore_case: bool = Field(default=True, description="Case-insensitive matching.")
    context_lines: int = Field(
        default=2,
        ge=0,
        le=10,
        description="Lines of before/after context per match (0-10).",
    )
    scope: Literal["buffer", "file"] = Field(
        default="buffer",
        description="Search in-memory ring buffer ('buffer') or full on-disk log file ('file').",
    )
    since_mark: bool = Field(
        default=False,
        description="Restrict search to entries after the latest sercap_mark checkpoint.",
    )
    limit: int = Field(default=50, ge=1, le=200, description="Maximum matches to return (1-200).")
    strip_ansi: bool = Field(default=True, description="Strip ANSI codes before matching.")
    session_id: str | None = Field(
        default=None,
        description="Session ID. Optional when only one session is open.",
    )
    response_format: ResponseFormat = Field(default="markdown", description="Output format.")


class WriteInput(BaseModel):
    """Input model for opt-in plain-text UART writing (--allow-write only)."""

    model_config = ConfigDict(extra="forbid")

    data: str = Field(..., description="Plain UTF-8 text to transmit to the serial port.")
    append_newline: bool = Field(default=True, description="Append newline sequence after data.")
    newline: Literal["\r\n", "\n", "\r"] = Field(
        default="\n",
        description="Line terminator appended when append_newline=True.",
    )
    session_id: str | None = Field(
        default=None,
        description="Session ID. Optional when only one session is open.",
    )
    response_format: ResponseFormat = Field(default="markdown", description="Output format.")


def create_server(
    config: SercapConfig,
    manager: SessionManager | None = None,
) -> MCPServer:
    """Create and configure the sercap_mcp MCPServer instance."""
    session_manager = manager if manager is not None else SessionManager(config)

    @asynccontextmanager
    async def _lifespan(_server: MCPServer) -> AsyncIterator[dict[str, SessionManager]]:
        try:
            yield {"manager": session_manager}
        finally:
            await asyncio.to_thread(session_manager.close_all)

    mcp = MCPServer(
        "sercap_mcp",
        instructions=(
            "Observe-first bare-metal UART capture server. Typical workflow: "
            "sercap_list_ports -> sercap_open -> sercap_mark -> flash/reset MCU -> "
            "sercap_wait_for(since_mark=True) -> sercap_read / sercap_search -> sercap_close."
        ),
        lifespan=_lifespan,
    )

    @mcp.tool(
        name="sercap_list_ports",
        annotations=ToolAnnotations(
            title="List Serial Ports",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    async def sercap_list_ports(params: ListPortsInput = ListPortsInput()) -> str:
        """List OS serial ports with hardware metadata and active sercap session status."""
        try:
            ports = await asyncio.to_thread(session_manager.list_ports)
            return format_ports(ports, params.response_format)
        except _HANDLED_ERRORS as exc:
            return format_actionable_error(exc)

    @mcp.tool(
        name="sercap_open",
        annotations=ToolAnnotations(
            title="Open Serial Port",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    async def sercap_open(params: OpenPortInput) -> str:
        """Open a serial port, start background capture, and mirror output to a live log file."""
        try:
            serial_params = SerialParams(
                port=params.port,
                baudrate=params.baudrate,
                bytesize=params.bytesize,
                parity=params.parity,
                stopbits=params.stopbits,
            )
            log_path = Path(params.log_path) if params.log_path else None
            snap = await asyncio.to_thread(
                session_manager.open_session,
                serial_params,
                name=params.name,
                auto_reconnect=params.auto_reconnect,
                log_path=log_path,
            )
            return format_open_result(snap, params.response_format)
        except _HANDLED_ERRORS as exc:
            return format_actionable_error(exc, port=params.port)

    @mcp.tool(
        name="sercap_close",
        annotations=ToolAnnotations(
            title="Close Serial Port",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    )
    async def sercap_close(params: ClosePortInput = ClosePortInput()) -> str:
        """Stop capture, flush and close the log file, and release the OS serial port."""
        try:
            snap = await asyncio.to_thread(session_manager.close_session, params.session_id)
            return format_close_result(snap, params.response_format)
        except _HANDLED_ERRORS as exc:
            return format_actionable_error(exc)

    @mcp.tool(
        name="sercap_status",
        annotations=ToolAnnotations(
            title="Serial Session Status",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    async def sercap_status(params: StatusInput = StatusInput()) -> str:
        """Inspect active/disconnected sessions, sequence cursors, log paths, and write mode."""
        try:
            snaps = session_manager.status(params.session_id)
            return format_status(
                snaps,
                allow_write=config.allow_write,
                fmt=params.response_format,
            )
        except _HANDLED_ERRORS as exc:
            return format_actionable_error(exc)

    @mcp.tool(
        name="sercap_mark",
        annotations=ToolAnnotations(
            title="Insert Log Checkpoint Mark",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    )
    async def sercap_mark(params: MarkInput = MarkInput()) -> str:
        """Insert a named checkpoint before flashing/resetting so queries isolate new output."""
        try:
            session = session_manager.get_session(params.session_id)
            entry = session.mark(params.label)
            return format_mark(session.session_id, entry, params.response_format)
        except _HANDLED_ERRORS as exc:
            return format_actionable_error(exc)

    @mcp.tool(
        name="sercap_read",
        annotations=ToolAnnotations(
            title="Read Captured UART Log",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    async def sercap_read(params: ReadInput = ReadInput()) -> str:
        """Read bounded entries from the ring buffer with millisecond timestamps and +ms deltas."""
        try:
            session = session_manager.get_session(params.session_id)
            res = session.read(
                since_seq=params.since_seq,
                since_mark=params.since_mark,
                tail=params.tail,
                limit=params.limit,
                max_chars=params.max_chars,
                include_events=params.include_events,
            )
            snap = session.snapshot()
            return format_read(
                session.session_id,
                snap.state,
                snap.log_file,
                res,
                params.response_format,
            )
        except _HANDLED_ERRORS as exc:
            return format_actionable_error(exc)

    @mcp.tool(
        name="sercap_wait_for",
        annotations=ToolAnnotations(
            title="Wait for UART Pattern, Idle, or Capture Window",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    async def sercap_wait_for(params: WaitForInput = WaitForInput()) -> str:
        """Wait for regex match, RX idle silence, or fixed capture window (up to timeout_s)."""
        try:
            session = session_manager.get_session(params.session_id)
            res = await asyncio.to_thread(
                session.wait_for,
                pattern=params.pattern,
                idle_ms=params.idle_ms,
                timeout_s=params.timeout_s,
                since_seq=params.since_seq,
                since_mark=params.since_mark,
                strip_ansi_codes=params.strip_ansi,
                max_return_lines=params.max_return_lines,
                max_chars=params.max_chars,
            )
            return format_wait(session.session_id, res, params.response_format)
        except _HANDLED_ERRORS as exc:
            return format_actionable_error(exc)

    @mcp.tool(
        name="sercap_search",
        annotations=ToolAnnotations(
            title="Search UART Logs",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    async def sercap_search(params: SearchInput) -> str:
        """Search UART logs in ring buffer or full on-disk log file with context lines."""
        try:
            session = session_manager.get_session(params.session_id)
            res = await asyncio.to_thread(
                session.search,
                params.query,
                regex=params.regex,
                ignore_case=params.ignore_case,
                context_lines=params.context_lines,
                scope=params.scope,
                since_mark=params.since_mark,
                limit=params.limit,
                strip_ansi_codes=params.strip_ansi,
            )
            return format_search(session.session_id, params.scope, res, params.response_format)
        except _HANDLED_ERRORS as exc:
            return format_actionable_error(exc)

    if config.allow_write:

        @mcp.tool(
            name="sercap_write",
            annotations=ToolAnnotations(
                title="Write Text to Serial Port",
                read_only_hint=False,
                destructive_hint=True,
                idempotent_hint=False,
                open_world_hint=True,
            ),
        )
        async def sercap_write(params: WriteInput) -> str:
            """Transmit plain UTF-8 text to an open serial port (enabled only via --allow-write)."""
            try:
                session = session_manager.get_session(params.session_id)
                entry = await asyncio.to_thread(
                    session.write,
                    params.data,
                    append_newline=params.append_newline,
                    newline=params.newline,
                )
                return format_write(session.session_id, entry, params.response_format)
            except _HANDLED_ERRORS as exc:
                return format_actionable_error(exc)

    return mcp
