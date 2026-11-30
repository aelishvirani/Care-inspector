"""Offline signature checks for untrusted Pi discovery."""
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.app.pi_pending_verification import verify_pending_announcement
from collector.pi_pairing_agent import public_key_b64
from collector.pi_pending_announcement import build_pending_announcement


class PendingVerificationTests(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.identity = {
            "hardware_id": "pi-0123456789abcdef",
            "hostname": "care-inspector-pi",
            "model": "Raspberry Pi Model B Plus",
            "mac_address": "b8:27:eb:12:34:56",
            "public_key_b64": public_key_b64(self.key),
        }
        self.announcement = build_pending_announcement(
            identity_provider=lambda: self.identity,
            key_provider=lambda: self.key,
        )

    def test_valid_signature_returns_untrusted_metadata(self):
        self.assertEqual(verify_pending_announcement(self.announcement), self.identity)

    def test_modified_hardware_id_is_rejected(self):
        changed = {**self.announcement, "identity": {
            **self.identity, "hardware_id": "pi-ffffffffffffffff",
        }}
        with self.assertRaises(ValueError):
            verify_pending_announcement(changed)

    def test_modified_mac_is_rejected(self):
        changed = {**self.announcement, "identity": {
            **self.identity, "mac_address": "b8:27:eb:12:34:57",
        }}
        with self.assertRaises(ValueError):
            verify_pending_announcement(changed)

    def test_invalid_key_or_signature_is_rejected(self):
        changed = {**self.announcement, "signature_b64": "not-base64"}
        with self.assertRaises(ValueError):
            verify_pending_announcement(changed)

    def test_unexpected_identity_field_is_rejected(self):
        changed = {**self.announcement, "identity": {
            **self.identity, "customer_id": "1",
        }}
        with self.assertRaises(ValueError):
            verify_pending_announcement(changed)


if __name__ == "__main__":
    unittest.main()
