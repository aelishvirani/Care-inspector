"""Offline contract tests for repeatable Raspberry Pi first-boot identity."""
import base64
import json
import tempfile
import unittest
from pathlib import Path

from collector.pi_first_boot import prepare_identity
from collector.pi_pairing_agent import load_or_create_private_key


IDENTITY = json.dumps({
    "hardware_id": "pi-0123456789abcdef",
    "hostname": "care-inspector-pi",
    "model": "Raspberry Pi Model B Plus Rev 1.2",
    "mac_address": "b8:27:eb:12:34:56",
}).encode()


class FirstBootIdentityTests(unittest.TestCase):
    def test_repeated_setup_preserves_same_identity_and_private_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "pi-ed25519.key"
            load = lambda: load_or_create_private_key(path)
            first = prepare_identity(identity_reader=lambda: IDENTITY, key_loader=load)
            original = path.read_bytes()
            second = prepare_identity(identity_reader=lambda: IDENTITY, key_loader=load)
            self.assertEqual(first, second)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(base64.b64decode(first["public_key_b64"])), 32)

    def test_corrupted_existing_key_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "pi-ed25519.key"
            path.write_bytes(b"corrupt")
            path.chmod(0o600)
            load = lambda: load_or_create_private_key(path)
            with self.assertRaises(ValueError):
                prepare_identity(identity_reader=lambda: IDENTITY, key_loader=load)
            self.assertEqual(path.read_bytes(), b"corrupt")

    def test_invalid_identity_does_not_create_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "pi-ed25519.key"
            load = lambda: load_or_create_private_key(path)
            bad = json.dumps({**json.loads(IDENTITY), "hardware_id": "unknown"}).encode()
            with self.assertRaises(ValueError):
                prepare_identity(identity_reader=lambda: bad, key_loader=load)
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
