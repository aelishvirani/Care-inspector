"""SIM7028 AT transport tests: no physical modem or network needed."""
import unittest
from collections import deque

from collector.transports.sim7028 import SIM7028HTTP


class FakeSerial:
    def __init__(self, *, port, baudrate, timeout):
        self.expected = deque([
            (b"AT+HTTPINIT\r", [b"\r\nOK\r\n"]),
            (b'AT+HTTPPARA="CONTENT","application/json"\r', [b"\r\nOK\r\n"]),
            (b'AT+HTTPPARA="URL","http://example.com/post"\r', [b"\r\nOK\r\n"]),
            (b"AT+HTTPDATA=4,120\r", [b"\r\nDOWNLOAD\r\n"]),
            (b"true", [b"\r\nOK\r\n"]),
            (b"AT+HTTPACTION=1\r", [b"\r\nOK\r\n", b"+HTTPACTION: 1,200,278\r\n"]),
            (b"AT+HTTPTERM\r", [b"\r\nOK\r\n"]),
        ])
        self.responses = deque()
        self.closed = False

    def write(self, payload):
        expected, responses = self.expected.popleft()
        assert payload == expected, (payload, expected)
        self.responses.extend(responses)

    def readline(self):
        return self.responses.popleft() if self.responses else b""

    def close(self):
        self.closed = True


class SIM7028Tests(unittest.TestCase):
    def test_post_dummy_json_and_cleanup(self):
        with SIM7028HTTP(serial_factory=FakeSerial) as modem:
            self.assertEqual(modem.post_dummy_json(
                "http://example.com/post", True, allow_insecure_test=True), 200)
            self.assertFalse(modem._serial.expected)
        self.assertTrue(modem._serial.closed)

    def test_rejects_non_opted_in_and_https_without_modem_writes(self):
        with SIM7028HTTP(serial_factory=FakeSerial) as modem:
            with self.assertRaises(ValueError):
                modem.post_dummy_json("http://example.com/post", True)
            with self.assertRaises(ValueError):
                modem.post_dummy_json("https://example.com/post", True,
                                      allow_insecure_test=True)
            self.assertEqual(len(modem._serial.expected), 7)

    def test_blocks_large_payload(self):
        with SIM7028HTTP(serial_factory=FakeSerial) as modem:
            with self.assertRaises(ValueError):
                modem.post_dummy_json("http://example.com/post", "x" * 1025,
                                      allow_insecure_test=True)


if __name__ == "__main__":
    unittest.main()
