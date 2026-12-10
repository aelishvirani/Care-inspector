import unittest
from unittest.mock import Mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from collector.pi_command_client import fetch_commands


class PiCommandClientTests(unittest.TestCase):

    def setUp(self):
        self.hardware_id = "pi-00000000a788db54"
        self.key = Ed25519PrivateKey.generate()

        self.challenge = {
            "challenge_id": "12345678-1234-1234-1234-123456789012",
            "nonce_b64": "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=",
        }

    def fetch(self, commands, hardware_id=None, mode="dry_run"):
        post = Mock(side_effect=[
            self.challenge,
            {
                "hardware_id": hardware_id or self.hardware_id,
                "mode": mode,
                "commands": commands,
            },
        ])

        return fetch_commands(
            "https://example.invalid",
            self.hardware_id,
            self.key,
            post=post,
        )

    def test_accepts_dry_run(self):
        commands = [{
            "command_id": "test-command",
            "command": "dry_run",
            "physical_execution": False,
        }]
        self.assertEqual(self.fetch(commands), commands)

    def test_accepts_empty_queue(self):
        self.assertEqual(self.fetch([]), [])

    def test_rejects_physical_start(self):
        with self.assertRaises(PermissionError):
            self.fetch([{
                "command": "start",
                "physical_execution": True,
            }])

    def test_rejects_wrong_pi(self):
        with self.assertRaises(PermissionError):
            self.fetch([], hardware_id="pi-unauthorized")

    def test_rejects_live_mode(self):
        with self.assertRaises(PermissionError):
            self.fetch([], mode="live")

    def test_rejects_invalid_command_response(self):
        with self.assertRaises(ValueError):
            self.fetch("invalid")


if __name__ == "__main__":
    unittest.main()
