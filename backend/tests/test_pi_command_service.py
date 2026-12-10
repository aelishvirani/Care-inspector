import unittest
from contextlib import nullcontext
from unittest.mock import patch

from collector.pi_command_service import fetch_once


class PiCommandServiceTests(unittest.TestCase):

    @patch.dict("os.environ", {
        "CARE_INSPECTOR_BACKEND_URL": "https://example.invalid",
        "CARE_INSPECTOR_TRANSPORT": "sim7028",
    })
    @patch("collector.pi_command_service.cloud_transaction")
    @patch("collector.pi_command_service.acknowledge_from_pi")
    @patch("collector.pi_command_service.fetch_from_pi")
    def test_fetch_and_acknowledge(self, fetch, ack, transaction):
        post = object()
        transaction.side_effect = lambda *args: nullcontext(post)

        commands = [{
            "command_id": "test-command",
            "command": "dry_run",
            "physical_execution": False,
        }]

        fetch.return_value = commands

        result = fetch_once()

        self.assertEqual(result, commands)

        fetch.assert_called_once_with(
            "https://example.invalid",
            post=post,
        )

        ack.assert_called_once_with(
            "https://example.invalid",
            "test-command",
            post=post,
        )

        self.assertEqual(transaction.call_count, 2)

    @patch.dict("os.environ", {
        "CARE_INSPECTOR_BACKEND_URL": "https://example.invalid",
    })
    @patch("collector.pi_command_service.cloud_transaction")
    @patch("collector.pi_command_service.acknowledge_from_pi")
    @patch("collector.pi_command_service.fetch_from_pi")
    def test_empty_queue(self, fetch, ack, transaction):
        transaction.return_value = nullcontext(object())
        fetch.return_value = []

        self.assertEqual(fetch_once(), [])
        ack.assert_not_called()


if __name__ == "__main__":
    unittest.main()
