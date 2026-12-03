"""Experimental SIM7028 HTTP-over-AT transport for dummy telemetry only.

The tested SIM7028 HTTP mode is PLAINTEXT. Do not send identities,
credentials, tokens, private keys or customer/real-printer data through it.
"""
from __future__ import annotations

import json
import re
import time
from typing import Callable
from urllib.parse import urlsplit


class ModemError(RuntimeError):
    """The modem rejected a command or did not complete it in time."""


_ACTION = re.compile(r"^\+HTTPACTION:\s*(\d+),(\d+),(\d+)\s*$")


class SIM7028HTTP:
    """One exclusive AT serial session; not thread-safe.

    Pass serial_factory for hardware-independent testing. Only one process
    may own the modem AT port at a time.
    """

    def __init__(self, port: str = "/dev/ttyACM0", *, baudrate: int = 115200,
                 timeout: float = 10.0, serial_factory: Callable | None = None):
        if timeout <= 0 or timeout > 300:
            raise ValueError("Invalid serial timeout")
        if serial_factory is None:
            try:
                import serial
            except ImportError as exc:
                raise RuntimeError("Install pyserial to use the SIM7028 modem") from exc
            serial_factory = serial.Serial
        self._serial = serial_factory(port=port, baudrate=baudrate, timeout=1)
        self._timeout = timeout

    def close(self) -> None:
        self._serial.close()

    def __enter__(self) -> "SIM7028HTTP":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _line(self, deadline: float) -> str:
        while time.monotonic() < deadline:
            raw = self._serial.readline()
            if not raw:
                continue
            line = raw.decode("ascii", errors="replace").strip()
            if line:
                return line
        raise ModemError("Timed out waiting for modem response")

    def _until(self, target: str, *, deadline: float) -> None:
        while True:
            line = self._line(deadline)
            if line == target:
                return
            if line == "ERROR" or line.startswith("+CME ERROR:"):
                raise ModemError(f"SIM7028 rejected command: {line}")

    def _send_at(self, command: str, *, deadline: float) -> None:
        if "\r" in command or "\n" in command:
            raise ValueError("AT command contains newline")
        self._serial.write((command + "\r").encode("ascii"))
        self._until("OK", deadline=deadline)

    def post_dummy_json(self, url: str, data: object, *,
                        allow_insecure_test: bool = False) -> int:
        """Return HTTP status for a deliberately plaintext dummy request.

        Does not register a Pi, sign data, or send production measurements.
        """
        parsed = urlsplit(url)
        if not allow_insecure_test:
            raise ValueError("Explicit insecure-test opt-in required")
        if (parsed.scheme != "http" or not parsed.hostname or parsed.username
                or parsed.password or parsed.fragment or parsed.port not in (None, 80)
                or any(c in url for c in ('"', "\r", "\n"))):
            raise ValueError("Only plain HTTP development endpoints are supported")
        try:
            body = json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        except (TypeError, ValueError) as exc:
            raise ValueError("Dummy payload is not JSON serializable") from exc
        if len(body) > 1024:
            raise ValueError("Dummy payload exceeds 1024 bytes")
        initialized = False
        try:
            self._send_at("AT+HTTPINIT", deadline=time.monotonic() + self._timeout)
            initialized = True
            self._send_at('AT+HTTPPARA="CONTENT","application/json"',
                          deadline=time.monotonic() + self._timeout)
            self._send_at('AT+HTTPPARA="URL","' + url + '"',
                          deadline=time.monotonic() + self._timeout)
            self._serial.write(f"AT+HTTPDATA={len(body)},120\r".encode("ascii"))
            self._until("DOWNLOAD", deadline=time.monotonic() + self._timeout)
            self._serial.write(body)
            self._until("OK", deadline=time.monotonic() + self._timeout)
            self._send_at("AT+HTTPACTION=1", deadline=time.monotonic() + self._timeout)
            deadline = time.monotonic() + max(self._timeout, 120)
            while True:
                line = self._line(deadline)
                match = _ACTION.fullmatch(line)
                if match:
                    method, status, _length = map(int, match.groups())
                    if method != 1:
                        raise ModemError("Unexpected HTTP action")
                    return status
                if line == "ERROR" or line.startswith("+CME ERROR:"):
                    raise ModemError("HTTP POST failed")
        finally:
            if initialized:
                try:
                    self._send_at("AT+HTTPTERM", deadline=time.monotonic() + self._timeout)
                except ModemError:
                    pass
