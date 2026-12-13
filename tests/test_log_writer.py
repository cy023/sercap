from datetime import datetime, timezone
from pathlib import Path

import pytest

from sercap.buffer import LogEntry
from sercap.log_writer import LogFileWriter, format_log_line, sanitize_port_name


def test_sanitize_port_name_cross_platform() -> None:
    assert sanitize_port_name("/dev/ttyUSB0") == "ttyUSB0"
    assert sanitize_port_name("COM3") == "COM3"
    assert sanitize_port_name(r"\\.\COM12") == "COM12"
    assert sanitize_port_name("/dev/serial/by-id/usb-FTDI_12:34") == "usb-FTDI_12_34"


def test_format_log_line_covers_all_kinds_and_partial() -> None:
    ts = datetime(2026, 12, 13, 15, 15, 1, 123000, tzinfo=timezone.utc)
    assert (
        format_log_line(LogEntry(1, ts, 0.0, "rx", "boot"))
        == "[2026-12-13T15:15:01.123Z] [RX] boot"
    )
    assert (
        format_log_line(LogEntry(2, ts, 1.0, "rx", "fault", partial=True))
        == "[2026-12-13T15:15:01.123Z] [RX~] fault"
    )
    assert (
        format_log_line(LogEntry(3, ts, 2.0, "marker", "iter_1"))
        == "[2026-12-13T15:15:01.123Z] [MARK] --- iter_1 ---"
    )
    assert format_log_line(LogEntry(4, ts, 3.0, "tx", "go")) == "[2026-12-13T15:15:01.123Z] [TX] go"
    assert (
        format_log_line(LogEntry(5, ts, 4.0, "event", "reconnected"))
        == "[2026-12-13T15:15:01.123Z] [EVENT] reconnected"
    )


def test_log_writer_flushes_for_concurrent_readers_and_updates_latest_path(tmp_path: Path) -> None:
    writer = LogFileWriter(tmp_path / "logs", "/dev/ttyACM0")
    try:
        ts = datetime(2026, 12, 13, 15, 15, 1, 0, tzinfo=timezone.utc)
        writer.write_entry(LogEntry(1, ts, 0.0, "rx", "hello bare-metal"))

        # Concurrent read while writer is still open
        content = writer.path.read_text(encoding="utf-8")
        assert "hello bare-metal" in content
        assert writer.latest_pointer_path.read_text(encoding="utf-8").strip() == str(
            writer.path.resolve()
        )
    finally:
        writer.close()


def test_log_writer_tolerates_windows_symlink_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny_symlink(self: Path, target: Path) -> None:
        raise OSError("WinError 1314: privilege not held")

    monkeypatch.setattr(Path, "symlink_to", deny_symlink)
    writer = LogFileWriter(tmp_path / "logs", "COM4")
    try:
        assert writer.path.exists()
        assert writer.latest_pointer_path.read_text(encoding="utf-8").strip() == str(
            writer.path.resolve()
        )
    finally:
        writer.close()


def test_log_writer_supports_custom_log_path(tmp_path: Path) -> None:
    custom = tmp_path / "nested" / "custom.log"
    writer = LogFileWriter(tmp_path / "logs", "COM5", log_path=custom)
    try:
        assert writer.path == custom.resolve()
        assert custom.exists()
        assert writer.latest_pointer_path.read_text(encoding="utf-8").strip() == str(
            custom.resolve()
        )
    finally:
        writer.close()
