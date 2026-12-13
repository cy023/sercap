"""Cross-platform configuration and default path resolution for sercap."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_BUFFER_LINES = 10_000
DEFAULT_PARTIAL_FLUSH_MS = 100

_TRUTHY = {"1", "true", "yes"}
_FALSY = {"", "0", "false", "no"}


@dataclass(frozen=True)
class SercapConfig:
    """Runtime configuration for the sercap MCP server."""

    log_dir: Path
    max_buffer_lines: int = DEFAULT_MAX_BUFFER_LINES
    allow_write: bool = False
    partial_flush_ms: int = DEFAULT_PARTIAL_FLUSH_MS

    def __post_init__(self) -> None:
        if self.max_buffer_lines < 1:
            raise ValueError("max_buffer_lines must be >= 1")
        if self.partial_flush_ms < 1:
            raise ValueError("partial_flush_ms must be >= 1")


def default_log_dir(
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return the OS-idiomatic default directory for sercap log files."""
    plat = platform_name if platform_name is not None else sys.platform
    environ = env if env is not None else os.environ
    home_dir = home if home is not None else Path.home()

    if plat == "win32":
        local_app_data = environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app_data) if local_app_data else home_dir / "AppData" / "Local"
        return base / "sercap" / "logs"

    if plat == "darwin":
        return home_dir / "Library" / "Logs" / "sercap"

    xdg_state = environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg_state) if xdg_state else home_dir / ".local" / "state"
    return base / "sercap" / "logs"


def _parse_bool_env(raw: str, name: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in _TRUTHY:
        return True
    if normalized in _FALSY:
        return False
    raise ValueError(
        f"Invalid boolean value for {name}: {raw!r} (expected 1/true/yes or 0/false/no)"
    )


def load_config(
    *,
    log_dir: str | Path | None = None,
    max_buffer_lines: int | None = None,
    allow_write: bool | None = None,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> SercapConfig:
    """Resolve SercapConfig with precedence: CLI > SERCAP_* env > OS defaults."""
    environ = env if env is not None else os.environ

    if log_dir is not None:
        resolved_log_dir = Path(log_dir).expanduser()
    elif environ.get("SERCAP_LOG_DIR", "").strip():
        resolved_log_dir = Path(environ["SERCAP_LOG_DIR"].strip()).expanduser()
    else:
        resolved_log_dir = default_log_dir(platform_name=platform_name, env=environ)

    if max_buffer_lines is not None:
        resolved_max_lines = max_buffer_lines
    elif environ.get("SERCAP_MAX_BUFFER_LINES", "").strip():
        raw_lines = environ["SERCAP_MAX_BUFFER_LINES"].strip()
        try:
            resolved_max_lines = int(raw_lines)
        except ValueError as exc:
            raise ValueError(
                f"Invalid integer for SERCAP_MAX_BUFFER_LINES: {raw_lines!r}"
            ) from exc
    else:
        resolved_max_lines = DEFAULT_MAX_BUFFER_LINES

    if allow_write is not None:
        resolved_allow_write = allow_write
    elif "SERCAP_ALLOW_WRITE" in environ:
        resolved_allow_write = _parse_bool_env(environ["SERCAP_ALLOW_WRITE"], "SERCAP_ALLOW_WRITE")
    else:
        resolved_allow_write = False

    return SercapConfig(
        log_dir=resolved_log_dir,
        max_buffer_lines=resolved_max_lines,
        allow_write=resolved_allow_write,
    )
