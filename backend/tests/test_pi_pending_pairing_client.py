"""Offline tests for Raspberry Pi outbound cloud pairing proof."""
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from collector.pi_pairing_agent import load_or_create_private_key, signed_message
from collector.pi_pending_pairing_client import prove_from_pi, prove_pending_pairing


HARDWARE_ID = "pi-0123456789abcdef"


class PendingPairingClientTests(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.pairing_id = str(uuid4())
        self.nonce_b64 = base64.b64encode(b"a" * 32).decode()
        self.posts = []

    def fetch(self, base, path):
        self.assertEqual(base, "https://care.example.invalid")
        self.assertEqual(path, f"/api/pi-pending/device/{HARDWARE_ID}/challenge")
        return {
            "hardware_id": HARDWARE_ID,
            "pairing_id": self.pairing_id,
            "challenge_b64": self.nonce_b64,
            "status": "awaiting_pi_key_proof",
        }

    def post(self, base, path, payload):
        self.assertEqual(path, f"/api/pi-pending/device/{HARDWARE_ID}/prove")
        self.key.public_key().verify(
            base64.b64decode(payload["signature_b64"]),
            signed_message(self.pairing_id, HARDWARE_ID, self.nonce_b64),
        )
        self.assertEqual(payload["pairing_id"], self.pairing_id)
        self.posts.append(payload)
        return {
            "pairing_id": self.pairing_id,
            "status": "cloud_key_verified",
            "physical_confirmation_required": True,
            "registered": False,
        }

    def test_signed_challenge_proof_requires_physical_approval(self):
        result = prove_pending_pairing(
            "https://care.example.invalid", HARDWARE_ID, self.key,
            get=self.fetch, post=self.post,
        )
        self.assertEqual(result["status"], "cloud_key_verified")
        self.assertTrue(result["physical_confirmation_required"])
        self.assertFalse(result["registered"])
        self.assertEqual(len(self.posts), 1)

    def test_mismatched_challenge_id_rejected_without_post(self):
        def wrong(base, path):
            return {**self.fetch(base, path), "hardware_id": "pi-ffffffffffffffff"}
        with self.assertRaises(ValueError):
            prove_pending_pairing(
                "https://care.example.invalid", HARDWARE_ID, self.key,
                get=wrong, post=self.post,
            )
        self.assertEqual(self.posts, [])

    def test_existing_key_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pi-ed25519.key"
            key = load_or_create_private_key(path)
            original = path.read_bytes()
            # This callback verifies the signature against the physical key.
            self.key = key
            with patch("collector.pi_pending_pairing_client.hardware_serial", return_value="0123456789abcdef"):
                result = prove_from_pi(
                    "https://care.example.invalid", key_path=path,
                    get=self.fetch, post=self.post,
                )
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse(result["registered"])

    def test_missing_key_fails_before_network(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                prove_from_pi(
                    "https://care.example.invalid", key_path=Path(directory) / "missing",
                    get=lambda *a: self.fail("unexpected network"),
                    post=lambda *a: self.fail("unexpected network"),
                )


if __name__ == "__main__":
    unittest.main()
