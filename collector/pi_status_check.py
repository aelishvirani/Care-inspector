import asyncio
from .printers.hitachi_modbus import HitachiModbusPrinter

async def main():
    printer = HitachiModbusPrinter(
        host="192.168.50.1"
    )

    try:
        if not await printer.connect():
            raise ConnectionError("Printer unavailable")

        print(await printer.read_identity())

        values = await printer._read_input_registers(0, 4)

        for name, value in zip(
            ["Connection", "Reception", "Operation", "Warning"],
            values
        ):
            print(f"{name}: 0x{value:04X}")

    finally:
        await printer.disconnect()

if __name__ == "__main__":
    asyncio.run(main())
