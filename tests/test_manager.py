import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sercap.buffer import LogEntry, ReadResult
from sercap.config import SercapConfig
from sercap.formatters import format_actionable_error, format_read, tail_command_hint
from sercap.manager import SessionManager
from sercap.transport import PortInfo, SerialParams
from tests.fakes import FakeTransportFactory


def test_manager_single_default_multi_ambiguity_and_windows_case_dedup(tmp_path: Path) -> None:
    # Review Focus #4: COM3 vs com3 duplicate open rejected
    cfg = SercapConfig(log_dir=tmp_path / "logs")
    ports = [
        PortInfo(device="COM3", description="USB Serial", hwid="USB VID:PID=0403:6001"),
        PortInfo(device="COM4", description="STLink VCP", hwid="USB VID:PID=0483:374B"),
    ]
    mgr = SessionManager(cfg, transport_factory=FakeTransportFactory(), port_lister=lambda: ports)
    try:
        s1 = mgr.open_session(SerialParams(port="COM3"))
        assert mgr.get_session().snapshot().session_id == s1.session_id

        listed = mgr.list_ports()
        assert listed[0][1] == s1.session_id
        assert listed[1][1] is None

        with pytest.raises(ValueError, match="already open"):
            mgr.open_session(SerialParams(port="com3"))
        with pytest.raises(ValueError, match="already open"):
            mgr.open_session(SerialParams(port=r"\\.\COM3"))

        s2 = mgr.open_session(SerialParams(port="COM4"), name="aux")
        assert s2.session_id == "aux"
        with pytest.raises(ValueError, match="Multiple sessions"):
            mgr.get_session()
        assert mgr.get_session("aux").snapshot().port == "COM4"
    finally:
        mgr.close_all()
        assert mgr.status() == []


def test_formatters_delta_ms_tail_hint_and_os_error_guidance(tmp_path: Path) -> None:
    ts = datetime(2026, 12, 13, 15, 15, 2, 156000, tzinfo=timezone.utc)
    res = ReadResult(
        entries=[LogEntry(2, ts, 1152.0, "rx", "[DBG] ok")],
        next_seq=2,
        has_more=False,
        truncated=False,
        dropped_count=0,
        baseline_monotonic_ms=1000.0,
    )
    md = format_read("COM3", "open", tmp_path / "a.log", res, "markdown")
    assert "+152ms" in md
    assert "[DBG] ok" in md

    parsed = json.loads(format_read("COM3", "open", tmp_path / "a.log", res, "json"))
    assert parsed["entries"][0]["delta_ms"] == 152

    assert "tail -f" in tail_command_hint(tmp_path / "a.log", platform_name="linux")
    assert "Get-Content" in tail_command_hint(tmp_path / "a.log", platform_name="win32")
    assert "dialout" in format_actionable_error(
        PermissionError("denied"), port="/dev/ttyUSB0", platform_name="linux"
    )
    assert "PuTTY" in format_actionable_error(
        PermissionError("denied"), port="COM3", platform_name="win32"
    )
