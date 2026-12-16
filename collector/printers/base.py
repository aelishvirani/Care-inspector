from abc import ABC, abstractmethod
from typing import Any, Dict


class PrinterDriver(ABC):
    """
    Common interface for every Care-Inspector printer source.

    Implementations:
    - SimulatorPrinter
    - HitachiModbusPrinter (Hitachi UX, Modbus TCP)
    """

    @abstractmethod
    async def connect(self) -> None:
        """Connect to the printer or simulator."""
        raise NotImplementedError

    async def start(self) -> Dict[str, Any]:
        """
        Start printer operation.

        Vendor drivers translate this normalized command into the
        manufacturer-specific protocol.
        """
        raise NotImplementedError(
            "Start command is not supported by this printer driver"
        )

    async def stop(self) -> Dict[str, Any]:
        """
        Stop printer operation.

        Vendor drivers translate this normalized command into the
        manufacturer-specific protocol.
        """
        raise NotImplementedError(
            "Stop command is not supported by this printer driver"
        )

    @abstractmethod
    async def disconnect(self) -> None:
        """Disconnect cleanly."""
        raise NotImplementedError

    @abstractmethod
    async def read_measurement(self) -> Dict[str, Any]:
        """
        Read one normalized measurement.

        All printer drivers return the same structure so the backend does
        not need to know which printer the data came from. Vendor codes
        are translated here, into the vocabulary in printers/states.py:

        - status: states.STATUSES, or states.unknown_status(code) for any
          code the driver cannot translate (never guess "ready").
        - warning_active / remote_control: True/False, or None if the
          printer cannot tell.
        - ink/makeup: *_level_percent (0-100), or *_remaining_label
          ("empty", "full", "level_<n>") for level-based printers.

        Alerts, the dashboard and configuration then work unchanged for a
        new printer model: adding one means writing its driver only.
        """
        raise NotImplementedError
