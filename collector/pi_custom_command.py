"""Custom printer commands: hex Modbus register writes only.

A custom command is the hex of a Modbus request PDU (no TCP header, the
Pi adds it):

    06 AAAA VVVV                     write one holding register
    10 AAAA NNNN BB VVVV...          write NNNN (1-16) holding registers

Anything else (reads, coils, diagnostics, other function codes, wrong
lengths) is refused. Mirrored byte-for-byte by
backend/app/command_protocol_validation.py (parse_modbus_write).

On the Pi a write also needs every register to be in
CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS, a list set once per printer from
its manual, e.g. "0x2494" or "0x2490-0x24A0,0x2500". Empty: no custom
command is executed.
"""

from __future__ import annotations

import re
from typing import NamedTuple

MAX_REGISTERS = 16


class ModbusWrite(NamedTuple):
    function: int
    address: int
    values: tuple

    @property
    def registers(self):
        return range(self.address, self.address + len(self.values))


def parse_modbus_write(hex_code):
    text = "".join((hex_code or "").split())

    if (
        not text or len(text) % 2
        or not re.fullmatch(r"[0-9A-Fa-f]+", text)
    ):
        raise ValueError("Hex code must contain complete bytes (0-9, A-F)")

    data = bytes.fromhex(text)
    function = data[0]

    if function == 0x06:
        if len(data) != 5:
            raise ValueError("06 (write register) needs exactly 5 bytes: "
                             "06 + register (2) + value (2)")
        address = int.from_bytes(data[1:3], "big")
        values = (int.from_bytes(data[3:5], "big"),)

    elif function == 0x10:
        if len(data) < 8:
            raise ValueError("10 (write registers) is too short")
        address = int.from_bytes(data[1:3], "big")
        count = int.from_bytes(data[3:5], "big")
        if not 1 <= count <= MAX_REGISTERS:
            raise ValueError(f"10 (write registers): 1-{MAX_REGISTERS} registers")
        if data[5] != 2 * count or len(data) != 6 + 2 * count:
            raise ValueError("10 (write registers): byte count does not match")
        values = tuple(
            int.from_bytes(data[6 + 2 * i:8 + 2 * i], "big")
            for i in range(count)
        )

    else:
        raise ValueError(
            "Only Modbus register writes are allowed (function 06 or 10)"
        )

    if address + len(values) > 0x10000:
        raise ValueError("Register range out of bounds")

    return ModbusWrite(function, address, values)


def parse_register_allowlist(text):
    """'0x2494, 0x2490-0x24A0' -> list of (first, last) inclusive."""
    ranges = []

    for item in (text or "").split(","):
        item = item.strip()
        if not item:
            continue
        first, sep, last = item.partition("-")
        start = int(first.strip(), 0)
        end = int(last.strip(), 0) if sep else start
        if not 0 <= start <= end <= 0xFFFF:
            raise ValueError("Invalid custom register range")
        ranges.append((start, end))

    return ranges


def registers_allowed(write, allowlist):
    return all(
        any(start <= register <= end for start, end in allowlist)
        for register in write.registers
    )
