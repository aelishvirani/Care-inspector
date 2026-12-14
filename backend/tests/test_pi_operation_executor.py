import unittest
from datetime import datetime, timezone, timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from uuid import uuid4

from collector.pi_operation_executor import simulate_operation


class PiOperationExecutorTests(unittest.TestCase):

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "simulation.db"
        self.env = {
            "CARE_INSPECTOR_ENABLE_SIMULATION_COMMANDS": "1",
            "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS": "0"
        }
        self.command = {
            "command_id": str(uuid4()),
            "device_id": "printer-test-001",
            "command": "start",
            "expires_at": (
                datetime.now(timezone.utc)
                + timedelta(seconds=60)
            ).isoformat()
        }

    def execute(self, env=None):
        return simulate_operation(
            self.command,
            "printer-test-001",
            self.db,
            self.env if env is None else env
        )

    def test_start_simulation(self):
        result = self.execute()
        self.assertEqual(result["state"], "completed")
        self.assertFalse(result["physical_execution"])

    def test_stop_simulation(self):
        self.command["command"] = "stop"
        result = self.execute()
        self.assertEqual(result["state"], "completed")
        self.assertFalse(result["physical_execution"])

    def test_duplicate_blocked(self):
        self.assertFalse(self.execute()["duplicate"])
        self.assertTrue(self.execute()["duplicate"])

    def test_disabled_by_default(self):
        with self.assertRaises(PermissionError):
            self.execute({})

    def test_wrong_printer_rejected(self):
        self.command["device_id"] = "wrong-printer"
        with self.assertRaises(PermissionError):
            self.execute()

    def test_expired_command_rejected(self):
        self.command["expires_at"] = (
            datetime.now(timezone.utc)
            - timedelta(seconds=60)
        ).isoformat()

        with self.assertRaises(PermissionError):
            self.execute()
