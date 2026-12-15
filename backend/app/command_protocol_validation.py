"""Protocol-aware validation for stored custom printer commands.

This module does not open connections, perform I/O, or execute writes.
Generic hex strings are not sufficient to infer a printer's wire protocol.
"""

import re
from dataclasses import dataclass
from typing import NamedTuple

HEX_RE = re.compile(r"^[0-9A-Fa-f]+$")


@dataclass(frozen=True)
class CommandValidation:
    valid_hex: bool
    executable: bool
    protocol: str
    reason: str
    byte_count: int = 0


def inspect_custom_command(
    hex_code: str,
    *,
    protocol: str | None = None,
) -> CommandValidation:
    """Validate storage syntax and deliberately deny hardware execution.

    A later manufacturer-specific adapter must validate function code,
    register address, data type, unit ID, and approved command semantics
    before any operation can be enabled.
    """
    parts = (hex_code or "").split()
    normalized = "".join(parts).upper()
    label = protocol or "unconfigured"

    # Each whitespace-separated group must represent complete bytes.
    # 0001 and 00 01 are valid; 0 1 is not.
    complete_parts = bool(parts) and all(len(part) % 2 == 0 for part in parts)

    if (
        not complete_parts
        or not normalized
        or len(normalized) % 2 != 0
        or len(normalized) > 512
        or HEX_RE.fullmatch(normalized) is None
    ):
        return CommandValidation(
            valid_hex=False,
            executable=False,
            protocol=label,
            reason="Invalid hexadecimal byte sequence.",
        )

    if protocol == "modbus_tcp":
        reason = (
            "Modbus TCP requires a verified function code, register "
            "address, data type, unit ID, and model-specific permissions. "
            "A hexadecimal sequence alone is not executable."
        )
    else:
        reason = (
            "No approved protocol adapter is configured for this command. "
            "A hexadecimal sequence alone is not executable."
        )

    return CommandValidation(
        valid_hex=True,
        executable=False,
        protocol=label,
        reason=reason,
        byte_count=len(normalized) // 2,
    )


# --- Executable custom commands ----------------------------------------
# Mirrored byte-for-byte by collector/pi_custom_command.py. Only Modbus
# holding-register writes (function 06 or 10) can be executed; the Pi also
# checks each register against its own per-printer allowlist.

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
