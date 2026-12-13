import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from sercap.config import SercapConfig
from sercap.manager import SessionManager
from sercap.server import create_server
from tests.fakes import FakeTransportFactory


async def _call_tool_text(mcp, name: str, args: dict) -> tuple[str, bool]:
    result = await mcp.call_tool(name, args)
    is_error = bool(getattr(result, "is_error", False))
    contents = result.content if hasattr(result, "content") else result
    text = "\n".join(c.text for c in contents if hasattr(c, "text"))
    return text, is_error


def test_default_server_hides_write_tool_and_runs_bare_metal_loop(tmp_path: Path) -> None:
    factory = FakeTransportFactory()
    cfg = SercapConfig(log_dir=tmp_path / "logs", allow_write=False)
    mgr = SessionManager(cfg, transport_factory=factory)
    mcp = create_server(cfg, manager=mgr)

    async def run() -> None:
        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        assert "sercap_write" not in names
        assert {
            "sercap_list_ports",
            "sercap_open",
            "sercap_close",
            "sercap_status",
            "sercap_mark",
            "sercap_read",
            "sercap_wait_for",
            "sercap_search",
        }.issubset(names)

        open_text, open_err = await _call_tool_text(
            mcp,
            "sercap_open",
            {"params": {"port": "COM3", "baudrate": 115200, "response_format": "json"}},
        )
        assert not open_err
        open_out = json.loads(open_text)
        assert open_out["session_id"] == "COM3"

        await _call_tool_text(mcp, "sercap_mark", {"params": {"label": "iter_1"}})
        factory.current.feed(b"[DBG] init_ok\r\n[DBG] irq_cnt=3\r\n")

        wait_text, wait_err = await _call_tool_text(
            mcp,
            "sercap_wait_for",
            {
                "params": {
                    "pattern": "irq_cnt=3",
                    "since_mark": True,
                    "timeout_s": 1.0,
                    "response_format": "json",
                }
            },
        )
        assert not wait_err
        wait_out = json.loads(wait_text)
        assert wait_out["status"] == "matched"
        assert len(wait_out["entries"]) == 2
        assert wait_out["entries"][0]["delta_ms"] is not None

        read_text, read_err = await _call_tool_text(
            mcp,
            "sercap_read",
            {"params": {"since_mark": True, "response_format": "json"}},
        )
        assert not read_err
        read_out = json.loads(read_text)
        assert read_out["count"] == 2

        search_text, search_err = await _call_tool_text(
            mcp,
            "sercap_search",
            {"params": {"query": "init_ok", "since_mark": True, "response_format": "json"}},
        )
        assert not search_err
        assert json.loads(search_text)["total_matches"] == 1

        # Review Focus #3: invalid regex returns actionable error message
        err_text, _ = await _call_tool_text(
            mcp,
            "sercap_wait_for",
            {"params": {"pattern": "[unclosed", "timeout_s": 0.2}},
        )
        assert "Error:" in err_text and "regex" in err_text.lower()

        # Pydantic mutual-exclusion & extra="forbid" checks
        with pytest.raises(ToolError, match="since_seq"):
            await mcp.call_tool("sercap_read", {"params": {"since_seq": 1, "since_mark": True}})

        with pytest.raises(ToolError, match="unknown_field"):
            await mcp.call_tool("sercap_read", {"params": {"unknown_field": 1}})

        status_text, _ = await _call_tool_text(
            mcp, "sercap_status", {"params": {"response_format": "json"}}
        )
        assert json.loads(status_text)["allow_write"] is False

        close_text, close_err = await _call_tool_text(mcp, "sercap_close", {"params": {}})
        assert not close_err
        assert "Closed" in close_text

    asyncio.run(run())


def test_allow_write_registers_sercap_write_tool(tmp_path: Path) -> None:
    factory = FakeTransportFactory()
    cfg = SercapConfig(log_dir=tmp_path / "logs", allow_write=True)
    mgr = SessionManager(cfg, transport_factory=factory)
    mcp = create_server(cfg, manager=mgr)

    async def run() -> None:
        names = {t.name for t in await mcp.list_tools()}
        assert "sercap_write" in names
        await _call_tool_text(mcp, "sercap_open", {"params": {"port": "COM3"}})
        out, is_err = await _call_tool_text(mcp, "sercap_write", {"params": {"data": "go"}})
        assert not is_err
        assert "go" in out
        assert factory.current.written == [b"go\n"]
        await _call_tool_text(mcp, "sercap_close", {"params": {}})

    asyncio.run(run())


def test_cli_help_and_stdout_cleanliness() -> None:
    # Review Focus #5: CLI --help works and internal logging writes strictly to stderr
    proc = subprocess.run(
        [sys.executable, "-m", "sercap", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--allow-write" in proc.stdout
    assert "--log-dir" in proc.stdout

    log_proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import logging; from sercap.__main__ import configure_logging; "
            "configure_logging(); logging.getLogger('sercap').info('boot-check')",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert log_proc.stdout == ""
    assert "boot-check" in log_proc.stderr
