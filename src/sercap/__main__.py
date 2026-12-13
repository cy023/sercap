"""CLI entry point for sercap stdio MCP server."""

from __future__ import annotations

import argparse
import logging
import sys

from sercap import __version__
from sercap.config import load_config
from sercap.server import create_server


def configure_logging(level: int = logging.INFO) -> None:
    """Configure root logging strictly to stderr so stdout remains clean for MCP stdio."""
    logging.basicConfig(
        stream=sys.stderr,
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        force=True,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sercap",
        description="Lightweight cross-platform bare-metal UART MCP server (observe-first).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--log-dir",
        default=None,
        help="Directory for live UART log files (overrides SERCAP_LOG_DIR and OS default).",
    )
    parser.add_argument(
        "--max-buffer-lines",
        type=int,
        default=None,
        help="In-memory ring buffer line limit per session (default: 10000).",
    )
    parser.add_argument(
        "--allow-write",
        action="store_true",
        default=None,
        help="Enable opt-in sercap_write tool (default: read-only mode).",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug logging on stderr.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    configure_logging(logging.DEBUG if args.debug else logging.INFO)

    try:
        config = load_config(
            log_dir=args.log_dir,
            max_buffer_lines=args.max_buffer_lines,
            allow_write=True if args.allow_write else None,
        )
    except ValueError as exc:
        print(f"sercap configuration error: {exc}", file=sys.stderr)
        sys.exit(2)

    logger = logging.getLogger("sercap")
    logger.info(
        "Starting sercap_mcp v%s (log_dir=%s, max_buffer_lines=%d, allow_write=%s)",
        __version__,
        config.log_dir,
        config.max_buffer_lines,
        config.allow_write,
    )
    server = create_server(config)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
