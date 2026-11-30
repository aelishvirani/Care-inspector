"""Offline tests for unsigned-trust pending announcement construction."""
import base64
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from collector.pi_pending_announcement import DOMAIN, build_pending_announcement, canonical_announcement
from collector.pi_pairing_agent import public_key_b64


class PendingAnnouncementTests(unittest.TestCase):
    def test_signed_announcement_round_trip(self):
        key = Ed25519PrivateKey.generate()
        identity = {
            "hardware_id": "pi-0123456789abcdef",
            "hostname": "care-inspector-pi",
            "model": "Raspberry Pi Model B Plus",
            "mac_address": "b8:27:eb:12:34:56",
            "public_key_b64": public_key_b64(key),
        }
        announcement = build_pending_announcement(identity_provider=lambda: identity, key_provider=lambda: key)
        key.public_key().verify(
            base64.b64decode(announcement["signature_b64"]),
            DOMAIN + canonical_announcement(announcement["identity"]),
        )

    def test_mismatched_key_fails_closed(self):
        first = Ed25519PrivateKey.generate()
        second = Ed25519PrivateKey.generate()
        identity = {
            "hardware_id": "pi-0123456789abcdef",
            "hostname": "care-inspector-pi",
            "model": "Raspberry Pi Model B Plus",
            "mac_address": "b8:27:eb:12:34:56",
            "public_key_b64": public_key_b64(first),
        }
        with self.assertRaises(ValueError):
            build_pending_announcement(identity_provider=lambda: identity, key_provider=lambda: second)


if __name__ == "__main__":
    unittest.main()
