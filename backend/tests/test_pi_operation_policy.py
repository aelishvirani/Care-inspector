import unittest

from collector.pi_operation_policy import validate_operation


class PiOperationPolicyTests(unittest.TestCase):

    def test_start_disabled_by_default(self):
        with self.assertRaises(PermissionError):
            validate_operation("start", {})

    def test_stop_disabled_by_default(self):
        with self.assertRaises(PermissionError):
            validate_operation("stop", {})

    def test_unknown_command_rejected(self):
        with self.assertRaises(ValueError):
            validate_operation("reset", {})

    def test_invalid_enable_setting_rejected(self):
        with self.assertRaises(PermissionError):
            validate_operation("start", {
                "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS": "true"
            })


if __name__ == "__main__":
    unittest.main()


class PiCommandTargetTests(unittest.TestCase):

    def setUp(self):
        from datetime import datetime, timezone, timedelta
        from uuid import uuid4

        self.now = datetime.now(timezone.utc)
        self.command = {
            "command_id": str(uuid4()),
            "device_id": "printer-test-001",
            "expires_at": (
                self.now + timedelta(seconds=60)
            ).isoformat()
        }

    def test_valid_target(self):
        from collector.pi_operation_policy import validate_command_target

        self.assertTrue(validate_command_target(
            self.command, "printer-test-001", self.now
        ))

    def test_wrong_printer(self):
        from collector.pi_operation_policy import validate_command_target

        with self.assertRaises(PermissionError):
            validate_command_target(
                self.command, "wrong-printer", self.now
            )

    def test_expired_command(self):
        from collector.pi_operation_policy import validate_command_target

        self.command["expires_at"] = self.now.isoformat()

        with self.assertRaises(PermissionError):
            validate_command_target(
                self.command, "printer-test-001", self.now
            )

    def test_invalid_command_id(self):
        from collector.pi_operation_policy import validate_command_target

        self.command["command_id"] = "invalid"

        with self.assertRaises(ValueError):
            validate_command_target(
                self.command, "printer-test-001", self.now
            )
