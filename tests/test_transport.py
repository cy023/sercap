import os

import pytest

from sercap.transport import SerialParams, open_pyserial
from tests.fakes import FakeSerialTransport


def test_fake_serial_transport_read_write_and_disconnect() -> None:
    t = FakeSerialTransport(read_timeout_s=0.01)
    t.feed(b"hello\r\n")
    assert t.read(64) == b"hello\r\n"
    assert t.read(64) == b""  # timeout returns empty bytes
    assert t.write(b"ping\n") == 5
    assert t.written == [b"ping\n"]

    t.inject_disconnect(OSError("USB unplugged"))
    with pytest.raises(OSError, match="USB unplugged"):
        t.read(64)


@pytest.mark.skipif(os.name != "posix", reason="POSIX PTY integration test")
def test_pyserial_transport_reads_from_posix_pty() -> None:
    import pty

    master_fd, slave_fd = pty.openpty()
    slave_name = os.ttyname(slave_fd)
    transport = open_pyserial(SerialParams(port=slave_name, baudrate=115200, read_timeout_s=0.05))
    try:
        os.write(master_fd, b"pty-ok\n")
        data = transport.read(64)
        assert b"pty-ok\n" in data
    finally:
        transport.close()
        os.close(master_fd)
        os.close(slave_fd)
