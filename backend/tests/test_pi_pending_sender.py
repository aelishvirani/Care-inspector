"""Offline tests for outbound pending Pi cloud announcements."""
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from collector.pi_pairing_agent import load_or_create_private_key
from collector import pi_pending_sender


class PendingSenderTests(unittest.TestCase):
    def test_sends_signed_announcement_without_enrolling(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_path = Path(tmp) / "key"
            original = load_or_create_private_key(key_path)
            original_bytes = key_path.read_bytes()
            identity = {
                "hardware_id": "pi-0123456789abcdef",
                "hostname": "care-inspector-pi",
                "model": "Raspberry Pi Model B Plus",
                "mac_address": "b8:27:eb:12:34:56",
                "public_key_b64": pi_pending_sender.build_pending_announcement.__globals__["public_key_b64"](original)
            }
            seen = []
            def post(base, path, body):
                seen.append((base, path, body))
                return {"status": "pending_unverified", "registered": False}
            from unittest.mock import patch
            with patch.object(pi_pending_sender, "prepare_identity", create=True):
                pass
            with patch("collector.pi_first_boot.prepare_identity", return_value=identity):
                result = pi_pending_sender.send_pending_announcement(
                    "https://care.example.invalid", key_path=key_path, post=post
                )
            self.assertFalse(result["registered"])
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][1], "/api/pi-pending/announce")
            self.assertEqual(key_path.read_bytes(), original_bytes)

    def test_missing_key_fails_before_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            with self.assertRaises(FileNotFoundError):
                pi_pending_sender.send_pending_announcement(
                    "https://care.example.invalid", key_path=Path(tmp) / "missing",
                    post=lambda *args: calls.append(args),
                )
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
