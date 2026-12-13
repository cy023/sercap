"""Serial transport abstraction and pyserial implementation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

import serial
from serial.tools import list_ports

ParityType = Literal["N", "E", "O", "M", "S"]
StopBitsType = Literal[1, 1.5, 2]
ByteSizeType = Literal[5, 6, 7, 8]


@dataclass(frozen=True)
class PortInfo:
    """Metadata describing an OS serial port."""

    device: str
    description: str
    hwid: str
    vid: int | None = None
    pid: int | None = None
    serial_number: str | None = None
    manufacturer: str | None = None


@dataclass(frozen=True)
class SerialParams:
    """Standard serial line parameters (no DTR/RTS manipulation)."""

    port: str
    baudrate: int = 115200
    bytesize: ByteSizeType = 8
    parity: ParityType = "N"
    stopbits: StopBitsType = 1
    read_timeout_s: float = 0.05


class SerialTransport(Protocol):
    """Minimal transport interface isolating pyserial for cross-platform testing."""

    @property
    def is_open(self) -> bool: ...

    def read(self, size: int) -> bytes: ...

    def write(self, data: bytes) -> int: ...

    def close(self) -> None: ...


TransportFactory = Callable[[SerialParams], SerialTransport]


class PySerialTransport:
    """Thin wrapper over pyserial.Serial without DTR/RTS control-line toggles."""

    def __init__(self, params: SerialParams) -> None:
        self._ser = serial.Serial(
            port=params.port,
            baudrate=params.baudrate,
            bytesize=params.bytesize,
            parity=params.parity,
            stopbits=params.stopbits,
            timeout=params.read_timeout_s,
            write_timeout=2.0,
        )

    @property
    def is_open(self) -> bool:
        return bool(self._ser.is_open)

    def read(self, size: int) -> bytes:
        waiting = self._ser.in_waiting
        if waiting > 0:
            return bytes(self._ser.read(min(size, waiting)))
        first = bytes(self._ser.read(1))
        if not first or size <= 1:
            return first
        remaining = self._ser.in_waiting
        if remaining > 0:
            return first + bytes(self._ser.read(min(size - 1, remaining)))
        return first

    def write(self, data: bytes) -> int:
        written = self._ser.write(data)
        self._ser.flush()
        return int(written or 0)

    def close(self) -> None:
        if self._ser.is_open:
            self._ser.close()


def open_pyserial(params: SerialParams) -> SerialTransport:
    """Default TransportFactory opening a real OS serial port via pyserial."""
    return PySerialTransport(params)


def list_serial_ports() -> list[PortInfo]:
    """Enumerate available OS serial ports sorted by device path."""
    ports = [
        PortInfo(
            device=p.device,
            description=p.description or "",
            hwid=p.hwid or "",
            vid=p.vid,
            pid=p.pid,
            serial_number=p.serial_number,
            manufacturer=p.manufacturer,
        )
        for p in list_ports.comports()
    ]
    ports.sort(key=lambda item: item.device)
    return ports
