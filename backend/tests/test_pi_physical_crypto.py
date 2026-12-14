
import unittest
import base64

from uuid import uuid4
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from backend.app import pi_command_crypto as backend
from collector import pi_command_crypto as collector


class PhysicalCryptoTests(unittest.TestCase):

    def setUp(self):
        self.challenge = str(uuid4())
        self.hardware = "pi-test123456789"
        self.nonce = base64.b64encode(bytes(range(32))).decode()
        self.command = str(uuid4())
        self.key = Ed25519PrivateKey.generate()

    def test_fetch_compatibility(self):
        args = (
            self.challenge, self.hardware, self.nonce
        )
        self.assertEqual(
            backend.physical_fetch_message(*args),
            collector.physical_fetch_message(*args),
        )

    def test_signature_domain_isolation(self):
        args = (
            self.challenge, self.hardware, self.nonce
        )
        signature = self.key.sign(
            collector.physical_fetch_message(*args)
        )

        for message in (
            backend.command_fetch_message(*args),
            backend.simulation_fetch_message(*args),
        ):
            with self.assertRaises(InvalidSignature):
                self.key.public_key().verify(
                    signature, message
                )

    def test_acknowledgement_compatibility(self):
        for result in (
            "physical_completed",
            "physical_failed",
            "physical_uncertain",
        ):
            args = (
                self.challenge,
                self.hardware,
                self.nonce,
                self.command,
                result,
            )
            self.assertEqual(
                backend.physical_ack_message(*args),
                collector.physical_ack_message(*args),
            )

    def test_invalid_result_rejected(self):
        with self.assertRaises(ValueError):
            backend.physical_ack_message(
                self.challenge,
                self.hardware,
                self.nonce,
                self.command,
                "simulation_completed",
            )


if __name__ == "__main__":
    unittest.main()
