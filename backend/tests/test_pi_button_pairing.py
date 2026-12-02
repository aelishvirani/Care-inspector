"""Offline button flow tests; no GPIO, network, or private-key changes."""
import unittest

from collector.pi_button_pairing import on_button_press


class ButtonPairingTests(unittest.TestCase):
    def test_press_announces_then_waits_for_technician_challenge(self):
        requests = []
        steps = iter([0, 0, 1, 1])
        def get(base, path):
            requests.append(path)
            if len(requests) == 1:
                raise LookupError("Not started yet")
            return {"hardware_id": "pi-0123456789abcdef", "status": "awaiting_pi_key_proof"}
        messages = []
        def prove(url):
            return {"status": "cloud_key_verified", "physical_code": "ABCDEFGHJK"}
        ok = on_button_press(
            "https://care.example.invalid",
            announce=lambda url: requests.append("announce"),
            get=get, prove=prove,
            sleep=lambda _: None, monotonic=lambda: next(steps),
            hardware_id="pi-0123456789abcdef", emit=messages.append,
        )
        self.assertTrue(ok)
        self.assertEqual(requests[0], "announce")
        self.assertIn("Physical verification code: ABCDEFGHJK", messages)

    def test_unregistered_timeout_does_not_authorize(self):
        clocks = iter([0, 0, 181, 181])
        calls = []
        ok = on_button_press(
            "https://care.example.invalid",
            announce=lambda url: calls.append("announce"),
            get=lambda *a: (_ for _ in ()).throw(LookupError()),
            sleep=lambda _: None, monotonic=lambda: next(clocks),
            hardware_id="pi-0123456789abcdef", emit=lambda _: None,
        )
        self.assertFalse(ok)
        self.assertEqual(calls, ["announce"])

    def test_registered_device_does_not_reenroll(self):
        actions = []
        def announce(_):
            actions.append("announce")
            raise PermissionError("registered")
        ok = on_button_press(
            "https://care.example.invalid", announce=announce,
            get=lambda *a: actions.append("challenge"),
            prove=lambda *a: actions.append("proof"),
            hardware_id="pi-0123456789abcdef", emit=lambda _: None,
        )
        self.assertFalse(ok)
        self.assertEqual(actions, ["announce"])

    def test_wrong_challenge_identity_is_rejected(self):
        with self.assertRaises(ValueError):
            on_button_press(
                "https://care.example.invalid", announce=lambda _: None,
                get=lambda *_: {"hardware_id": "pi-wrong", "status": "awaiting_pi_key_proof"},
                hardware_id="pi-0123456789abcdef", emit=lambda _: None,
            )


if __name__ == "__main__":
    unittest.main()
