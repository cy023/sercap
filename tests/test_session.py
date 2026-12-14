import time
from pathlib import Path

import pytest

from sercap.log_writer import LogFileWriter
from sercap.session import SerialSession
from sercap.transport import SerialParams
from tests.fakes import FakeTransportFactory


def _make_session(
    tmp_path: Path,
    factory: FakeTransportFactory,
    *,
    max_buffer_lines: int = 100,
    partial_flush_ms: int = 40,
    auto_reconnect: bool = False,
    reconnect_interval_s: float = 0.02,
    allow_write: bool = False,
) -> SerialSession:
    writer = LogFileWriter(tmp_path / "logs", "COM3")
    return SerialSession(
        session_id="COM3",
        params=SerialParams(port="COM3", read_timeout_s=0.01),
        transport_factory=factory,
        log_writer=writer,
        max_buffer_lines=max_buffer_lines,
        partial_flush_ms=partial_flush_ms,
        auto_reconnect=auto_reconnect,
        reconnect_interval_s=reconnect_interval_s,
        allow_write=allow_write,
    )


def test_cross_chunk_crlf_multibyte_utf8_nul_and_invalid_bytes(tmp_path: Path) -> None:
    # Review Focus #1: CR at end of chunk 1 + LF at start of chunk 2 must NOT create blank line
    factory = FakeTransportFactory()
    s = _make_session(tmp_path, factory)
    s.start()
    try:
        t = factory.current
        t.feed(b"line1\r")
        time.sleep(0.01)
        t.feed(b"\n" + "測試".encode("utf-8")[:2])
        time.sleep(0.01)
        t.feed("測試".encode("utf-8")[2:] + b"\x00\xff\n")
        res = s.wait_for(pattern="測試", since_seq=0, timeout_s=1.0)
        assert res.status == "matched"
        texts = [e.text for e in res.entries if e.kind == "rx"]
        assert texts == ["line1", "測試\ufffd"]
    finally:
        s.close()


def test_partial_line_flush_before_hardfault_hang(tmp_path: Path) -> None:
    factory = FakeTransportFactory()
    s = _make_session(tmp_path, factory, partial_flush_ms=30)
    s.start()
    try:
        factory.current.feed(b"HardFault pc=0x08001234")  # no trailing newline
        res = s.wait_for(pattern="HardFault", since_seq=0, timeout_s=1.0)
        assert res.status == "matched"
        assert res.matched_entry is not None
        assert res.matched_entry.partial is True
    finally:
        s.close()


def test_partial_line_flush_when_chunk_ends_mid_line_after_newline(tmp_path: Path) -> None:
    # Final review: "ok\nHardFault..." in ONE chunk leaves a remainder that must still flush
    factory = FakeTransportFactory()
    s = _make_session(tmp_path, factory, partial_flush_ms=30)
    s.start()
    try:
        factory.current.feed(b"boot ok\nHardFault pc=0x1")
        res = s.wait_for(pattern="HardFault", since_seq=0, timeout_s=1.0)
        assert res.status == "matched"
        assert res.matched_entry is not None
        assert res.matched_entry.partial is True
        assert res.matched_entry.text == "HardFault pc=0x1"
    finally:
        s.close()


def test_wait_for_modes_idle_requires_rx_or_semantics_and_window_complete(tmp_path: Path) -> None:
    factory = FakeTransportFactory()
    s = _make_session(tmp_path, factory)
    s.start()
    try:
        s.mark("run1")
        # idle_ms with no rx yet must NOT return idle early -> times out
        r_empty = s.wait_for(idle_ms=30, since_mark=True, timeout_s=0.12)
        assert r_empty.status == "timeout"

        # pattern + idle_ms OR: receives output then goes idle -> returns "idle"
        factory.current.feed(b"booting...\nstill running\n")
        r_idle = s.wait_for(pattern="NEVER_MATCH", idle_ms=50, since_mark=True, timeout_s=1.0)
        assert r_idle.status == "idle"
        assert len([e for e in r_idle.entries if e.kind == "rx"]) == 2

        # Neither pattern nor idle_ms: fixed window capture
        s.mark("window")
        factory.current.feed(b"tick 1\ntick 2\n")
        r_win = s.wait_for(since_mark=True, timeout_s=0.08)
        assert r_win.status == "window_complete"
        assert [e.text for e in r_win.entries if e.kind == "rx"] == ["tick 1", "tick 2"]
    finally:
        s.close()


def test_wait_for_invalid_regex_and_trailing_truncation(tmp_path: Path) -> None:
    # Review Focus #3: invalid regex raises ValueError
    factory = FakeTransportFactory()
    s = _make_session(tmp_path, factory)
    s.start()
    try:
        with pytest.raises(ValueError, match="regex"):
            s.wait_for(pattern="[unclosed", timeout_s=0.1)

        s.mark("trunc")
        factory.current.feed(b"a\nb\nc\nd\nTARGET\n")
        res = s.wait_for(pattern="TARGET", since_mark=True, timeout_s=1.0, max_return_lines=2)
        assert res.status == "matched"
        assert [e.text for e in res.entries] == ["d", "TARGET"]
        assert res.omitted_leading_lines == 3
    finally:
        s.close()


def test_disconnect_without_and_with_auto_reconnect(tmp_path: Path) -> None:
    # Without auto_reconnect -> wakes wait_for with "disconnected"
    f1 = FakeTransportFactory()
    s1 = _make_session(tmp_path / "no_rc", f1, auto_reconnect=False)
    s1.start()
    try:
        f1.current.feed(b"before drop\n")
        f1.current.inject_disconnect(OSError("unplugged"))
        res = s1.wait_for(pattern="NEVER", since_seq=0, timeout_s=1.0)
        assert res.status == "disconnected"
        assert s1.snapshot().state == "disconnected"
    finally:
        s1.close()

    # With auto_reconnect=True -> reconnects and catches post-reset log
    f2 = FakeTransportFactory(fail_next_opens=1)
    s2 = _make_session(tmp_path / "rc", f2, auto_reconnect=True, reconnect_interval_s=0.02)
    s2.start()
    try:
        f2.current.inject_disconnect(OSError("usb-cdc reset"))
        f2.on_next_open_feed(b"BOOT_AFTER_RESET\n")
        res2 = s2.wait_for(pattern="BOOT_AFTER_RESET", since_seq=0, timeout_s=1.5)
        assert res2.status == "matched"
        assert s2.snapshot().state == "open"
    finally:
        s2.close()


def test_write_permission_guard_and_file_search_for_evicted_lines(tmp_path: Path) -> None:
    factory = FakeTransportFactory()
    s_ro = _make_session(tmp_path / "ro", factory, max_buffer_lines=2, allow_write=False)
    s_ro.start()
    try:
        with pytest.raises(PermissionError):
            s_ro.write("hello")
        factory.current.feed(b"evicted_needle\nline2\nline3\nline4\n")
        s_ro.wait_for(pattern="line4", since_seq=0, timeout_s=1.0)
        buf_res = s_ro.search("evicted_needle", scope="buffer")
        assert buf_res.total_matches == 0
        file_res = s_ro.search("evicted_needle", scope="file")
        assert file_res.total_matches == 1
    finally:
        s_ro.close()

    f_rw = FakeTransportFactory()
    s_rw = _make_session(tmp_path / "rw", f_rw, allow_write=True)
    s_rw.start()
    try:
        tx = s_rw.write("start", append_newline=True, newline="\r\n")
        assert tx.kind == "tx"
        assert f_rw.current.written == [b"start\r\n"]
    finally:
        s_rw.close()


def test_ansi_stripped_for_match_but_preserved_in_text(tmp_path: Path) -> None:
    factory = FakeTransportFactory()
    s = _make_session(tmp_path, factory)
    s.start()
    try:
        factory.current.feed(b"\x1b[31mERROR: boom\x1b[0m\n")
        res = s.wait_for(pattern="^ERROR:", since_seq=0, timeout_s=1.0)
        assert res.status == "matched"
        assert res.matched_entry is not None
        assert "\x1b[31m" in res.matched_entry.text

        res2 = s.wait_for(
            pattern="^ERROR:", since_seq=0, timeout_s=0.1, strip_ansi_codes=False
        )
        assert res2.status == "timeout"
    finally:
        s.close()


def test_since_mark_without_mark_raises_no_mark_error(tmp_path: Path) -> None:
    from sercap.buffer import NoMarkError

    factory = FakeTransportFactory()
    s = _make_session(tmp_path, factory)
    s.start()
    try:
        with pytest.raises(NoMarkError):
            s.wait_for(pattern="x", since_mark=True, timeout_s=0.1)
        with pytest.raises(NoMarkError):
            s.search("x", since_mark=True)
    finally:
        s.close()
